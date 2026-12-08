"""Read-only journal reports. Exchange order aggregates, not reconstructed individual fills."""
import csv, json, math, statistics, time
from pathlib import Path
from decimal import Decimal
from mean_reversion import utc

def number(x):
    try:
        n=float(x); return n if math.isfinite(n) else None
    except (ValueError,TypeError,OverflowError): return None

def ratio(a,b,scale=1):
    a,b=number(a),number(b)
    return a/b*scale if a is not None and b else None

def signed_bps(fill,ref,side):
    r=ratio(fill,ref)
    return (r-1)*10000*(1 if side=='BUY' else -1) if r is not None else None

def timestamp(x):
    n=number(x); return utc(n) if n is not None else None

def quote(b):
    # Retain only bounded scalar market evidence. Never serialize full book.
    keys=('stamp','receipt','sequence','bid','ask','mid','spread_bps','bid_depth','ask_depth','obi','outer_obi','micro_bps')
    out={k:b[k] for k in keys if k in b}
    if 'mid' not in out and 'bid' in out and 'ask' in out: out['mid']=(out['bid']+out['ask'])/2
    return out

def observation(s,b,now):
    if number(s.get('qty')) is None or float(s['qty'])<=0: return
    entry=ratio(s.get('buy_value'),s.get('qty')); mid=number(quote(b).get('mid'))
    if not entry or mid is None: return
    m=s.setdefault('marks',{'count':0,'first':now,'high':mid,'low':mid})
    m['count']+=1; m['last']=now; m['high']=max(m['high'],mid); m['low']=min(m['low'],mid)

def trade_row(s,ident):
    sig=s.get('signal',{}); q=s.get('entry_quote',{}); m=s.get('marks',{}); orders=s.get('orders',[])
    buys=[o for o in orders if o.get('side')=='BUY']; sells=[o for o in orders if o.get('side')=='SELL']; buy=buys[0] if buys else {}
    bv=number(s.get('buy_value')); bf=number(s.get('buy_fee')); sv=number(s.get('sold_value')); sf=number(s.get('sold_fee')); qty=number(s.get('qty')); sold=number(s.get('sold_qty'))
    valid=all(v is not None for v in (bv,bf,sv,sf,qty,sold)) and qty>0 and abs(qty-sold)<=1e-10*max(1,qty)
    ep=ratio(bv,qty); xp=ratio(sv,sold); gross=sv-bv if valid else None; fees=bf+sf if valid else None; net=gross-fees if valid else None
    opened=s.get('opened'); closed=s.get('closed'); observed=s.get('entry_fill_observed'); protected=s.get('protection_open_observed')
    hold=(closed-observed)/60 if number(closed) is not None and number(observed) is not None else None
    result={'history_id':ident,'trade_id':s.get('trade_id'),'product':s.get('product'),'status':'CLOSED' if valid else ('NO_FILL' if s.get('reason')=='NO_FILL' else 'UNRECONCILED'),'reason':s.get('reason'),'opened_utc':timestamp(opened),'closed_utc':timestamp(closed),'entry_fill_observed_utc':timestamp(observed),'entry_exchange_last_fill_time':buy.get('exchange_last_fill_time'),'last_exit_exchange_fill_time':next((o['exchange_last_fill_time'] for o in reversed(sells) if o.get('exchange_last_fill_time')),None),'holding_minutes_observed':hold,'budget_usd':s.get('budget'),'requested_qty':s.get('requested_qty'),'entry_qty':qty,'exit_qty':sold,'entry_vwap':ep,'exit_vwap':xp,'entry_notional':bv,'exit_notional':sv,'entry_fee':bf,'exit_fee':sf,'gross_pnl_usd':gross,'fees_usd':fees,'net_pnl_usd':net,'net_return_pct':ratio(net,bv+bf,100) if valid else None,'gross_return_pct':ratio(gross,bv,100) if valid else None,'fee_bps_turnover':ratio(fees,bv+sv,10000) if valid else None,'net_r_multiple':ratio(net,qty*(ep-number(s['stop']))) if valid and ep and number(s.get('stop')) is not None and ep>number(s['stop']) else None,'budget_used_pct':ratio(bv+bf,s.get('budget'),100) if valid else None,'entry_fill_pct':ratio(qty,s.get('requested_qty'),100),'entry_mid':q.get('mid'),'entry_bid':q.get('bid'),'entry_ask':q.get('ask'),'entry_spread_bps':q.get('spread_bps'),'entry_obi':q.get('obi'),'entry_outer_obi':q.get('outer_obi'),'entry_micro_bps':q.get('micro_bps'),'entry_bid_depth':q.get('bid_depth'),'entry_ask_depth':q.get('ask_depth'),'entry_slippage_mid_bps':signed_bps(ep,q.get('mid'),'BUY'),'entry_slippage_ask_bps':signed_bps(ep,q.get('ask'),'BUY'),'entry_limit':s.get('entry_limit'),'exit_decision_utc':timestamp(s.get('exit_decision_ts')),'exit_decision_mid':s.get('exit_decision_quote',{}).get('mid'),'exit_decision_bid':s.get('exit_decision_quote',{}).get('bid'),'exit_vwap_vs_decision_mid_bps':signed_bps(xp,s.get('exit_decision_quote',{}).get('mid'),'SELL') if all(o.get('role')=='SELL' for o in sells) else None,'preview_fee':s.get('preview_fee'),'entry_submit_to_ack_seconds':buy.get('ack_seconds'),'initial_stop':s.get('stop'),'target':sig.get('target'),'protection_open_observed_utc':timestamp(protected),'fill_to_protection_observed_seconds':protected-observed if number(protected) is not None and number(observed) is not None else None,'mark_samples':m.get('count',0),'sampled_high_mid':m.get('high'),'sampled_low_mid':m.get('low'),'sampled_mfe_pct':(m['high']/ep-1)*100 if ep and m.get('count') else None,'sampled_mae_pct':(m['low']/ep-1)*100 if ep and m.get('count') else None,'signal_bar_utc':timestamp(sig.get('bar_end')),'z':sig.get('z'),'residual':sig.get('residual'),'volume_ratio':sig.get('volume_ratio'),'quote_volume':sig.get('quote_volume'),'btc_move':sig.get('btc_move'),'beta_btc':sig.get('beta_btc'),'beta_eth':sig.get('beta_eth'),'signal_close':sig.get('close'),'order_count':len(orders),'order_ids':json.dumps([o.get('id') for o in orders]),'telemetry_version':s.get('telemetry_version','legacy')}
    return result

def order_row(o,s,ident):
    side=o.get('side'); ref=o.get('reference',{}); px=ratio(o.get('value'),o.get('qty')); role=o.get('role'); stop=o.get('stop_price'); qty=number(o.get('qty'))
    # A protective stop's placement quote is NOT an execution benchmark.
    bench=ref.get('mid') if role in ('BUY','SELL') else None
    return {'history_id':ident,'trade_id':s.get('trade_id'),'product':s.get('product'),'order_id':o.get('id'),'client_order_id':o.get('client_order_id'),'role':role,'side':side,'status':o.get('status'),'requested_qty':o.get('requested_qty'),'filled_qty':qty,'fill_pct':ratio(qty,o.get('requested_qty'),100),'filled_value':o.get('value'),'fee_usd':o.get('fee'),'vwap':px,'order_type':o.get('order_type'),'limit_price':o.get('limit_price'),'stop_price':stop,'intent_utc':timestamp(o.get('intent_created')),'ack_seconds':o.get('ack_seconds'),'terminal_observed_utc':timestamp(o.get('terminal_observed')),'exchange_created_time':o.get('exchange_created_time'),'exchange_last_fill_time':o.get('exchange_last_fill_time'),'number_of_fills':o.get('number_of_fills'),'reference_mid':bench,'reference_bid':ref.get('bid'),'reference_ask':ref.get('ask'),'reference_spread_bps':ref.get('spread_bps'),'slippage_mid_bps':signed_bps(px,bench,side),'slippage_touch_bps':signed_bps(px,ref.get('ask' if side=='BUY' else 'bid') if bench is not None else None,side),'stop_trigger_shortfall_bps':signed_bps(px,stop,'SELL') if role=='STOP' else None}

def write_rows(path,rows,header):
    import os,tempfile
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent); os.close(fd)
    try:
        with open(tmp,'w',newline='',encoding='utf-8') as f:
            w=csv.DictWriter(f,fieldnames=list(header)); w.writeheader(); w.writerows(rows)
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def export(db,folder):
    folder=Path(folder); folder.mkdir(exist_ok=True)
    # Single consistent snapshot; no exchange requests, no active-state writes.
    db.execute('BEGIN')
    try:
        hist=[(i,json.loads(raw)) for i,raw in db.execute('SELECT id,payload FROM history ORDER BY id')]
        row=db.execute('SELECT payload FROM active WHERE slot=1').fetchone(); active=json.loads(row[0]) if row else None
        latest=db.execute("SELECT ts,payload FROM events WHERE kind='universe' ORDER BY id DESC LIMIT 1").fetchone()
        counts=dict(db.execute('SELECT kind,COUNT(*) FROM events GROUP BY kind'))
        write_rows(folder/'live_execution_events.csv',({'event_id':i,'time_utc':utc(ts),'kind':k,'product':p,'payload_json':raw} for i,ts,k,p,raw in db.execute('SELECT id,ts,kind,product,payload FROM events ORDER BY id')),('event_id','time_utc','kind','product','payload_json'))
    finally: db.rollback()
    trades=[trade_row(s,i) for i,s in hist]
    orders=[order_row(o,s,i) for i,s in hist+([(None,active)] if active else []) for o in s.get('orders',[])]
    if active and active.get('intent'):
        it=active['intent']; body=it['body']; kind,details=next(iter(body['order_configuration'].items()))
        orders.append(order_row({'id':it.get('id'),'client_order_id':body.get('client_order_id'),'side':body['side'],'role':('BUY' if body['side']=='BUY' else 'STOP' if kind.startswith('stop_limit') else 'SELL'),'status':'PENDING_RECONCILIATION','requested_qty':details.get('base_size'),'order_type':kind,'limit_price':details.get('limit_price'),'stop_price':details.get('stop_price'),'reference':it.get('reference',{}),'intent_created':it.get('created'),'ack_seconds':it.get('ack_seconds'),'qty':it.get('last_observation',{}).get('filled_size'),'value':it.get('last_observation',{}).get('filled_value'),'fee':it.get('last_observation',{}).get('total_fees'),'exchange_created_time':it.get('last_observation',{}).get('created_time'),'exchange_last_fill_time':it.get('last_observation',{}).get('last_fill_time'),'number_of_fills':it.get('last_observation',{}).get('number_of_fills')},active,None))
    write_rows(folder/'live_trade_journal.csv',trades,trade_row({},None)); write_rows(folder/'live_execution_orders.csv',orders,order_row({}, {},None))
    universe=json.loads(latest[1]) if latest else {}
    write_rows(folder/'live_universe_latest.csv',({'refresh_utc':utc(latest[0]),**row} for row in universe.get('rows',[])),('refresh_utc','product','quote_volume_24h','reason'))
    closed=[t for t in trades if t['status']=='CLOSED']; nets=[t['net_pnl_usd'] for t in closed]; fees=sum(t['fees_usd'] for t in closed); gross=sum(t['gross_pnl_usd'] for t in closed); wins=[n for n in nets if n>0]; losses=[n for n in nets if n<0]
    total=0; peak=0; dd=0
    for n in nets: total+=n; peak=max(peak,total); dd=max(dd,peak-total)
    def avg(key,rows):
        v=[r[key] for r in rows if r.get(key) is not None]; return {'n':len(v),'mean':statistics.mean(v) if v else None}
    summary={'generated_utc':utc(time.time()),'closed_trades':len(closed),'no_fill_attempts':sum(t['status']=='NO_FILL' for t in trades),'unreconciled_history_rows':sum(t['status']=='UNRECONCILED' for t in trades),'active_state':active.get('phase') if active else None,'wins':len(wins),'losses':len(losses),'breakeven':len(nets)-len(wins)-len(losses),'win_rate':ratio(len(wins),len(nets)),'gross_pnl_usd':gross,'fees_usd':fees,'net_pnl_usd':sum(nets),'profit_factor':sum(wins)/-sum(losses) if losses else None,'mean_trade_net_usd':statistics.mean(nets) if nets else None,'closed_pnl_drawdown_usd':dd,'net_without_largest_winner_usd':sum(nets)-max(wins) if wins else sum(nets),'entry_slippage_mid_bps':avg('entry_slippage_mid_bps',closed),'entry_slippage_ask_bps':avg('entry_slippage_ask_bps',closed),'market_exit_slippage_mid_bps':avg('slippage_mid_bps',[o for o in orders if o['role']=='SELL' and o['status']!='PENDING_RECONCILIATION']),'stop_trigger_shortfall_bps':avg('stop_trigger_shortfall_bps',[o for o in orders if o['role']=='STOP' and o['status']!='PENDING_RECONCILIATION']),'protection_observed_seconds':avg('fill_to_protection_observed_seconds',closed),'sampled_mfe_pct':avg('sampled_mfe_pct',closed),'sampled_mae_pct':avg('sampled_mae_pct',closed),'note':'Order aggregates only. Missing legacy fields remain null; sampled marks are not full intratrade paths. P&L drawdown is in USD, not account equity.'}
    def groups(key):
        out={}
        for t in closed:
            k=str(t.get(key)); row=out.setdefault(k,{'trades':0,'wins':0,'net_usd':0.,'fees_usd':0.})
            row['trades']+=1; row['wins']+=t['net_pnl_usd']>0; row['net_usd']+=t['net_pnl_usd']; row['fees_usd']+=t['fees_usd']
        return out
    summary.update(event_counts=counts,by_product=groups('product'),by_exit_reason=groups('reason'),net_return_pct=avg('net_return_pct',closed),net_r_multiple=avg('net_r_multiple',closed),entry_fill_pct=avg('entry_fill_pct',trades),entry_ack_seconds=avg('entry_submit_to_ack_seconds',closed),mean_hold_minutes=avg('holding_minutes_observed',closed),latest_universe={k:v for k,v in universe.items() if k!='rows'})
    path=folder/'live_execution_summary.json'
    import os,tempfile
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=folder)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(summary,f,indent=2,allow_nan=False)
        os.replace(tmp,path)
    finally: Path(tmp).unlink(missing_ok=True)
    return summary
