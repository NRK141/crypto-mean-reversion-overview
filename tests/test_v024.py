import json, tempfile, time, unittest, sqlite3
from pathlib import Path
from unittest.mock import Mock, patch
import requests
from live_engine import API, Engine, Store, APIError
from live_universe import Universe, catalog, CatalogDuplicate
from shadow_research import initialize, connect, candidate, mark, states, cash, simulate_entry, forward_rows, export_shadow, VARIANTS, ShadowWorker
from test_v023 import prod
from test_live_engine import C, Fake, Public, isolate_runtime
from contextlib import closing

class CatalogRepair(unittest.TestCase):
    def test_stable_sort(self):
        a=Mock(); a.get.return_value={'products':[prod()]}; catalog(a)
        self.assertEqual(a.get.call_args.args[1]['products_sort_order'],'PRODUCTS_SORT_ORDER_LIST_TIME_DESCENDING')
    def test_duplicate_then_success(self):
        a=Mock(); j=Mock(); u=Universe()
        a.get.side_effect=[{'products':[prod()],'pagination':{'has_next':True}},{'products':[prod()]},{'products':[prod('NEW')]}]
        with patch('live_universe.time.sleep'): self.assertEqual(u.get(a,C,25,j,100),['NEW-USD'])
        self.assertEqual(a.get.call_count,3); self.assertFalse(u.cached)
        self.assertIn('page 2',j.log.call_args_list[0].args[2]['error'])
    def test_cache_expires_and_never_renews_on_failure(self):
        a=Mock(); j=Mock(); u=Universe(); a.get.return_value={'products':[prod()]}; u.get(a,C,25,j,100)
        a.get.side_effect=requests.ConnectionError('DNS'); self.assertEqual(u.get(a,C,25,j,2000),['SOL-USD']); self.assertTrue(u.cached); self.assertEqual(u.stamp,100)
        with self.assertRaises(requests.ConnectionError): u.get(a,C,25,j,3701)
        self.assertIsNone(u.members)
    def test_cache_rejects_budget_change(self):
        a=Mock(); u=Universe(); a.get.return_value={'products':[prod()]}; u.get(a,C,25,Mock(),100); a.get.side_effect=requests.Timeout()
        with self.assertRaises(requests.Timeout): u.get(a,C,24,Mock(),2000)
    def test_no_cache_auth_error(self):
        a=Mock(); u=Universe(); a.get.return_value={'products':[prod()]}; u.get(a,C,25,Mock(),100)
        r=Mock(status_code=403); r.json.return_value={}; a.get.side_effect=APIError('GET','/products',r)
        with self.assertRaises(APIError): u.get(a,C,25,Mock(),2000)
        self.assertIsNone(u.members)
    def test_cached_entry_requires_fresh_metadata(self):
        with tempfile.TemporaryDirectory() as root:
            j=Store(Path(root)/'live.sqlite','port'); a=Fake(); e=Engine(a,Public(),j,C); e.universe.cached=True
            try:
                with self.assertRaisesRegex(ValueError,'freshly verified'): e.prepare('SOL-USD',{'target':105,'bar_end':time.time()},Public().book('',C))
                self.assertEqual(a.calls,[]); self.assertIsNone(j.state())
            finally: j.db.close()
    def test_get_retry_and_post_no_retry(self):
        a=API.__new__(API); a.request=Mock(side_effect=[requests.Timeout(),{'ok':True}])
        with patch('live_engine.time.sleep'): self.assertEqual(a.get('/x'),{'ok':True})
        self.assertEqual(a.request.call_count,2); a.request.reset_mock(side_effect=True); a.request.side_effect=requests.Timeout()
        with self.assertRaises(requests.Timeout): a.post('/orders',{})
        self.assertEqual(a.request.call_count,1)
    def test_ssl_not_retried(self):
        a=API.__new__(API); a.request=Mock(side_effect=requests.exceptions.SSLError('bad certificate'))
        with self.assertRaises(requests.exceptions.SSLError): a.get('/x')
        self.assertEqual(a.request.call_count,1)

class Paper(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.root=Path(self.tmp.name); self.path=self.root/'shadow.sqlite'; initialize(self.path); self.db=connect(self.path); self.addCleanup(self.db.close)
        self.t=3005.; self.s={'bar_end':3000,'close':100,'target':105,'z':-3,'reasons':[]}
        self.books=[dict(stamp=3003+i,sequence=i,mid=100,bid=99.85,ask=100.15,spread_bps=30,bid_depth=0,ask_depth=0,obi=0,outer_obi=0,micro_bps=0,bids=[(99.85,2)],asks=[(100.15,2)]) for i in range(3)]
    def enter(self): candidate(self.db,'SOL-USD',self.s,self.books,['DEPTH','SPREAD'],C,25,self.t)
    def test_relaxed_enters_strict_does_not(self):
        self.enter(); a=states(self.db); self.assertEqual(set(a),{'RELAXED_BOOK','EXECUTABLE_ONLY'}); self.assertTrue(all(0<x['debit']<=25 for x in a.values())); self.assertEqual(self.db.execute('SELECT COUNT(*) FROM paper_decisions').fetchone()[0],3)
    def test_no_double_entry_or_duplicate_event(self):
        self.enter(); self.enter(); self.assertEqual(self.db.execute('SELECT COUNT(*) FROM paper_decisions').fetchone()[0],3); self.assertEqual(len(states(self.db)),2)
        candidate(self.db,'XRP-USD',{**self.s,'bar_end':3300},[dict(b,stamp=3305) for b in self.books],['DEPTH'],C,25,3305)
        self.assertEqual(len(states(self.db)),2)
    def test_thin_displayed_depth_blocks_even_broad(self):
        books=[dict(b,asks=[(100.15,.001)]) for b in self.books]; state,reasons=simulate_entry('EXECUTABLE_ONLY',self.s,books,[],C,25,self.t)
        self.assertIsNone(state); self.assertIn('EXECUTABLE_DEPTH',reasons)
    def test_stale_reject(self):
        state,reasons=simulate_entry('EXECUTABLE_ONLY',self.s,self.books,[],C,25,self.t+20); self.assertIsNone(state); self.assertIn('STALE',reasons)
    def test_cost_hurdle(self):
        state,reasons=simulate_entry('EXECUTABLE_ONLY',{**self.s,'target':101},self.books,[],C,25,self.t); self.assertIsNone(state); self.assertIn('COST_HURDLE',reasons)
    def test_exit_actual_depth_and_fees(self):
        self.enter(); s=states(self.db)['RELAXED_BOOK']; b=dict(self.books[-1],stamp=3010,bid=105,bids=[(105,2)])
        mark(self.db,'RELAXED_BOOK',s,b,3010,C); row=json.loads(self.db.execute('SELECT payload FROM paper_closed').fetchone()[0]); self.assertEqual(row['reason'],'TARGET'); self.assertAlmostEqual(row['net_usd'],row['exit_value']-row['exit_fee']-row['debit']); self.assertAlmostEqual(cash(self.db,'RELAXED_BOOK'),25+row['net_usd']); self.assertNotIn('RELAXED_BOOK',states(self.db))
    def test_stop_latches_on_insufficient_depth(self):
        self.enter(); s=states(self.db)['RELAXED_BOOK']; mark(self.db,'RELAXED_BOOK',s,dict(self.books[-1],stamp=3010,bid=90,bids=[(90,.0001)]),3010,C); s=states(self.db)['RELAXED_BOOK']; self.assertEqual(s['exit_requested'],'STOP')
        mark(self.db,'RELAXED_BOOK',s,dict(self.books[-1],stamp=3020,bid=100,bids=[(100,2)]),3020,C); self.assertEqual(json.loads(self.db.execute('SELECT payload FROM paper_closed').fetchone()[0])['reason'],'STOP')
    def test_restart_persists_and_gap(self):
        self.enter()
        with closing(connect(self.path)) as d:
            s=states(d)['RELAXED_BOOK']; mark(d,'RELAXED_BOOK',s,dict(self.books[-1],stamp=3100),3100,C); self.assertEqual(states(d)['RELAXED_BOOK']['max_gap_seconds'],95.)
    def test_forward_export_no_lookahead_or_missing_fill(self):
        live=Store(self.root/'live.sqlite','port'); self.addCleanup(live.db.close)
        live.log('signal','SOL-USD',self.s); live.log('scan_complete','',{'bar_end':3000}); live.log('reject','SOL-USD',{'reasons':['DEPTH']}); live.log('signal','SOL-USD',{**self.s,'bar_end':3300,'close':102,'reasons':['Z']}); live.log('scan_complete','',{'bar_end':3300}); live.log('signal','SOL-USD',{**self.s,'bar_end':3900,'close':105,'reasons':['Z']})
        r=forward_rows(live.db)[0]; self.assertAlmostEqual(r['return_5m_pct'],2); self.assertIsNone(r['return_15m_pct']); self.assertEqual(r['strict_rejection'],['DEPTH'])
        self.enter(); out=export_shadow(self.root,live.db); self.assertEqual(out['variants']['RELAXED_BOOK']['active'],'SOL-USD'); self.assertEqual(out['forward_horizons']['5']['n'],1); self.assertTrue((self.root/'shadow_trades.csv').exists())
    def test_paper_no_order_api_import(self):
        import shadow_research
        self.assertNotIn('live_engine',shadow_research.__dict__); self.assertNotIn('API',shadow_research.__dict__)

class Integration(unittest.TestCase):
    def test_cached_expired_before_submit(self):
        with tempfile.TemporaryDirectory() as root:
            j=Store(Path(root)/'live.sqlite','port'); a=Fake(); a.product=lambda p:{**prod(),**{'base_increment':'.0001','price_increment':'.01'}}; e=Engine(a,Public(),j,C); e.universe.cached=True; e.universe.stamp=time.time()-3601
            try:
                with self.assertRaisesRegex(ValueError,'cache expired'): e.prepare('SOL-USD',{'target':105,'bar_end':time.time()},Public().book('',C))
                self.assertEqual(a.calls,[])
            finally: j.db.close()
    def test_rejected_candidate_offered_without_live_submit(self):
        j=Mock(); j.state.return_value=None; j.cooldown.return_value=False; a=Fake(); pub=Mock(); pub.book.return_value={'stamp':3005}; e=Engine(a,pub,j,C); e.universe.get=Mock(return_value=['SOL-USD']); e.shadow=Mock(); e.prepare=Mock()
        with patch('live_engine.signal',return_value={'reasons':[],'z':-3}),patch('live_engine.confirm',return_value=['DEPTH']),patch('live_engine.time.time',return_value=3005),patch('live_engine.time.sleep'): e.scan(3000)
        e.shadow.offer.assert_called_once(); e.prepare.assert_not_called(); self.assertEqual(a.calls,[])
