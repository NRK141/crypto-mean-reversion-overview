import json
import tempfile
import time
import unittest
from pathlib import Path
import numpy as np
from mean_reversion import *

C=load_config(ROOT/'config.json')

def raw_book(now, seq=1):
    return {'time':utc(now),'sequence':seq,'bids':[['99.99','30',1],['99.90','30',1],['99.60','30',1]],'asks':[['100.01','15',1],['100.10','15',1],['100.40','15',1]]}

class Tests(unittest.TestCase):
    def test_closed_bars(self):
        raw=[[0,1,2,1,2,10],[300,2,3,2,3,10],[600,3,4,3,4,10]]
        self.assertEqual(parse_candles(raw,0,600,300).shape,(2,5))
        with self.assertRaises(ValueError): parse_candles(raw[:1],0,600,300)
    def test_signal(self):
        rng=np.random.default_rng(42); n=288
        btc=rng.normal(0,.002,n-1); eth=rng.normal(0,.003,n-1); e=rng.normal(0,.001,n-1); e[-6:]-=.008
        def candles(r):
            p=100*np.exp(np.r_[0,np.cumsum(r)]); a=np.column_stack([p,p,p,p,np.full(n,100.)]); return a
        a=candles(.8*btc+.3*eth+e); a[-6:,4]*=4
        s=signal(a,candles(btc),candles(eth),C)
        self.assertLess(s['z'],-2); self.assertGreater(s['volume_ratio'],1.5); self.assertGreater(s['target'],s['close']); self.assertEqual(s['reasons'],[])
    def test_book(self):
        now=time.time(); b=parse_book(raw_book(now),now,.1,C)
        self.assertGreater(b['obi'],.3); self.assertLess(b['spread_bps'],3); self.assertGreater(b['micro_bps'],0)
    def test_stale(self):
        now=time.time()
        with self.assertRaises(ValueError): parse_book(raw_book(now-30),now,.1,C)
    def test_crossed(self):
        now=time.time(); raw=raw_book(now); raw['asks'][0][0]='99.90'
        with self.assertRaises(ValueError): parse_book(raw,now,.1,C)
    def test_confirm(self):
        now=time.time(); books=[parse_book(raw_book(now,i),now,.1,C) for i in range(1,4)]
        self.assertEqual(confirm(books,{'close':100,'target':104},C,200),[])
        self.assertIn('COST_HURDLE',confirm(books,{'close':100,'target':101},C,200))
        self.assertIn('BOOK_SEQUENCE',confirm([books[0]]*3,{'close':100,'target':104},C,200))
    def test_walk(self):
        self.assertAlmostEqual(walk([(100,1),(101,1)],2),100.5)
        with self.assertRaises(ValueError): walk([(100,1)],2)
    def test_journal_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'j.db'; j=Journal(path,C); now=time.time(); b=parse_book(raw_book(now),now,.1,C)
            j.enter('SOL-USD',{'target':104},b,200,C); row=j.open(); self.assertLessEqual(row['outlay'],200); j.db.close()
            j=Journal(path,C); row=j.open(); self.assertIsNotNone(row); j.close(row,b,'TEST'); self.assertIsNone(j.open()); self.assertLess(j.equity(),1000); j.db.close()
    def test_cost(self):
        self.assertLess(net_return(100,101,C),0); self.assertGreater(net_return(100,103,C),0)

if __name__=='__main__': unittest.main()
