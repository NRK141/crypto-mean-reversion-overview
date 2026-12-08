"""Paper-only research, fed by live scanner snapshots. No private API, no orders.
Independent virtual cash/position ledgers. Exit observations are public L2 snapshots.
"""
import csv, json, logging, math, queue, sqlite3, threading, time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from mean_reversion import PublicAPI, walk

LOG=logging.getLogger('live')
VARIANTS=('STRICT_CONTROL','RELAXED_BOOK','EXECUTABLE_ONLY')
START_CASH=25.0
HORIZONS=(5,15,30,60,120,240)

def connect(path):
    db=sqlite3.connect(path,timeout=3)
    db.execute('PRAGMA busy_timeout=3000')
    return db

def initialize(path):
    with closing(connect(path)) as db, db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''CREATE TABLE IF NOT EXISTS paper_active(variant TEXT PRIMARY KEY,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_closed(id INTEGER PRIMARY KEY,variant TEXT NOT NULL,product TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_decisions(variant TEXT NOT NULL,product TEXT NOT NULL,bar_end INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(variant,product,bar_end));''')

def dump(x): return json.dumps(x,allow_nan=False,separators=(',',':'))
def states(db): return {v:json.loads(raw) for v,raw in db.execute('SELECT variant,payload FROM paper_active')}
def cash(db,variant):
    return START_CASH+sum(json.loads(raw)['net_usd'] for (raw,) in db.execute('SELECT payload FROM paper_closed WHERE variant=?',(variant,)))
def touch_depth(book, bp=30):
    bd=sum(p*q for p,q in book['bids'] if p>=book['bid']*(1-bp/10000))
    ad=sum(p*q for p,q in book['asks'] if p<=book['ask']*(1+bp/10000))
    return bd,ad,(bd-ad)/(bd+ad) if bd+ad else 0.

def simulate_entry(variant,s,books,strict,c,budget,now):
    b=books[-1]; reasons=[]; fee=float(c['taker_fee']); slip=float(c['extra_slippage_bps_per_side'])/10000
    if not math.isfinite(budget) or budget<1: return None,['PAPER_CASH_BELOW_1']
    if len(books)!=c['book_samples'] or any(y['sequence']<x['sequence'] for x,y in zip(books,books[1:])): reasons.append('BOOK_SEQUENCE')
    if not -1<=now-b['stamp']<=c['max_book_age_seconds'] or not 0<=now-s['bar_end']<=c['max_scan_age_seconds']: reasons.append('STALE')
    if variant=='STRICT_CONTROL': reasons.extend(strict)
    else:
        spread,drift=(40,75) if variant=='RELAXED_BOOK' else (60,100)
        if any(x['spread_bps']>spread for x in books): reasons.append('SPREAD')
        if abs(b['mid']/s['close']-1)*10000>drift: reasons.append('DRIFT')
        if variant=='RELAXED_BOOK':
            for x in books:
                bd,ad,obi=touch_depth(x)
                if min(bd,ad)<2*budget: reasons.append('TOUCH_DEPTH')
                if obi<-.25 or x['micro_bps']<-10: reasons.append('PRESSURE')
    # Full displayed quantity must fit within ask + 10 bp, like live FOK.
    # Fractional virtual quantity; no exchange tick/lot rounding or actual preview.
    limit=b['ask']*1.001
    qty=budget/(limit*(1+slip)*(1+fee))
    try:
        px=walk([(p,q) for p,q in b['asks'] if p<=limit],qty)*(1+slip)
        # Require a currently executable exit, not only an ask-side fill.
        walk([(p,q) for p,q in b['bids'] if p>=b['bid']*.997],qty)
    except ValueError: reasons.append('EXECUTABLE_DEPTH'); px=None
    if px is not None and (s['target']*(1-b['spread_bps']/20000)*(1-slip)*(1-fee)/(px*(1+fee))-1)<c['min_net_target']: reasons.append('COST_HURDLE')
    if reasons: return None,sorted(set(reasons))
    value=qty*px; debit=value*(1+fee)
    if not math.isfinite(debit) or debit>budget+1e-9: return None,['INVALID_DEBIT']
    return {'variant':variant,'opened':now,'bar_end':s['bar_end'],'entry_book_ts':b['stamp'],'entry_price':px,'entry_mid':b['mid'],'qty':qty,'entry_value':value,'entry_fee':value*fee,'debit':debit,'budget':budget,'fee_rate':fee,'slippage_bps':slip*10000,'target':s['target'],'stop':px*(1-c['stop_loss']),'deadline':now+60*c['max_hold_minutes'],'signal':s,'strict_reasons':strict,'last_mark':now,'max_gap_seconds':0.,'mfe_pct':0.,'mae_pct':0.,'exit_requested':None},[]

def candidate(db,p,s,books,strict,c,live_budget,now):
    for variant in VARIANTS:
        if db.execute('SELECT 1 FROM paper_decisions WHERE variant=? AND product=? AND bar_end=?',(variant,p,s['bar_end'])).fetchone(): continue
        with db:
            if db.execute('SELECT 1 FROM paper_active WHERE variant=?',(variant,)).fetchone(): state,reasons=None,['PAPER_SLOT_OCCUPIED']
            else:
                last=db.execute('SELECT payload FROM paper_closed WHERE variant=? AND product=? ORDER BY id DESC LIMIT 1',(variant,p)).fetchone()
                if last and now-json.loads(last[0])['closed']<60*c['cooldown_minutes']: state,reasons=None,['PAPER_COOLDOWN']
                else: state,reasons=simulate_entry(variant,s,books,strict,c,min(25.,live_budget,cash(db,variant)),now)
            decision={'variant':variant,'product':p,'bar_end':s['bar_end'],'observed':now,'strict_reasons':strict,'paper_reasons':reasons,'entered':state is not None}
            db.execute('INSERT INTO paper_decisions VALUES(?,?,?,?)',(variant,p,s['bar_end'],dump(decision)))
            if state:
                state['product']=p; db.execute('INSERT INTO paper_active VALUES(?,?)',(variant,dump(state)))
                LOG.info('SHADOW OPEN %s %s debit=%.4f entry=%.8g',variant,p,state['debit'],state['entry_price'])

def mark(db,variant,s,b,now,c):
    if not -1<=now-b['stamp']<=c['max_book_age_seconds']: return
    s['max_gap_seconds']=max(s['max_gap_seconds'],now-s['last_mark']); s['last_mark']=now
    change=(b['bid']/s['entry_price']-1)*100
    s['mfe_pct']=max(s['mfe_pct'],change); s['mae_pct']=min(s['mae_pct'],change)
    s['exit_requested']=s['exit_requested'] or ('STOP' if b['bid']<=s['stop'] else 'TARGET' if b['bid']>=s['target'] else 'TIME' if now>=s['deadline'] else None)
    if s['exit_requested']:
        try: price=walk(b['bids'],s['qty'])*(1-s['slippage_bps']/10000)
        except ValueError: price=None
        if price is not None:
            value=s['qty']*price; fee=value*s['fee_rate']; net=value-fee-s['debit']
            s.update(closed=now,exit_book_ts=b['stamp'],exit_price=price,exit_value=value,exit_fee=fee,net_usd=net,net_return_pct=100*net/s['debit'],hold_minutes=(now-s['opened'])/60,reason=s['exit_requested'])
            with db:
                db.execute('INSERT INTO paper_closed(variant,product,payload) VALUES(?,?,?)',(variant,s['product'],dump(s)))
                db.execute('DELETE FROM paper_active WHERE variant=?',(variant,))
            LOG.info('SHADOW CLOSE %s %s %s net=%.4f',variant,s['product'],s['reason'],net); return
    with db: db.execute('UPDATE paper_active SET payload=? WHERE variant=?',(dump(s),variant))

class ShadowWorker:
    def __init__(self,data,c):
        self.path=Path(data)/'shadow.sqlite'; initialize(self.path); self.c=c; self.q=queue.Queue(maxsize=8); self.stopping=threading.Event()
        self.thread=threading.Thread(target=self.run,name='paper-shadow',daemon=True)
    def start(self): self.thread.start()
    def stop(self):
        self.stopping.set(); self.thread.join(timeout=2)
    def offer(self,p,s,books,strict,c,budget):
        # Never block live execution on paper work. Drop stale/full queue items.
        try: self.q.put_nowait((p,s,books,strict,c,budget))
        except queue.Full: LOG.warning('SHADOW queue full; candidate skipped %s',p)
    def run(self):
        LOG.info('SHADOW START independent paper portfolios %s',','.join(VARIANTS))
        try:
            with closing(connect(self.path)) as db:
                pub=PublicAPI(); next_mark=0.; heartbeat=0.
                while not self.stopping.is_set():
                    try:
                        try: item=self.q.get(timeout=1)
                        except queue.Empty: item=None
                        if self.stopping.is_set(): break
                        if item: candidate(db,*item,time.time())
                        if time.monotonic()-heartbeat>=300 or heartbeat==0:
                            LOG.info('SHADOW HEARTBEAT active=%d queued=%d',len(states(db)),self.q.qsize()); heartbeat=time.monotonic()
                        if time.monotonic()>=next_mark:
                            next_mark=time.monotonic()+15
                            active=states(db); books={}
                            for v,s in active.items():
                                if self.stopping.is_set(): break
                                p=s['product']
                                if p not in books:
                                    try: books[p]=pub.book(p,self.c)
                                    except Exception as ex: books[p]=None; LOG.warning('SHADOW mark failed %s: %s',p,str(ex)[:150])
                                if books[p] is not None: mark(db,v,s,books[p],time.time(),self.c)
                    except Exception as ex:
                        LOG.warning('SHADOW cycle blocked: %s',str(ex)[:200]); time.sleep(1)
        except Exception as ex: LOG.error('SHADOW worker stopped: %s',str(ex)[:200])

def csv_write(path,rows,fields):
    tmp=path.with_suffix(path.suffix+'.tmp')
    with tmp.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); w.writeheader()
        for r in rows: w.writerow({k:dump(v) if isinstance(v,(list,dict)) else v for k,v in r.items()})
    tmp.replace(path)

def forward_rows(live_db):
    # Exact future candle closes from the existing scan journal; no synthetic fills.
    # Exclude incomplete scan bars, preserve missing horizon observations as null.
    complete=set(); signals={}; rejects={}; latest={}
    for kind,p,raw in live_db.execute("SELECT kind,product,payload FROM events WHERE kind IN ('signal','scan_complete','reject') ORDER BY id"):
        x=json.loads(raw)
        if kind=='scan_complete': complete.add(x.get('bar_end'))
        elif kind=='signal' and x.get('bar_end') is not None:
            key=(p,x['bar_end']); signals[key]=x; latest[p]=key
        elif kind=='reject' and p in latest:
            key=(p,x['bar_end']) if x.get('bar_end') is not None else latest[p]
            rejects[key]=x.get('reasons',[])
    out=[]
    for (p,t),s in signals.items():
        if t not in complete or s.get('reasons')!=[] or not s.get('close'): continue
        row={'product':p,'bar_end':t,'close':s['close'],'z':s.get('z'),'strict_rejection':rejects.get((p,t))}
        for h in HORIZONS:
            future=signals.get((p,t+h*60)) if t+h*60 in complete else None
            row[f'return_{h}m_pct']=100*(future['close']/s['close']-1) if future and future.get('close') else None
        out.append(row)
    return out

def export_shadow(data,live_db):
    data=Path(data); path=data/'shadow.sqlite'; closed=[]; active={}; decisions=[]
    if path.exists():
        with closing(connect(path)) as db:
            db.execute('BEGIN')
            closed=[json.loads(r) for (r,) in db.execute('SELECT payload FROM paper_closed ORDER BY id')]
            active=states(db); decisions=[json.loads(r) for (r,) in db.execute('SELECT payload FROM paper_decisions ORDER BY bar_end,product,variant')]
    fields=['variant','product','bar_end','opened','closed','entry_book_ts','exit_book_ts','budget','entry_price','exit_price','qty','entry_value','entry_fee','exit_value','exit_fee','debit','net_usd','net_return_pct','fee_rate','slippage_bps','target','stop','deadline','reason','hold_minutes','mfe_pct','mae_pct','max_gap_seconds','last_mark','strict_reasons','signal','exit_requested']
    csv_write(data/'shadow_trades.csv',closed,fields); csv_write(data/'shadow_active.csv',list(active.values()),fields)
    csv_write(data/'shadow_decisions.csv',decisions,['variant','product','bar_end','observed','strict_reasons','paper_reasons','entered'])
    forwards=forward_rows(live_db); csv_write(data/'shadow_forward_returns.csv',forwards,['product','bar_end','close','z','strict_rejection']+[f'return_{h}m_pct' for h in HORIZONS])
    summary={'paper_only':True,'variants':{},'forward_observations':len(forwards),'forward_horizons':{},'note':'Paper fills from sampled public L2; no actual orders, lot rounding, or exchange preview. Stops modeled as sampled market exits, not exchange stop limits. Missing forward prices remain null; overlapping signals are not independent.'}
    for v in VARIANTS:
        rows=[r for r in closed if r['variant']==v]; net=sum(r['net_usd'] for r in rows); wins=sum(r['net_usd']>0 for r in rows)
        summary['variants'][v]={'closed':len(rows),'wins':wins,'win_rate':wins/len(rows) if rows else None,'net_usd':net,'fees_usd':sum(r['entry_fee']+r['exit_fee'] for r in rows),'cash_available':START_CASH+net-(active[v]['debit'] if v in active else 0),'active':active[v]['product'] if v in active else None,'decisions':sum(r['variant']==v for r in decisions)}
    for h in HORIZONS:
        values=[r[f'return_{h}m_pct'] for r in forwards if r[f'return_{h}m_pct'] is not None]
        summary['forward_horizons'][str(h)]={'n':len(values),'mean_pct':sum(values)/len(values) if values else None}
    temp=data/'shadow_summary.json.tmp'; temp.write_text(json.dumps(summary,indent=2,allow_nan=False),encoding='utf-8'); temp.replace(data/'shadow_summary.json'); return summary

def status(data):
    path=Path(data)/'shadow.sqlite'
    if not path.exists(): return {'paper_only':True,'status':'Not initialized; start V0.2.4 unattended runner'}
    with closing(connect(path)) as db:
        db.execute('BEGIN'); active=states(db); result={}
        for v in VARIANTS:
            rows=[json.loads(raw) for (raw,) in db.execute('SELECT payload FROM paper_closed WHERE variant=?',(v,))]; s=active.get(v); net=sum(r['net_usd'] for r in rows)
            result[v]={'closed':len(rows),'net_usd':net,'cash_available':START_CASH+net-(s['debit'] if s else 0),'active':s,'seconds_since_last_mark':max(0,time.time()-s['last_mark']) if s else None}
        return {'paper_only':True,'variants':result}

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('command',choices=['status']); p.parse_args()
    print(json.dumps(status(Path(__file__).resolve().parent/'data'),indent=2,allow_nan=False))
