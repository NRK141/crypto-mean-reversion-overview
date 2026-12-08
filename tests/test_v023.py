import csv, json, tempfile, time, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from live_engine import Store, Engine
from live_universe import catalog, select, Universe
from live_journal import export, trade_row, order_row
from test_live_engine import Fake, Public, C, isolate_runtime

def prod(base='SOL',vol=900000,**kw):
    row=dict(product_id=base+'-USD',base_currency_id=base,quote_currency_id='USD',product_type='SPOT',status='online',is_disabled=False,trading_disabled=False,cancel_only=False,limit_only=False,post_only=False,auction_mode=False,view_only=False,approximate_quote_24h_volume=str(vol),quote_min_size='1',base_min_size='.01',price='10'); row.update(kw); return row

class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        isolate_runtime(self, self.tmp.name)
    def test_offset_full_page(self):
        api=Mock(); api.get.side_effect=[{'products':[prod('P'+str(i)) for i in range(250)]},{'products':[prod('END')]}]
        rows,mode,pages=catalog(api); self.assertEqual((len(rows),mode,pages),(251,'offset',2)); self.assertEqual(api.get.call_args_list[1].args[1]['offset'],250)
    def test_offset_metadata(self):
        api=Mock(); api.get.side_effect=[{'products':[prod('A')],'pagination':{'has_next':True}},{'products':[prod('B')],'pagination':{'has_next':False}}]
        self.assertEqual(len(catalog(api)[0]),2); self.assertEqual(api.get.call_args_list[1].args[1]['offset'],1)
    def test_duplicate_aborts(self):
        api=Mock(); api.get.return_value={'products':[prod()],'pagination':{'has_next':True}}
        with self.assertRaisesRegex(RuntimeError,'Duplicate'): catalog(api)
    def test_incomplete_empty_page(self):
        api=Mock(); api.get.return_value={'products':[],'pagination':{'has_next':True}}
        with self.assertRaises(RuntimeError): catalog(api)
    def test_eligible_cap_and_filters(self):
        rows=[prod('AAA',600000),prod('BBB',900000),prod('CCC',800000),prod('USDC'),prod('BTC'),prod('OLD',100),prod('OFF',status='offline'),prod('LIM',limit_only=True),prod('EXP',quote_min_size='26'),prod('BAD',product_type='FUTURE'),prod('FAKE',quote_currency_id='USDC'),prod('MISSING',approximate_quote_24h_volume='bad')]
        members,audit=select(rows,C,25,2); self.assertEqual(members,['BBB-USD','CCC-USD']); self.assertEqual(audit['eligible_before_cap'],3); self.assertEqual(len(audit['rows']),len(rows)); self.assertEqual(sum(audit['rejections'].values()),9)
    def test_refresh_failure_no_fallback(self):
        api=Mock(); j=Mock(); u=Universe(); api.get.return_value={'products':[prod()]}; self.assertEqual(u.get(api,C,25,j,100),['SOL-USD']); api.get.side_effect=RuntimeError('network'); self.assertEqual(u.get(api,C,25,j,200),['SOL-USD']);
        with self.assertRaises(RuntimeError): u.get(api,C,25,j,2000)
        self.assertIsNone(u.members)
        with self.assertRaises(RuntimeError): u.get(api,C,25,j,2001)
    def test_budget_change_refresh(self):
        api=Mock(); j=Mock(); u=Universe(); api.get.return_value={'products':[prod('X',quote_min_size='10')]}; self.assertEqual(u.get(api,C,25,j,100),['X-USD']); self.assertEqual(u.get(api,C,5,j,101),[]); self.assertEqual(api.get.call_count,2)
    def test_bad_config(self):
        with self.assertRaises(ValueError): Universe().get(Mock(),{**C,'live_universe_cap':1000},25,Mock(),100)
    def test_signal_scan_never_uses_fixed_list(self):
        j=Mock(); a=Fake(); pub=Mock(); e=Engine(a,pub,j,C); j.state.return_value=None; e.universe.get=Mock(return_value=['NEW-USD']); j.cooldown.return_value=False
        with patch('live_engine.signal',return_value={'reasons':['Z'],'z':0}), patch('live_engine.time.time',return_value=3005): e.scan()
        self.assertEqual([x.args[0] for x in pub.candles.call_args_list],['BTC-USD','ETH-USD','NEW-USD'])

    def test_scan_coverage_blocks_entry(self):
        j=Mock(); a=Fake(); pub=Mock(); e=Engine(a,pub,j,C); j.state.return_value=None; j.cooldown.return_value=False; e.universe.get=Mock(return_value=['A-USD','B-USD']); pub.candles.side_effect=[1,2,3,RuntimeError('missing candles')]; e.prepare=Mock()
        with patch('live_engine.signal',return_value={'reasons':[],'z':-3}), patch('live_engine.time.time',return_value=3005): e.scan(3000)
        e.prepare.assert_not_called(); self.assertTrue(any(call.args[0]=='scan_abort' for call in j.log.call_args_list))
    def test_stale_scan_blocks_entry(self):
        j=Mock(); a=Fake(); pub=Mock(); e=Engine(a,pub,j,C); j.state.return_value=None; e.universe.get=Mock(return_value=['A-USD']); e.prepare=Mock()
        with patch('live_engine.time.time',return_value=3200): e.scan(3000)
        e.prepare.assert_not_called(); self.assertTrue(any(call.args[0]=='scan_abort' for call in j.log.call_args_list))

class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); self.data=isolate_runtime(self, self.root); self.j=Store(self.root/'live.sqlite','port'); self.a=Fake(); self.p=Public(); self.e=Engine(self.a,self.p,self.j,C)
    def tearDown(self): self.j.db.close(); self.tmp.cleanup()
    def enter(self): self.e.prepare('SOL-USD',{'target':105,'bar_end':time.time(),'z':-3},self.p.book('',C))
    def fill(self):
        from live_engine import D
        self.a.fill('1','.24','100','.216'); self.a.balance={'USD':(D('25'),D(0)),'SOL':(D('.24'),D(0))}; self.e.cycle()
    def test_empty_export(self):
        s=export(self.j.db,self.root); self.assertEqual(s['closed_trades'],0); self.assertIsNone(s['win_rate']); self.assertTrue((self.root/'live_trade_journal.csv').exists())
    def test_pending_export(self):
        self.enter(); s=export(self.j.db,self.root); self.assertEqual(s['active_state'],'BUY'); self.assertEqual(s['closed_trades'],0)
        with (self.root/'live_execution_orders.csv').open() as f: rows=list(csv.DictReader(f))
        self.assertEqual(rows[0]['status'],'PENDING_RECONCILIATION'); self.assertTrue(rows[0]['client_order_id'])
    def test_closed_trade_and_stop_reference(self):
        from live_engine import D
        self.enter(); self.fill(); self.e.cycle(); self.a.fill('2','.24','96','.20736'); self.a.balance={'USD':(D('49'),D(0)),'SOL':(D(0),D(0))}; self.e.cycle(); self.e.cycle()
        s=export(self.j.db,self.root); self.assertEqual(s['closed_trades'],1); self.assertAlmostEqual(s['net_pnl_usd'],-1.38336); self.assertEqual(s['entry_slippage_mid_bps']['n'],1); self.assertEqual(s['stop_trigger_shortfall_bps']['n'],1)
        with (self.root/'live_execution_orders.csv').open() as f: rows=list(csv.DictReader(f))
        self.assertEqual(rows[1]['role'],'STOP'); self.assertEqual(rows[1]['slippage_mid_bps'],''); self.assertTrue(rows[1]['stop_trigger_shortfall_bps']); self.assertEqual(s['sampled_mfe_pct']['n'],1)
    def test_legacy_no_invented_reference(self):
        self.j.start({'product':'SOL-USD'}); self.j.finish({'product':'SOL-USD','qty':'1','sold_qty':'1','buy_value':'10','buy_fee':'.1','sold_value':'12','sold_fee':'.12','net':'1.78'},'TARGET'); s=export(self.j.db,self.root); self.assertAlmostEqual(s['net_pnl_usd'],1.78); self.assertEqual(s['entry_slippage_mid_bps']['n'],0); self.assertEqual(s['sampled_mae_pct']['n'],0)
    def test_no_fill_not_trade(self):
        self.enter(); self.a.cancel('1'); self.e.cycle(); s=export(self.j.db,self.root); self.assertEqual(s['no_fill_attempts'],1); self.assertEqual(s['closed_trades'],0)
    def test_restart_telemetry(self):
        self.enter(); tid=self.j.state()['trade_id']; self.j.db.close(); self.j=Store(self.root/'live.sqlite','port'); self.e.j=self.j; self.fill(); self.assertEqual(self.j.state()['trade_id'],tid); self.assertTrue(self.j.state()['orders'][0]['reference']['mid'])
    def test_universe_audit_export(self):
        self.j.log('universe','',{'rows':[{'product':'SOL-USD','quote_volume_24h':123,'reason':'SELECTED'}],'members':['SOL-USD']}); s=export(self.j.db,self.root); self.assertEqual(s['latest_universe']['members'],['SOL-USD']); self.assertIn('SOL-USD',(self.root/'live_universe_latest.csv').read_text())

class InstallerTests(unittest.TestCase):
    def test_s4u_no_password_prompt(self):
        text=(Path(__file__).resolve().parents[1]/'scripts'/'mean_reversion_task.ps1').read_text(); self.assertIn('-LogonType S4U -RunLevel Limited',text); self.assertNotIn('Get-Credential',text); self.assertNotIn('-Password ',text); self.assertIn('$definition.Settings.Enabled = $false',text); self.assertIn("$Mode -ne 'status'",text)
