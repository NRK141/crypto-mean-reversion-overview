"""Opt-in Coinbase Advanced spot execution. Never share portfolio with momentum bot."""
import argparse, contextlib, csv, json, logging, os, re, sqlite3, time, uuid
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from pathlib import Path
import requests
from mean_reversion import ROOT, PublicAPI, load_config, signal, confirm, net_return, utc

from live_universe import Universe, transient, select
from live_journal import quote, observation, export as export_journal

LOG=logging.getLogger('live')
D=lambda x: Decimal(str(x))
CAP=D('25')
TERMINAL={'FILLED','CANCELLED','CANCELED','FAILED','EXPIRED'}
ACTIVE={'OPEN','PENDING','QUEUED','CANCEL_QUEUED','EDIT_QUEUED'}

def dec(x):
    v=D(x)
    if not v.is_finite() or v<0: raise ValueError('Invalid exchange numeric value')
    return v

def floor(x,step):
    if step<=0: raise ValueError('Invalid increment')
    return (x/step).to_integral_value(rounding=ROUND_DOWN)*step

def ceil(x,step): return (x/step).to_integral_value(rounding=ROUND_UP)*step

def fmt(x): return format(x,'f')

def entry_size(cash, price, step, rate):
    budget=min(CAP,dec(cash)); reserve=dec(rate)+D('.001')
    if not price>0 or reserve>=D('.1'): raise ValueError('Invalid price/fee rate')
    return budget,floor(budget/(price*(1+reserve)),step)

class APIError(RuntimeError):
    def __init__(self, method, path, response):
        self.status = response.status_code
        # Only bounded, sanitized error metadata; never headers, credentials or raw HTML.
        parts=[]
        try:
            obj=response.json()
            for k in ('error','code','message'):
                v=obj.get(k)
                if isinstance(v,(str,int)):
                    v=str(v)
                    v=re.sub(r'(?is)-----BEGIN .*?-----.*?-----END .*?-----','[redacted]',v)
                    v=re.sub(r'(?i)bearer\s+\S+|(?:organizations|orgs)/\S+|[A-Za-z0-9_-]{30,}(?:\.[A-Za-z0-9_-]+)*','[redacted]',v)
                    v=' '.join(v.split())[:180]
                    parts.append(f'{k}={v}')
        except (ValueError,AttributeError,TypeError): pass
        super().__init__(f'Advanced API {method} {path}: HTTP {self.status}' + (' | '+'; '.join(parts) if parts else ''))

class API:
    def __init__(self, cfg):
        from coinbase import jwt_generator
        self.jwt=jwt_generator; self.session=requests.Session()
        self.portfolio=str(uuid.UUID(cfg['portfolio_uuid'])) if cfg.get('portfolio_uuid') else None
        key=json.loads((ROOT/'live_key.json').read_text(encoding='utf-8-sig'))
        self.name=key['name']; self.secret=key['privateKey']
    def request(self,method,path,params=None,body=None):
        path='/api/v3/brokerage'+path
        token=self.jwt.build_rest_jwt(self.jwt.format_jwt_uri(method,path),self.name,self.secret)
        r=self.session.request(method,'https://api.coinbase.com'+path,params=params,json=body,headers={'Authorization':'Bearer '+token},timeout=(5,10))
        if not r.ok: raise APIError(method,path,r)
        return r.json()
    def get(self,p,params=None):
        # Only idempotent reads are retried; each attempt signs a new JWT.
        for attempt in range(2):
            try: return self.request('GET',p,params=params)
            except Exception as ex:
                if attempt or not transient(ex): raise
                LOG.warning('GET transient failure; retrying %s (%s)',p,type(ex).__name__)
                time.sleep(.5)
    def post(self,p,b): return self.request('POST',p,body=b)
    def permissions(self):
        p=self.get('/key_permissions')
        if p.get('portfolio_uuid')!=self.portfolio or p.get('can_view') is not True or p.get('can_trade') is not True or p.get('can_transfer') is not False:
            raise RuntimeError('Require matching dedicated portfolio, view+trade, no transfer permission')
    def accounts(self):
        result={}; cursor=None; seen=set()
        for _ in range(100):
            p=self.get('/accounts',{'limit':250,**({'cursor':cursor} if cursor else {})})
            for a in p['accounts']:
                if a.get('retail_portfolio_id') and a['retail_portfolio_id']!=self.portfolio: raise RuntimeError('Account portfolio mismatch')
                cur=a['currency']; available=dec(a['available_balance']['value']); held=dec(a['hold']['value'])
                if cur in result: raise RuntimeError('Duplicate currency account; manual review')
                result[cur]=(available,held)
            if not p['has_next']: return result
            cursor=p['cursor']
            if not cursor or cursor in seen: break
            seen.add(cursor)
        raise RuntimeError('Account pagination incomplete')
    def orders(self, active=False, product=None):
        # Do not send repeated status/product query parameters: some deployments
        # reject these. Read all pages in the key's portfolio and filter locally.
        # A 400 on the initial request permits smaller/unset page-size retries ONLY.
        # Never turn an error or incomplete history into an empty order list.
        cursor=None; seen=set(); result={}; page_limit=100
        for page in range(100):
            while True:
                params={'limit':page_limit} if page_limit is not None else {}
                if cursor: params['cursor']=cursor
                try:
                    p=self.get('/orders/historical/batch',params)
                    break
                except APIError as ex:
                    if page!=0 or ex.status!=400 or page_limit is None: raise
                    page_limit=50 if page_limit==100 else None
                    LOG.warning('Order history initial query rejected; retrying with limit=%s',page_limit)
            if p.get('proof_token_required'): raise RuntimeError('Order history requires additional authentication')
            if not isinstance(p.get('orders'),list) or type(p.get('has_next')) is not bool:
                raise RuntimeError('Malformed order history; no trading')
            for o in p['orders']:
                self.check_order_portfolio(o)
                if not isinstance(o.get('order_id'),str) or not o['order_id'] or not o.get('product_id') or not isinstance(o.get('status'),str) or not o['status']:
                    raise RuntimeError('Incomplete order identity/status; no trading')
                if o['order_id'] in result and result[o['order_id']]!=o:
                    raise RuntimeError('Order history changed during pagination; retry')
                result[o['order_id']]=o
            if not p['has_next']:
                # Unknown/new states count as active rather than disappearing.
                return [o for o in result.values() if (not product or o['product_id']==product) and (not active or o['status'] not in TERMINAL)]
            cursor=p.get('cursor')
            if not isinstance(cursor,str) or not cursor or cursor in seen: break
            seen.add(cursor)
        raise RuntimeError('Order pagination incomplete')
    def check_order_portfolio(self,o):
        if not isinstance(o,dict): raise RuntimeError('Malformed order record')
        if o.get('retail_portfolio_id') and o['retail_portfolio_id']!=self.portfolio:
            raise RuntimeError('Order portfolio mismatch; no trading')
    def order(self,oid):
        o=self.get('/orders/historical/'+oid)['order']; self.check_order_portfolio(o); return o
    def product(self,p):
        r=self.get('/products/'+p,{'get_tradability_status':'true'})
        if r.get('product_id')!=p or r.get('product_type')!='SPOT' or r.get('quote_currency_id')!='USD' or r.get('trading_disabled') or r.get('cancel_only') or r.get('post_only') or r.get('limit_only') or r.get('is_disabled') or r.get('auction_mode') or r.get('view_only'):
            raise ValueError('Product not available for live spot trading')
        return r
    def fee(self): return dec(self.get('/transaction_summary',{'product_type':'SPOT'})['fee_tier']['taker_fee_rate'])
    def submit(self,body): return self.post('/orders',body)
    def preview(self,body): return self.post('/orders/preview',body)
    def cancel(self,oid): return self.post('/orders/batch_cancel',{'order_ids':[oid]})

class Store:
    def __init__(self,path,portfolio):
        self.db=sqlite3.connect(path,timeout=5)
        try:
            self.db.execute('PRAGMA journal_mode=WAL'); self.db.execute('PRAGMA synchronous=FULL')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT); CREATE TABLE IF NOT EXISTS active(slot INTEGER PRIMARY KEY CHECK(slot=1),payload TEXT NOT NULL); CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, closed REAL, product TEXT,payload TEXT); CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,ts REAL,kind TEXT,product TEXT,payload TEXT);''')
            with self.db:
                self.db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)',('portfolio',portfolio))
            if self.db.execute("SELECT v FROM settings WHERE k='portfolio'").fetchone()[0]!=portfolio: raise RuntimeError('Database bound to different portfolio')
        except BaseException:
            self.db.close()
            raise
    def state(self):
        r=self.db.execute('SELECT payload FROM active WHERE slot=1').fetchone(); return json.loads(r[0]) if r else None
    def start(self,s):
        with self.db: self.db.execute('INSERT INTO active VALUES(1,?)',(json.dumps(s,allow_nan=False),))
    def save(self,s):
        with self.db:
            if self.db.execute('UPDATE active SET payload=? WHERE slot=1',(json.dumps(s,allow_nan=False),)).rowcount!=1: raise RuntimeError('Missing active state')
    def log(self,k,p,v):
        with self.db: self.db.execute('INSERT INTO events(ts,kind,product,payload) VALUES(?,?,?,?)',(time.time(),k,p,json.dumps(v,allow_nan=False)))
    def finish(self,s,reason):
        s={**s,'reason':reason,'closed':time.time()}
        with self.db:
            self.db.execute('INSERT INTO history(closed,product,payload) VALUES(?,?,?)',(s['closed'],s['product'],json.dumps(s,allow_nan=False)))
            self.db.execute('DELETE FROM active WHERE slot=1')
    def cooldown(self,p,minutes): return bool(self.db.execute('SELECT 1 FROM history WHERE product=? AND closed>?',(p,time.time()-60*minutes)).fetchone())
    def export(self,path):
        with open(path,'w',newline='',encoding='utf-8') as f:
            w=csv.writer(f); w.writerow(['product','opened','closed','reason','entry_qty','entry_value','entry_fee','sold_qty','sold_value','sold_fee','net_usd','order_ids'])
            for (raw,) in self.db.execute('SELECT payload FROM history ORDER BY id'):
                s=json.loads(raw); w.writerow([s.get(k,'') for k in ('product','opened','closed','reason','qty','buy_value','buy_fee','sold_qty','sold_value','sold_fee','net')]+[json.dumps(s.get('orders',[]))])

class Engine:
    def __init__(self,api,public,store,c): self.api=api; self.public=public; self.j=store; self.c=c; self.universe=Universe(); self.shadow=None
    def flat_cash(self):
        if self.j.state(): raise RuntimeError('Position or pending intent exists')
        if self.api.orders(active=True): raise RuntimeError('Untracked active orders in dedicated portfolio')
        a=self.api.accounts()
        if any(held>0 or (cur!='USD' and avail>0) for cur,(avail,held) in a.items()): raise RuntimeError('Portfolio not cash-only/flat; reconcile holdings or holds before entries')
        return a.get('USD',(D(0),D(0)))[0]
    def prepare(self,p,s,b):
        cash=self.flat_cash(); prod=self.api.product(p); rate=self.api.fee(); c={**self.c,'taker_fee':float(rate)}
        if self.universe.cached:
            if prod.get('product_id')!=p or prod.get('view_only') is not False or select([prod],c,float(min(CAP,cash)),1)[0]!=[p]: raise ValueError('Cached universe candidate not freshly verified tradable')
        step=dec(prod['base_increment']); tick=dec(prod['price_increment']); price=ceil(dec(b['ask'])*(1+D('.001')),tick)
        budget,qty=entry_size(cash,price,step,rate)
        if qty<=0 or qty<dec(prod['base_min_size']) or qty*price<dec(prod['quote_min_size']): raise ValueError('Available cash below product minimum')
        if qty*price*(1+rate+D('.001'))>budget: raise ValueError('Budget exceeded')
        if net_return(float(price),s['target']*(1-b['spread_bps']/20000),c)<c['min_net_target']: raise ValueError('Final limit price fails cost hurdle')
        body={'product_id':p,'side':'BUY','order_configuration':{'limit_limit_fok':{'base_size':fmt(qty),'limit_price':fmt(price)}}}
        preview=self.api.preview(body)
        if preview.get('errs') or not preview.get('preview_id'): raise ValueError('Entry preview rejected or incomplete')
        commission=dec(preview['commission_total'])
        if max(qty*price+commission,dec(preview['order_total']))>budget: raise ValueError('Preview exceeds total debit cap')
        if not any(dec(level[0])<=price for level in b['asks']) or sum(dec(level[1]) for level in b['asks'] if dec(level[0])<=price)<qty: raise ValueError('Insufficient depth within entry limit')
        if time.time()-b['stamp']>c['max_book_age_seconds'] or time.time()-s['bar_end']>c['max_scan_age_seconds']: raise ValueError('Stale before submission')
        if self.universe.cached and not 0<=time.time()-self.universe.stamp<=c.get('live_universe_cache_max_seconds',3600): raise ValueError('Universe cache expired before submission')
        state={'product':p,'opened':time.time(),'phase':'BUY','budget':fmt(budget),'signal':s,'step':fmt(step),'tick':fmt(tick),'qty':'0','buy_value':'0','buy_fee':'0','sold_qty':'0','sold_value':'0','sold_fee':'0','orders':[], 'telemetry_version':'0.2.4','trade_id':str(uuid.uuid4()),'entry_quote':quote(b),'entry_limit':fmt(price),'requested_qty':fmt(qty),'preview_fee':fmt(commission),'fee_rate_at_entry':fmt(rate)}
        body['preview_id']=preview['preview_id']
        if (ROOT/'data'/'halt_live_entries.flag').exists() or (ROOT/'data'/'stop_live_requested.flag').exists(): return
        self.intent(state,body,new=True,reference=quote(b))
    def intent(self,s,body,new=False,reference=None):
        # Commit exact request and client id BEFORE network I/O. Never retry POST blindly.
        body={**body,'client_order_id':str(uuid.uuid4())}; s['intent']={'body':body,'id':None,'created':time.time(),'reference':reference or {}}
        (self.j.start if new else self.j.save)(s)
        self.j.log('intent',s['product'],body)
        self.send(s)
    def send(self,s):
        i=s['intent']; r=self.api.submit(i['body']); self.j.log('ack',s['product'],r)
        oid=(r.get('success_response') or {}).get('order_id')
        if not oid: raise RuntimeError('Order not acknowledged; intent retained; verify Coinbase before intervention')
        i['id']=oid; i['ack_seconds']=max(0,time.time()-i['created']); self.j.save(s)
    def resolve(self,s):
        i=s['intent']; body=i['body']
        if not i['id']:
            matches=[o for o in self.api.orders(product=s['product']) if o.get('client_order_id')==body['client_order_id']]
            if len(matches)!=1: raise RuntimeError('Unknown order outcome; no resubmission; check Coinbase manually')
            i['id']=matches[0]['order_id']; self.j.save(s)
        o=self.api.order(i['id'])
        if o.get('order_id')!=i['id'] or o.get('client_order_id')!=body['client_order_id'] or o.get('product_id')!=s['product'] or o.get('side')!=body['side']:
            raise RuntimeError('Order identity mismatch')
        if o['status'] not in TERMINAL|ACTIVE: raise RuntimeError('Unknown order status')
        # Persist only changed exchange order observations. Aggregate fills are
        # provisional until terminal reconciliation; no double-counting.
        observed={k:o.get(k) for k in ('status','filled_size','filled_value','total_fees','average_filled_price','number_of_fills','created_time','last_fill_time')}
        if observed!=i.get('last_observation'):
            i['last_observation']=observed; i['last_observed_ts']=time.time(); self.j.save(s)
            self.j.log('order_observation',s['product'],{'trade_id':s.get('trade_id'),'order_id':o['order_id'],'client_order_id':body['client_order_id'],**observed})
        return o
    def record_terminal(self,s,o):
        qty,val,fee=[dec(o[k]) for k in ('filled_size','filled_value','total_fees')]
        native=o.get('total_fees_native') or {}
        if native.get('currency') and native['currency']!='USD': raise RuntimeError('Non-USD fee accounting requires reconciliation')
        if (qty==0)!=(val==0) or (qty==0 and fee!=0): raise RuntimeError('Inconsistent terminal fill')
        if o['status']=='FILLED' and qty==0: raise RuntimeError('Filled order without quantity')
        if qty>0:
            px=dec(o['average_filled_price'])
            if px<=0 or abs(qty*px-val)>max(D('.01'),val*D('.001')): raise RuntimeError('Fill value mismatch')
        i=s.get('intent',{}); body=i.get('body',{}); kind,details=next(iter(body.get('order_configuration',{'unknown':{}}).items()))
        role='BUY' if o['side']=='BUY' else 'STOP' if kind.startswith('stop_limit') else 'SELL'
        s['orders'].append({'id':o['order_id'],'side':o['side'],'status':o['status'],'qty':fmt(qty),'value':fmt(val),'fee':fmt(fee),'client_order_id':body.get('client_order_id'),'role':role,'requested_qty':details.get('base_size'),'order_type':kind,'limit_price':details.get('limit_price'),'stop_price':details.get('stop_price'),'reference':i.get('reference',{}),'intent_created':i.get('created'),'ack_seconds':i.get('ack_seconds'),'terminal_observed':time.time(),'exchange_created_time':o.get('created_time'),'exchange_last_fill_time':o.get('last_fill_time'),'number_of_fills':o.get('number_of_fills')})
        if o['side']=='BUY':
            s['qty']=fmt(qty); s['buy_value']=fmt(val); s['buy_fee']=fmt(fee)
            if qty>0: s['entry_fill_observed']=time.time()
        else:
            for k,v in [('sold_qty',qty),('sold_value',val),('sold_fee',fee)]: s[k]=fmt(dec(s[k])+v)
        s.pop('intent'); return qty
    def remaining(self,s):
        rem=dec(s['qty'])-dec(s['sold_qty'])
        if rem<0: raise RuntimeError('Oversell detected')
        return rem
    def verified_sell_size(self,s):
        rem=self.remaining(s); available,held=self.api.accounts().get(s['product'][:-4],(D(0),D(0)))
        if held or available!=rem: raise RuntimeError('Balance settlement or mismatch: wait/reconcile; no new order')
        qty=floor(rem,dec(s['step']))
        if qty!=rem or qty<=0: raise RuntimeError('Unsellable residual/dust; manual reconciliation required')
        if self.api.orders(active=True): raise RuntimeError('Unexpected active order; no sell submitted')
        return qty
    def sell(self,s,protect):
        qty=self.verified_sell_size(s); p=s['product']; b=self.public.book(p,self.c)
        observation(s,b,time.time())
        if protect and dec(b['bid'])>dec(s['stop']):
            stop=dec(s['stop']); limit=floor(stop*D('.985'),dec(s['tick']))
            if limit<=0 or limit>=stop: raise RuntimeError('Invalid protection prices')
            config={'stop_limit_stop_limit_gtc':{'base_size':fmt(qty),'stop_price':fmt(stop),'limit_price':fmt(limit),'stop_direction':'STOP_DIRECTION_STOP_DOWN'}}
            s['phase']='STOP'
        else:
            config={'market_market_ioc':{'base_size':fmt(qty)}}; s['phase']='SELL'
        self.intent(s,{'product_id':p,'side':'SELL','order_configuration':config},reference=quote(b))
    def finish(self,s,reason):
        if self.remaining(s)!=0: raise RuntimeError('Cannot close residual position')
        a=self.api.accounts(); av,held=a.get(s['product'][:-4],(D(0),D(0)))
        if av or held or self.api.orders(active=True): raise RuntimeError('Final balance/order settlement not confirmed')
        s['net']=fmt(dec(s['sold_value'])-dec(s['sold_fee'])-dec(s['buy_value'])-dec(s['buy_fee'])); self.j.finish(s,reason)
        LOG.info('LIVE CLOSED %s net=%s reason=%s',s['product'],s['net'],reason)
    def cycle(self):
        s=self.j.state()
        if not s: return
        phase=s['phase']; p=s['product']
        if phase=='FINAL': self.finish(s,s['exit_reason']); return
        if phase=='PROTECT': self.sell(s,True); return
        if phase=='EXIT': self.sell(s,False); return
        o=self.resolve(s); status=o['status']
        if phase=='BUY':
            if status not in TERMINAL:
                if time.time()-s['intent']['created']>30: self.api.cancel(o['order_id'])
                return
            qty=self.record_terminal(s,o)
            if qty==0: self.j.finish(s,'NO_FILL'); return
            s['stop']=fmt(floor(dec(o['average_filled_price'])*(1-dec(self.c['stop_loss'])),dec(s['tick'])))
            s['phase']='PROTECT'; self.j.save(s)
            if dec(s['buy_value'])+dec(s['buy_fee'])>dec(s['budget']):
                (ROOT/'data'/'halt_live_entries.flag').touch(); LOG.critical('Entry debit exceeded budget; future entries halted')
            self.sell(s,True); return
        if phase=='STOP':
            if status=='OPEN' and not s.get('protection_open_observed'):
                s['protection_open_observed']=time.time(); self.j.save(s)
            if status in ACTIVE and status!='OPEN': LOG.warning('Protection status not confirmed OPEN: %s',status)
            if status in TERMINAL:
                self.record_terminal(s,o)
                s['phase']='FINAL' if self.remaining(s)==0 else 'EXIT'; s['exit_reason']=s.get('exit_reason','EXCHANGE_STOP' if self.remaining(s)==0 else 'STOP_TERMINAL_REMAINDER'); self.j.save(s); return
            b=self.public.book(p,self.c)
            observation(s,b,time.time()); self.j.save(s)
            reason='TARGET' if b['bid']>=s['signal']['target'] else 'TIME' if time.time()-s['opened']>=60*self.c['max_hold_minutes'] else 'STOP_GAP' if dec(b['bid'])<dec(s['stop'])*D('.985') else None
            if reason:
                s['exit_reason']=reason; s['exit_decision_quote']=quote(b); s['exit_decision_ts']=time.time(); s['phase']='CANCEL'; self.j.save(s); self.j.log('exit_decision',p,{'reason':reason,'quote':quote(b)}); self.api.cancel(o['order_id'])
            return
        if phase=='CANCEL':
            if status not in TERMINAL:
                self.api.cancel(o['order_id']); return
            self.record_terminal(s,o); s['phase']='FINAL' if self.remaining(s)==0 else 'EXIT'; self.j.save(s); return
        if phase=='SELL':
            if status not in TERMINAL: return
            qty=self.record_terminal(s,o); s['phase']='FINAL' if self.remaining(s)==0 else 'EXIT'; s.setdefault('exit_reason','EMERGENCY_EXIT'); self.j.save(s)
            if qty==0:
                LOG.critical('Sell did not fill; remaining exposure retained; retry only on next cycle after reconciliation')
            return
        raise RuntimeError('Unknown state phase')
    def scan(self,end=None):
        end=int((time.time()-5)//300)*300 if end is None else end
        cash=self.flat_cash(); budget=float(min(CAP,cash))
        if budget<=0: return
        c={**self.c,'taker_fee':float(self.api.fee())}; members=self.universe.get(self.api,c,budget,self.j)
        if not members: LOG.warning('LIVE UNIVERSE empty; no entries'); return
        btc,eth=[self.public.candles(p,end,c) for p in c['factors']]; candidates=[]
        evaluated=0; rejected=0
        for p in members:
            if time.time()-end>c['max_scan_age_seconds']:
                self.j.log('scan_abort','',{'reason':'STALE_SCAN','bar_end':end,'evaluated':evaluated,'universe':len(members)}); LOG.warning('LIVE SCAN ABORT stale; no entries'); return
            try:
                s=signal(self.public.candles(p,end,c),btc,eth,c); s['bar_end']=end; self.j.log('signal',p,s); evaluated+=1
                if not s['reasons']:
                    if not self.j.cooldown(p,c['cooldown_minutes']): candidates.append((p,s))
                    else: self.j.log('reject',p,{'reasons':['COOLDOWN'],'bar_end':end})
            except Exception as e: rejected+=1; self.j.log('data_reject',p,{'error':str(e)[:200]})
        if evaluated/len(members)<.8 or time.time()-end>c['max_scan_age_seconds']:
            self.j.log('scan_abort','',{'reason':'COVERAGE_OR_STALE','bar_end':end,'evaluated':evaluated,'universe':len(members)}); LOG.warning('LIVE SCAN ABORT coverage/stale %d/%d; no entries',evaluated,len(members)); return
        self.j.log('scan_complete','',{'bar_end':end,'universe':len(members),'evaluated':evaluated,'data_rejects':rejected,'candidates':len(candidates),'budget':budget,'cached_universe':self.universe.cached})
        LOG.info('LIVE SCAN end=%s universe=%d evaluated=%d data_rejects=%d candidates=%d budget=%.2f',utc(end),len(members),evaluated,rejected,len(candidates),budget)
        ranked=sorted(candidates,key=lambda item:item[1]['z'])
        for p,s in ranked[c['max_candidates']:]: self.j.log('reject',p,{'reasons':['SHORTLIST_CAP'],'bar_end':end})
        for p,s in ranked[:c['max_candidates']]:
            try:
                books=[]
                for i in range(c['book_samples']):
                    if i: time.sleep(c['book_interval_seconds'])
                    b=self.public.book(p,c); books.append(b); self.j.log('book',p,{k:v for k,v in b.items() if k not in ('bids','asks')})
                reasons=confirm(books,s,c,budget)
                if self.shadow is not None:
                    try: self.shadow.offer(p,s,books,reasons,c,budget)
                    except Exception as ex: LOG.warning('SHADOW enqueue failed: %s',str(ex)[:150])
                if reasons: self.j.log('reject',p,{'reasons':reasons,'bar_end':end}); continue
                if (ROOT/'data'/'halt_live_entries.flag').exists() or (ROOT/'data'/'stop_live_requested.flag').exists(): return
                self.prepare(p,s,books[-1]); return
            except Exception as e:
                LOG.warning('ENTRY %s: %s',p,str(e)[:200]); self.j.log('entry_error',p,{'error':str(e)[:200]})
                if self.j.state(): return

@contextlib.contextmanager
def lock(path):
    with open(path,'a+b') as f:
        f.seek(0,2)
        if not f.tell(): f.write(b'0'); f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl; fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield

def main():
    p=argparse.ArgumentParser(); p.add_argument('command',choices=['identify','doctor','run','status','export','universe','halt','resume']); p.add_argument('--confirm-live',action='store_true'); args=p.parse_args()
    data=ROOT/'data'; data.mkdir(exist_ok=True); flag=data/'halt_live_entries.flag'
    logging.basicConfig(level=logging.INFO,format='%(asctime)s | %(levelname)s | %(message)s',handlers=[logging.StreamHandler(),logging.FileHandler(data/'live.log',encoding='utf-8')])
    cfg=json.loads((ROOT/'live_config.json').read_text(encoding='utf-8-sig'))
    if args.command=='identify':
        print(json.dumps(API({}).get('/key_permissions'),indent=2)); return
    try: portfolio=str(uuid.UUID(cfg['portfolio_uuid']))
    except (ValueError,KeyError,TypeError,AttributeError): raise RuntimeError('Invalid portfolio_uuid in live_config.json; run identify_live.cmd and enter the dedicated portfolio UUID') from None
    c=load_config(ROOT/'config.json'); j=Store(data/'live.sqlite',portfolio)
    if args.command=='status': print(json.dumps({'active':j.state(),'halted':flag.exists()},indent=2)); return
    if args.command=='export':
        j.export(data/'live_trades.csv'); print(json.dumps(export_journal(j.db,data),indent=2))
        from shadow_research import export_shadow
        print(json.dumps(export_shadow(data,j.db),indent=2)); return
    if args.command=='halt': flag.touch(); print('New entries halted; existing position management continues'); return
    api=API(cfg); api.permissions(); e=Engine(api,PublicAPI(),j,c)
    if args.command=='doctor':
        a=api.accounts(); print('AUTH OK | dedicated portfolio verified | fee rate',api.fee(),'| USD available',a.get('USD',(0,0))[0]); print('Active state:',j.state()); print('Active order count:',len(api.orders(active=True)))
        if not j.state(): print('Flat entry budget:',min(CAP,e.flat_cash()))
        print('READ ONLY: no orders submitted'); return
    if args.command=='universe':
        budget=float(min(CAP,api.accounts().get('USD',(D(0),D(0)))[0])); members=e.universe.get(api,c,budget,j)
        print(json.dumps({'budget':budget,'members':members,'count':len(members)},indent=2)); print('READ ONLY EXCHANGE: no orders submitted'); return
    if args.command=='resume':
        with lock(data/'live.lock'):
            if j.state(): raise RuntimeError('Reconcile open state before resuming')
            e.flat_cash(); flag.unlink(missing_ok=True)
        return
    if not args.confirm_live or cfg.get('enable_live') is not True or cfg.get('dedicated_portfolio_confirmed') is not True: raise RuntimeError('Explicit live opt-in and dedicated portfolio confirmation required')
    with lock(data/'live.lock'):
        last=None; heartbeat=0
        stop=data/'stop_live_requested.flag'
        from shadow_research import ShadowWorker
        if c.get('shadow_enabled',True) is True:
            try: e.shadow=ShadowWorker(data,c); e.shadow.start()
            except Exception as ex: LOG.warning('SHADOW DISABLED: %s',str(ex)[:200]); e.shadow=None
        LOG.info('Mean Reversion V0.2.4 live runner started; stop request drains to verified flat')
        while True:
            try:
                if time.monotonic()-heartbeat>=60 or heartbeat==0:
                    current=j.state(); LOG.info('LIVE HEARTBEAT phase=%s halted=%s stop_requested=%s',current['phase'] if current else 'FLAT',flag.exists(),stop.exists()); heartbeat=time.monotonic()
                if j.state(): e.cycle(); last=int((time.time()-5)//300)*300
                elif stop.exists():
                    e.flat_cash()
                    LOG.info('Graceful stop: verified flat; no active orders or holds')
                    if e.shadow is not None: e.shadow.stop()
                    return
                elif not flag.exists():
                    end=int((time.time()-5)//300)*300
                    if end!=last: last=end; e.scan(end)
            except Exception as ex:
                LOG.error('LIVE CYCLE BLOCKED: %s',str(ex)[:240]); j.log('cycle_error','',{'error':str(ex)[:240]})
            time.sleep(2 if j.state() and j.state()['phase']!='STOP' else c['monitor_seconds'])
if __name__=='__main__':
    try: main()
    except (RuntimeError,ValueError,OSError,KeyError) as ex:
        LOG.error('LIVE COMMAND FAILED: %s',str(ex)[:500]); raise SystemExit(1) from None
