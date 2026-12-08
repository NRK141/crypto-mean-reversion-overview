import copy, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from live_engine import *
from mean_reversion import load_config
C=load_config(ROOT/'config.json')
class Fake:
    def __init__(self): self.rows={}; self.balance={'USD':(D('50'),D(0))}; self.calls=[]; self.lost=False
    def orders(self,active=False,product=None): return [o for o in self.rows.values() if (not active or o['status'] in ACTIVE) and (not product or o['product_id']==product)]
    def accounts(self): return self.balance
    def product(self,p): return {'base_increment':'.0001','price_increment':'.01','base_min_size':'.001','quote_min_size':'1'}
    def fee(self): return D('.009')
    def preview(self,b): return {'errs':[],'commission_total':'.22','order_total':'24.95','preview_id':'preview'}
    def submit(self,b):
        self.calls.append(copy.deepcopy(b)); oid=str(len(self.calls)); self.rows[oid]={'order_id':oid,'product_id':b['product_id'],'client_order_id':b['client_order_id'],'side':b['side'],'status':'OPEN','filled_size':'0','filled_value':'0','total_fees':'0','average_filled_price':'0'}
        if self.lost: self.lost=False; raise RuntimeError('lost acknowledgement')
        return {'success':True,'success_response':{'order_id':oid}}
    def order(self,oid): return self.rows[oid]
    def cancel(self,oid): self.rows[oid]['status']='CANCELLED'
    def fill(self,oid,qty,price,fee,status='FILLED'):
        self.rows[oid].update(status=status,filled_size=str(qty),filled_value=str(D(qty)*D(price)),total_fees=str(fee),average_filled_price=str(price))
class Public:
    bid=100
    def book(self,p,c): return {'stamp':time.time(),'bid':self.bid,'ask':100.01,'spread_bps':2,'asks':[(100.01,50)]}
def isolate_runtime(test, root):
    """Keep simulated orders and control flags away from the real installation."""
    data = Path(root) / 'data'
    data.mkdir(exist_ok=True)
    patcher = patch('live_engine.ROOT', Path(root))
    patcher.start()
    test.addCleanup(patcher.stop)
    return data

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.data=isolate_runtime(self, self.tmp.name); self.path=Path(self.tmp.name)/'live.sqlite'; self.j=Store(self.path,'port'); self.a=Fake(); self.pub=Public(); self.e=Engine(self.a,self.pub,self.j,C)
    def tearDown(self): self.j.db.close(); self.tmp.cleanup()
    def entry(self): self.e.prepare('SOL-USD',{'target':105,'bar_end':time.time()},self.pub.book('',C))
    def buy_fill(self):
        self.a.fill('1','.24','100','.216'); self.a.balance={'USD':(D('25.784'),D(0)),'SOL':(D('.24'),D(0))}; self.e.cycle()
    def test_budget(self):
        for cash in ['0','7.50','18.75','25','100']:
            b,q=entry_size(cash,D('100'),D('.0001'),D('.009')); self.assertEqual(b,min(D(cash),D(25))); self.assertLessEqual(q*100*D('1.010'),b)
    def test_entry_and_one_slot(self):
        self.entry(); self.assertEqual(self.j.state()['budget'],'25'); self.assertEqual(len(self.a.calls),1)
        with self.assertRaises(RuntimeError): self.entry()
        with self.assertRaises(sqlite3.IntegrityError): self.j.start({'product':'other'})
    def test_balance_below_cap(self):
        self.a.balance={'USD':(D('18.75'),D(0))}; self.a.preview=lambda b:{'errs':[],'commission_total':'.16','order_total':'18.70','preview_id':'p'}; self.entry(); self.assertEqual(self.j.state()['budget'],'18.75')
    def test_unknown_ack_restart(self):
        self.a.lost=True
        with self.assertRaises(RuntimeError): self.entry()
        self.j.db.close(); self.j=Store(self.path,'port'); self.e.j=self.j
        self.assertIsNone(self.j.state()['intent']['id']); self.e.cycle(); self.assertEqual(self.j.state()['intent']['id'],'1'); self.assertEqual(len(self.a.calls),1)
    def test_unknown_no_match(self):
        self.a.lost=True
        with self.assertRaises(RuntimeError): self.entry()
        self.a.rows.clear()
        with self.assertRaises(RuntimeError): self.e.cycle()
        self.assertEqual(len(self.a.calls),1); self.assertIsNotNone(self.j.state())
    def test_stop_then_close(self):
        self.entry(); self.buy_fill(); self.assertEqual(self.j.state()['phase'],'STOP'); self.assertEqual(self.a.calls[1]['order_configuration']['stop_limit_stop_limit_gtc']['stop_price'],'96.50')
        self.a.fill('2','.24','96','.20736'); self.a.balance={'USD':(D('49'),D(0)),'SOL':(D(0),D(0))}; self.e.cycle(); self.e.cycle(); self.assertIsNone(self.j.state()); self.assertEqual(self.j.db.execute('select count(*) from history').fetchone()[0],1)
    def test_delayed_settlement(self):
        self.entry(); self.a.fill('1','.24','100','.216'); self.a.balance={'SOL':(D(0),D('.24'))}
        with self.assertRaises(RuntimeError): self.e.cycle()
        self.assertEqual(self.j.state()['phase'],'PROTECT'); self.assertEqual(len(self.a.calls),1)
        self.a.balance={'SOL':(D('.24'),D(0))}; self.e.cycle(); self.assertEqual(len(self.a.calls),2)
    def test_cancel_race(self):
        self.entry(); self.buy_fill(); self.pub.bid=106; self.e.cycle(); self.assertEqual(self.j.state()['phase'],'CANCEL')
        self.a.fill('2','.24','105','.2268'); self.a.balance={'USD':(D('50'),D(0)),'SOL':(D(0),D(0))}; self.e.cycle(); self.e.cycle(); self.assertEqual(len(self.a.calls),2); self.assertIsNone(self.j.state())
    def test_partial_stop_then_sell_remainder(self):
        self.entry(); self.buy_fill(); self.pub.bid=106; self.e.cycle(); self.a.fill('2','.1','105','.09','CANCELLED'); self.a.balance={'SOL':(D('.14'),D(0))}; self.e.cycle(); self.e.cycle(); self.assertEqual(self.a.calls[-1]['order_configuration']['market_market_ioc']['base_size'],'0.14')
    def test_nonflat(self):
        self.a.balance['SOL']=(D('.01'),D(0)); self.assertRaises(RuntimeError,self.entry)
    def test_preview_cap(self):
        self.a.preview=lambda b:{'errs':[],'commission_total':'1','order_total':'26','preview_id':'p'}; self.assertRaises(ValueError,self.entry); self.assertFalse(self.a.calls)
    def test_stale(self):
        b=self.pub.book('',C); b['stamp']-=100
        self.assertRaises(ValueError,self.e.prepare,'SOL-USD',{'target':105,'bar_end':time.time()},b); self.assertFalse(self.a.calls)
    def test_stop_request_blocks_late_entry(self):
        (self.data/'stop_live_requested.flag').touch()
        self.entry()
        self.assertIsNone(self.j.state()); self.assertFalse(self.a.calls)
    def test_halt_flag_blocks_late_entry(self):
        (self.data/'halt_live_entries.flag').touch()
        self.entry()
        self.assertIsNone(self.j.state()); self.assertFalse(self.a.calls)
    def test_both_flags_block_and_are_preserved(self):
        flags=[self.data/name for name in ('stop_live_requested.flag','halt_live_entries.flag')]
        for f in flags: f.touch()
        self.entry()
        self.assertIsNone(self.j.state()); self.assertFalse(self.a.calls)
        self.assertTrue(all(f.exists() for f in flags))
    def test_portfolio_binding(self):
        with self.assertRaises(RuntimeError): Store(self.path,'other')
    def test_failed_store_init_closes_connection(self):
        # Keep a strong reference to the failed constructor's connection so
        # the assertion does not depend on garbage collection or OS unlink rules.
        conn=sqlite3.connect(self.path)
        with patch('live_engine.sqlite3.connect',return_value=conn):
            with self.assertRaisesRegex(RuntimeError,'Database bound to different portfolio'):
                Store(self.path,'other')
        with self.assertRaisesRegex(sqlite3.ProgrammingError,'closed database'):
            conn.execute('SELECT 1')
        self.assertEqual(self.j.db.execute("SELECT v FROM settings WHERE k='portfolio'").fetchone()[0],'port')
if __name__=='__main__': unittest.main()
