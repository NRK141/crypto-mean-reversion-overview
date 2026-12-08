"""Independent Coinbase Exchange public-data paper experiment. No trading API."""
import argparse
import csv
import datetime as dt
import json
import logging
import math
import sqlite3
import time
from pathlib import Path

import numpy as np
import requests

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger('mean_reversion')


def utc(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat()


def load_config(path):
    c = json.loads(Path(path).read_text())
    if c['bar_seconds'] != 300 or not 100 <= c['history_bars'] <= 288:
        raise ValueError('Only 5m bars, 100–288 history bars supported')
    if not 2 <= c['shock_bars'] <= 24 or c['book_samples'] < 3:
        raise ValueError('Invalid shock or confirmation window')
    if not 0 < c['allocation_fraction'] <= 1 or c['paper_capital'] <= 0:
        raise ValueError('Invalid paper capital/allocation')
    if not 0 <= c['taker_fee'] < .1 or not 0 <= c['extra_slippage_bps_per_side'] < 100:
        raise ValueError('Invalid cost assumptions')
    if len(set(c['watchlist'])) != len(c['watchlist']) or c['factors'] != ['BTC-USD','ETH-USD']:
        raise ValueError('Duplicate watchlist or unsupported factor list')
    if any(not p.endswith('-USD') or not p[:-4].isalnum() for p in c['watchlist']) or set(c['watchlist']) & set(c['factors']):
        raise ValueError('Watchlist must contain distinct USD altcoin pairs')
    if not 0 < c['near_band_bps'] < c['outer_band_bps'] or not 0 < c['stop_loss'] < 1:
        raise ValueError('Invalid bands/stop')
    return c


class PublicAPI:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent':'CCRR-paper-research/0.1','Cache-Control':'no-cache'})
        self.last = 0.

    def get(self, path, params=None):
        for attempt in range(3):
            time.sleep(max(0, .4 - (time.monotonic()-self.last)))
            self.last = time.monotonic()
            try:
                r = self.session.get('https://api.exchange.coinbase.com'+path, params=params, timeout=(4, 8))
                if r.status_code == 429 or r.status_code >= 500:
                    raise requests.RequestException(f'HTTP {r.status_code}')
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as exc:
                if attempt == 2:
                    raise RuntimeError(f'{path}: {type(exc).__name__}: {str(exc)[:180]}') from exc
                time.sleep(2**attempt)

    def candles(self, product, end, c):
        start = end-c['bar_seconds']*c['history_bars']
        raw = self.get(f'/products/{product}/candles', {'granularity':300, 'start':utc(start), 'end':utc(end)})
        return parse_candles(raw, start, end, 300)

    def book(self, product, c):
        before = time.time()
        raw = self.get(f'/products/{product}/book', {'level':2})
        now = time.time()
        return parse_book(raw, now, now-before, c)


def parse_candles(raw, start, end, step):
    rows = {}
    for r in raw:
        t = int(r[0])
        if start <= t < end:
            if t in rows:
                raise ValueError('Duplicate candle')
            values = [float(x) for x in r[1:6]]
            if len(values) != 5 or not all(math.isfinite(x) for x in values) or min(values[:4]) <= 0 or values[4] < 0:
                raise ValueError('Invalid candle')
            lo,hi,op,cl,vol = values
            if not lo <= min(op,cl) <= max(op,cl) <= hi:
                raise ValueError('Invalid OHLC bounds')
            rows[t] = values
    expected = list(range(start,end,step))
    if sorted(rows) != expected:
        raise ValueError(f'Missing/misaligned closed bars: {len(rows)}/{len(expected)}')
    return np.array([rows[t] for t in expected],dtype=float)


def signal(asset, btc, eth, c):
    """Fit factors strictly before shock; standardize same-horizon residual sums."""
    k = c['shock_bars']
    y = np.diff(np.log(asset[:,3])); x = np.column_stack([np.ones(len(y)),np.diff(np.log(btc[:,3])),np.diff(np.log(eth[:,3]))])
    beta, _, rank, _ = np.linalg.lstsq(x[:-k],y[:-k],rcond=None)
    if rank != 3:
        raise ValueError('Singular factor fit')
    e = y-x@beta
    reference = np.convolve(e[:-k], np.ones(k),mode='valid')
    sd = float(np.std(reference,ddof=1))
    if sd < 1e-6:
        raise ValueError('Degenerate residual volatility')
    shock = float(e[-k:].sum()); z = (shock-float(reference.mean()))/sd
    quote = asset[:,3]*asset[:,4]
    baseline = np.convolve(quote[:-k], np.ones(k),mode='valid')
    med = float(np.median(baseline))
    if med <= 0:
        raise ValueError('No reference volume')
    vr = float(quote[-k:].sum()/med)
    btc_move = float(np.expm1(x[-k:,1].sum()))
    recovery = float(np.expm1(max(0.,-shock*c['recovery_fraction'])))
    close = float(asset[-1,3])
    result = dict(z=z,residual=shock,volume_ratio=vr,quote_volume=float(quote.sum()),btc_move=btc_move,close=close,target=close*(1+recovery),beta_btc=float(beta[1]),beta_eth=float(beta[2]))
    reasons = []
    for fail,reason in [(z>c['entry_z'],'Z'),(shock>-c['min_residual_drop'],'RESIDUAL'),(vr<c['volume_ratio'],'VOLUME'),(quote.sum()<c['min_quote_volume_24h'],'LIQUIDITY'),(btc_move < -c['max_btc_shock_loss'],'BTC_SHOCK')]:
        if fail: reasons.append(reason)
    result['reasons']=reasons
    return result


def parse_book(raw, now, elapsed, c):
    stamp=dt.datetime.fromisoformat(raw['time'].replace('Z','+00:00')).timestamp()
    if elapsed>c['max_book_age_seconds'] or not -1 <= now-stamp <= c['max_book_age_seconds'] or raw.get('auction_mode',False):
        raise ValueError('Stale/slow/auction order book')
    def side(key, reverse):
        rows=[(float(r[0]),float(r[1])) for r in raw[key]]
        if not rows or any(not math.isfinite(p) or not math.isfinite(q) or p<=0 or q<=0 for p,q in rows) or len(set(p for p,q in rows))!=len(rows):
            raise ValueError('Invalid depth')
        return sorted(rows,reverse=reverse)
    bids=side('bids',True); asks=side('asks',False)
    b,a=bids[0][0],asks[0][0]
    if b>=a: raise ValueError('Crossed/locked book')
    mid=(b+a)/2
    # Bands measured from mid; spread is gated separately.
    def depths(bp):
        band=bp/10000
        if bids[-1][0]>mid*(1-band) or asks[-1][0]<mid*(1+band):
            raise ValueError('Depth does not cover requested band')
        bd=sum(p*q for p,q in bids if p>=mid*(1-band)); ad=sum(p*q for p,q in asks if p<=mid*(1+band))
        return bd,ad,(bd-ad)/(bd+ad) if bd+ad else 0.
    bd,ad,obi=depths(c['near_band_bps']); _,_,outer=depths(c['outer_band_bps'])
    micro=(a*bids[0][1]+b*asks[0][1])/(bids[0][1]+asks[0][1])
    return dict(stamp=stamp,receipt=now,outer_band_bps=c['outer_band_bps'],sequence=int(raw['sequence']),mid=mid,bid=b,ask=a,spread_bps=(a-b)/mid*10000,bid_depth=bd,ask_depth=ad,obi=obi,outer_obi=outer,micro_bps=(micro-mid)/mid*10000,bids=bids,asks=asks)


def walk(levels, qty):
    left=qty; total=0.
    for p,q in levels:
        take=min(q,left); total+=take*p; left-=take
        if left<=qty*1e-10: return total/qty
    raise ValueError('Insufficient displayed depth')


def net_return(buy,sell,c):
    f=c['taker_fee']; s=c['extra_slippage_bps_per_side']/10000
    return sell*(1-s)*(1-f)/(buy*(1+s)*(1+f))-1


def confirm(books,s,c,budget):
    if len(books)!=c['book_samples'] or any(b['sequence']<=a['sequence'] for a,b in zip(books,books[1:])):
        return ['BOOK_SEQUENCE']
    reasons=[]
    for b in books:
        if b['spread_bps']>c['max_spread_bps']: reasons.append('SPREAD')
        if min(b['bid_depth'],b['ask_depth'])<max(c['min_near_depth_usd'],5*budget): reasons.append('DEPTH')
        if b['obi']<c['min_imbalance'] or b['outer_obi']<0 or b['micro_bps']<0: reasons.append('PRESSURE')
    if books[-1]['mid']<books[0]['mid'] or books[-1]['bid_depth']<.8*books[0]['bid_depth']: reasons.append('RECOVERY')
    b=books[-1]
    if abs(b['mid']/s['close']-1)*10000>c['max_entry_drift_bps']: reasons.append('DRIFT')
    # Exit target represents mid; conservatively subtract half current spread.
    if net_return(b['ask'],s['target']*(1-b['spread_bps']/20000),c)<c['min_net_target']: reasons.append('COST_HURDLE')
    return sorted(set(reasons))


class Journal:
    def __init__(self,path,c):
        self.db=sqlite3.connect(path,timeout=5)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, product TEXT, opened REAL, closed REAL, qty REAL, entry REAL, outlay REAL, target REAL, stop REAL, exit REAL, net REAL, reason TEXT, signal TEXT, fee REAL, slip REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS one_open ON trades((1)) WHERE closed IS NULL;
        CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, product TEXT, payload TEXT);''')
        self.db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',('capital',str(c['paper_capital'])))
        self.db.commit(); self.db.row_factory=sqlite3.Row
    def log(self,kind,p,record):
        # Retain near-touch depth only; full books are used in memory for fill simulation.
        if 'bids' in record and 'asks' in record:
            mid=record['mid']; band=record['outer_band_bps']/10000; record={**record, 'bids':[(p,q) for p,q in record['bids'] if p>=mid*(1-band)], 'asks':[(p,q) for p,q in record['asks'] if p<=mid*(1+band)]}
        with self.db: self.db.execute('INSERT INTO observations(ts,kind,product,payload) VALUES (?,?,?,?)',(time.time(),kind,p,json.dumps(record,allow_nan=False)))
    def open(self): return self.db.execute('SELECT * FROM trades WHERE closed IS NULL').fetchone()
    def equity(self): return float(self.db.execute("SELECT value FROM meta WHERE key='capital'").fetchone()[0])+self.db.execute('SELECT COALESCE(SUM(net),0) FROM trades WHERE closed IS NOT NULL').fetchone()[0]
    def cooldown(self,p,minutes): return self.db.execute('SELECT 1 FROM trades WHERE product=? AND closed>?',(p,time.time()-minutes*60)).fetchone() is not None
    def enter(self,p,s,b,budget,c):
        fee=c['taker_fee']; slip=c['extra_slippage_bps_per_side']/10000
        qty=budget/(b['ask']*(1+slip)*(1+fee))
        # Scale down to fit budget if walking depth increases price.
        for _ in range(3):
            px=walk(b['asks'],qty)*(1+slip); qty=min(qty,budget/(px*(1+fee)))
        px=walk(b['asks'],qty)*(1+slip); outlay=qty*px*(1+fee)
        if outlay>budget*(1+1e-9) or budget>self.equity() or s['target']*(1-b['spread_bps']/20000)*(1-slip)*(1-fee)/(px*(1+fee))-1<c['min_net_target']:
            raise ValueError('Final fill fails budget/cost hurdle')
        with self.db: self.db.execute('INSERT INTO trades(product,opened,qty,entry,outlay,target,stop,signal,fee,slip) VALUES (?,?,?,?,?,?,?,?,?,?)',(p,time.time(),qty,px,outlay,s['target'],px*(1-c['stop_loss']),json.dumps(s),fee,slip))
        LOG.info('PAPER BUY %s qty=%.8f fill=%.8f target=%.8f',p,qty,px,s['target'])
    def close(self,row,b,reason):
        px=walk(b['bids'],row['qty'])*(1-row['slip']); net=row['qty']*px*(1-row['fee'])-row['outlay']
        with self.db: self.db.execute('UPDATE trades SET closed=?,exit=?,net=?,reason=? WHERE id=? AND closed IS NULL',(time.time(),px,net,reason,row['id']))
        LOG.info('PAPER SELL %s net=%+.4f reason=%s',row['product'],net,reason)
    def export(self,path):
        cur=self.db.execute('SELECT * FROM trades ORDER BY id')
        with open(path,'w',newline='',encoding='utf-8') as f:
            w=csv.writer(f); w.writerow([x[0] for x in cur.description]); w.writerows(cur)


def scan(api,j,c):
    end=int((time.time()-5)//300)*300
    btc,eth=[api.candles(p,end,c) for p in c['factors']]
    candidates=[]
    for p in c['watchlist']:
        try:
            s=signal(api.candles(p,end,c),btc,eth,c); s['bar_end']=end
            j.log('signal',p,s)
            if not s['reasons'] and not j.cooldown(p,c['cooldown_minutes']): candidates.append((p,s))
        except (RuntimeError,ValueError,KeyError,TypeError,IndexError,np.linalg.LinAlgError) as exc:
            LOG.warning('SKIP %s %s',p,exc); j.log('data_reject',p,{'error':str(exc)})
    LOG.info('SCAN end=%s watchlist=%d candidates=%d',utc(end),len(c['watchlist']),len(candidates))
    for p,s in sorted(candidates,key=lambda item:item[1]['z'])[:c['max_candidates']]:
        books=[]
        try:
            for i in range(c['book_samples']):
                if i: time.sleep(c['book_interval_seconds'])
                b=api.book(p,c); books.append(b); j.log('book',p,b)
            budget=j.equity()*c['allocation_fraction']
            reasons=confirm(books,s,c,budget)
            if time.time()-end>c['max_scan_age_seconds'] or time.time()-books[-1]['stamp']>c['max_book_age_seconds']: reasons.append('STALE')
            j.log('confirmation',p,{'reasons':reasons,'bar_end':end})
            if reasons: LOG.info('REJECT %s %s',p,','.join(reasons)); continue
            j.enter(p,s,books[-1],budget,c); break
        except (RuntimeError,ValueError,KeyError,TypeError,IndexError) as exc:
            LOG.warning('BOOK/ENTRY REJECT %s %s',p,exc); j.log('data_reject',p,{'error':str(exc)})


def monitor(api,j,c,row):
    b=api.book(row['product'],c); j.log('position_book',row['product'],b)
    reason='STOP' if b['bid']<=row['stop'] else 'TARGET' if b['bid']>=row['target'] else 'TIME' if time.time()-row['opened']>=c['max_hold_minutes']*60 else None
    if reason: j.close(row,b,reason)


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('command',choices=['doctor','once','run','status','export']); parser.add_argument('--config',default=str(ROOT/'config.json')); args=parser.parse_args(); c=load_config(args.config)
    data=ROOT/'data'; data.mkdir(exist_ok=True); logging.basicConfig(level=logging.INFO,format='%(asctime)s | %(levelname)s | %(message)s',handlers=[logging.StreamHandler(),logging.FileHandler(data/'research.log',encoding='utf-8')])
    j=Journal(data/'paper.sqlite',c); api=PublicAPI()
    if args.command=='status':
        row=j.open(); print(json.dumps({'mode':'PAPER ONLY','realized_equity':j.equity(),'open':dict(row) if row else None},indent=2)); return
    if args.command=='export': j.export(data/'paper_trades.csv'); print(data/'paper_trades.csv'); return
    if args.command=='doctor':
        end=int((time.time()-5)//300)*300; arr=api.candles('BTC-USD',end,c); b=api.book('BTC-USD',c); print(f'PUBLIC DATA OK: {len(arr)} closed bars, spread={b["spread_bps"]:.2f} bps, book age={time.time()-b["stamp"]:.2f}s; PAPER ONLY'); return
    # OS-held lock, released automatically on process exit; no stale PID deletion.
    with open(data/'runner.lock','a+b') as lock:
        lock.seek(0,2)
        if lock.tell()==0: lock.write(b'0'); lock.flush()
        lock.seek(0)
        if __import__('os').name=='nt':
            import msvcrt; msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl; fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        last_end=None
        while True:
            try:
                row=j.open(); end=int((time.time()-5)//300)*300
                if row:
                    last_end=end; monitor(api,j,c,row)
                elif end!=last_end:
                    last_end=end; scan(api,j,c)
            except (RuntimeError,ValueError,KeyError,TypeError,IndexError) as exc:
                LOG.error('CYCLE FAILED (no synthetic fills): %s',exc); j.log('cycle_error','',{'error':str(exc)})
                if args.command=='once': raise
            if args.command=='once': break
            time.sleep(c['monitor_seconds'])

if __name__=='__main__':
    main()
