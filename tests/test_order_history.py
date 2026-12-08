import unittest
from unittest.mock import Mock
from live_engine import API, APIError

def row(i,status='OPEN',product='SOL-USD',portfolio='port'):
    return dict(order_id=i,status=status,product_id=product,retail_portfolio_id=portfolio)
def page(rows=(),cursor=None):
    return {'orders':list(rows),'has_next':cursor is not None,'cursor':cursor or ''}
def error(status):
    r=Mock(status_code=status); r.json.return_value={'message':'invalid query'}; return APIError('GET','/orders',r)
class History(unittest.TestCase):
    def setUp(self):
        self.a=API.__new__(API); self.a.portfolio='port'; self.a.get=Mock()
    def test_all_pages_and_unknown_active(self):
        self.a.get.side_effect=[page([row('1','FILLED'),row('2','OPEN')],'next'),page([row('3','UNKNOWN_ORDER_STATUS'),row('4','CANCEL_QUEUED')])]
        self.assertEqual([r['order_id'] for r in self.a.orders(active=True)],['2','3','4'])
        self.assertEqual(self.a.get.call_args_list[0].args[1],{'limit':100})
        self.assertEqual(self.a.get.call_args_list[1].args[1],{'limit':100,'cursor':'next'})
    def test_product_filter_local(self):
        self.a.get.return_value=page([row('1','FILLED'),row('2',product='BTC-USD')]); self.assertEqual(len(self.a.orders(product='SOL-USD')),1)
    def test_400_retry(self):
        self.a.get.side_effect=[error(400),error(400),page()]; self.assertEqual(self.a.orders(True),[])
        self.assertEqual([c.args[1] for c in self.a.get.call_args_list],[{'limit':100},{'limit':50},{}])
    def test_400_fail_closed(self):
        self.a.get.side_effect=error(400)
        with self.assertRaises(APIError): self.a.orders(True)
        self.assertEqual(self.a.get.call_count,3)
    def test_401_no_retry(self):
        self.a.get.side_effect=error(401)
        with self.assertRaises(APIError): self.a.orders(True)
        self.assertEqual(self.a.get.call_count,1)
    def test_second_page_failure(self):
        self.a.get.side_effect=[page([], 'next'),error(400)]
        with self.assertRaises(APIError): self.a.orders(True)
    def test_cursor_cycle(self):
        self.a.get.return_value=page([], 'loop')
        with self.assertRaisesRegex(RuntimeError,'pagination incomplete'): self.a.orders(True)
    def test_portfolio_mismatch(self):
        self.a.get.return_value=page([row('1','FILLED',portfolio='other')])
        with self.assertRaisesRegex(RuntimeError,'portfolio mismatch'): self.a.orders(True)
    def test_proof_required(self):
        self.a.get.return_value={**page(),'proof_token_required':True}
        with self.assertRaisesRegex(RuntimeError,'additional authentication'): self.a.orders(True)
    def test_malformed(self):
        self.a.get.return_value={'orders':[]}
        with self.assertRaisesRegex(RuntimeError,'Malformed'): self.a.orders(True)
    def test_diagnostic_sanitized(self):
        r=Mock(status_code=400); r.json.return_value={'message':'bad query Bearer abc.def.xyz','code':3,'secret':'do-not-log'}
        msg=str(APIError('GET','/orders',r)); self.assertIn('bad query',msg); self.assertNotIn('abc.def.xyz',msg); self.assertNotIn('do-not-log',msg)
    def test_order_portfolio(self):
        self.a.get.return_value={'order':row('1',portfolio='other')}
        with self.assertRaisesRegex(RuntimeError,'portfolio mismatch'): self.a.order('1')
