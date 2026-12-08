"""Validated live catalog with bounded retries and age-limited last-good membership."""
import math, time, logging
import requests

class CatalogDuplicate(RuntimeError): pass

def transient(ex):
    return isinstance(ex, CatalogDuplicate) or (isinstance(ex,(requests.ConnectionError,requests.Timeout)) and not isinstance(ex,requests.exceptions.SSLError)) or getattr(ex,"status",None) in (429,500,502,503,504)
from collections import Counter

# Explicit, conservative exclusions, not a universal stablecoin classification.
EXCLUDED=set('BTC ETH USD USDC USDT DAI USDS USDP TUSD PYUSD GUSD BUSD FDUSD USDE USD1 USDG RLUSD EURC EURT EUR GBP CAD AUD SGD XAUT PAXG WBTC CBBTC CBETH WETH STETH WSTETH RETH'.split())
FLAGS=('is_disabled','trading_disabled','cancel_only','limit_only','post_only','auction_mode','view_only')

def catalog(api):
    seen={}; offset=0; limit=250; mode=None
    for page in range(40):
        params={'limit':limit,'product_type':'SPOT','get_tradability_status':'true','get_all_products':'false','products_sort_order':'PRODUCTS_SORT_ORDER_LIST_TIME_DESCENDING'}
        params['offset']=offset
        result=api.get('/products',params); rows=result.get('products')
        if not isinstance(rows,list) or len(rows)>limit: raise RuntimeError('Invalid catalog page')
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get('product_id'),str) or not row['product_id']: raise RuntimeError('Invalid catalog identity')
            if row['product_id'] in seen: raise CatalogDuplicate(f'Duplicate catalog product {row["product_id"]} at page {page+1} offset {offset}; pagination unreliable')
            seen[row['product_id']]=row
        pagination=result.get('pagination')
        if pagination is not None and not isinstance(pagination,dict): raise RuntimeError('Malformed catalog pagination')
        # List-time sort avoids changing volume ranks between pages. Probe a full page
        # even if metadata is absent; explicit has_next is authoritative otherwise.
        mode='offset'
        more=pagination.get('has_next') if pagination else None
        if more is not None and type(more) is not bool: raise RuntimeError('Malformed catalog pagination flag')
        if more is False or (more is None and len(rows)<limit): break
        if not rows: raise RuntimeError('Catalog pagination incomplete')
        offset+=len(rows)
    else: raise RuntimeError('Catalog page limit reached')
    if not seen: raise RuntimeError('Empty product catalog')
    return list(seen.values()),mode,page+1

def select(rows,c,budget,cap=60):
    reasons=Counter(); eligible=[]; audit=[]
    for r in rows:
        p=r['product_id']; base=r.get('base_currency_id'); why=None; vol=None
        if r.get('product_type')!='SPOT' or r.get('quote_currency_id')!='USD' or not isinstance(base,str) or p!=base+'-USD' or not base.isalnum(): why='NON_USD_SPOT'
        elif base in EXCLUDED or p in c['factors']: why='EXCLUDED_BASE'
        elif any(r.get(k) is not False for k in FLAGS if k!='view_only') or r.get('view_only') is True or str(r.get('status','')).lower()!='online': why='RESTRICTED_OR_UNKNOWN'
        else:
            try:
                vol=float(r['approximate_quote_24h_volume']) if r.get('approximate_quote_24h_volume') not in (None,'') else float(r['volume_24h'])*float(r['price']); minimum=float(r['quote_min_size']); base_min=float(r['base_min_size']); price=float(r['price'])
                if not all(math.isfinite(v) and v>=0 for v in (vol,minimum,base_min,price)) or price<=0: raise ValueError()
                if vol<c['min_quote_volume_24h']: why='CATALOG_VOLUME'
                elif max(minimum,base_min*price)>budget: why='MIN_ORDER_BUDGET'
            except (KeyError,ValueError,TypeError,OverflowError): why='MISSING_METADATA'
        if why: reasons[why]+=1
        else: eligible.append((p,vol))
        audit.append({'product':p,'quote_volume_24h':vol if vol is None or math.isfinite(vol) else None,'reason':why})
    eligible.sort(key=lambda x:(-x[1],x[0])); members=[p for p,v in eligible[:cap]]; chosen=set(members)
    for row in audit:
        if row['reason'] is None: row['reason']='SELECTED' if row['product'] in chosen else 'CAP'
    return members,{'catalog_count':len(rows),'eligible_before_cap':len(eligible),'cap':cap,'members':members,'rejections':dict(reasons),'rows':audit}

class Universe:
    def __init__(self): self.members=None; self.stamp=0; self.budget=None; self.key=None; self.cached=False
    def get(self,api,c,budget,j,now=None):
        clock=time.time if now is None else lambda:now
        start=clock(); cap=c.get('live_universe_cap',60); interval=c.get('live_universe_refresh_seconds',1800)
        ttl=c.get('live_universe_cache_max_seconds',3600)
        if type(cap) is not int or not 1<=cap<=100 or type(interval) is not int or not 300<=interval<=3600 or type(ttl) is not int or not interval<=ttl<=7200: raise ValueError('Invalid live universe cap/refresh/cache interval')
        key=(cap,interval,ttl,c['min_quote_volume_24h'],tuple(c['factors']))
        valid=self.members is not None and budget==self.budget and key==self.key and 0<=start-self.stamp<=ttl
        self.cached=False
        if valid and start-self.stamp<interval: return self.members
        for attempt in range(2):
            try:
                rows,mode,pages=catalog(api); members,audit=select(rows,c,budget,cap)
                break
            except Exception as ex:
                j.log('universe_refresh_error','',{'attempt':attempt+1,'error':str(ex)[:240]})
                if not transient(ex): self.members=None; raise
                if attempt==0 and isinstance(ex,CatalogDuplicate): time.sleep(.35); continue
                if valid and 0<=clock()-self.stamp<=ttl:
                    self.cached=True
                    j.log('universe_cache','',{'age_seconds':clock()-self.stamp,'members':self.members,'budget':budget,'error':str(ex)[:240]})
                    logging.getLogger('live').warning('LIVE UNIVERSE CACHE age=%.1fs members=%d',clock()-self.stamp,len(self.members))
                    return self.members
                self.members=None; raise
        j.log('universe','',{**audit,'pagination':mode,'pages':pages,'budget':budget,'refresh_ts':start})
        logging.getLogger('live').info('LIVE UNIVERSE catalog=%d pages=%d eligible=%d selected=%d cap=%d',len(rows),pages,audit['eligible_before_cap'],len(members),cap)
        self.members=members; self.stamp=start; self.budget=budget; self.key=key
        return members
