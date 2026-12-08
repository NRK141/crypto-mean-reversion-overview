import json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from live_watchdog import supervise
from live_engine import lock
class Watchdog(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); self.data=self.root/'data'; self.data.mkdir(); self.cfg=self.root/'live_config.json'; self.cfg.write_text(json.dumps({'enable_live':True,'dedicated_portfolio_confirmed':True})); self.launch=Mock(); self.launch.return_value.wait.return_value=1
    def tearDown(self): self.tmp.cleanup()
    def run_supervisor(self): return supervise(self.root,self.launch,lambda:1,lambda _:None)
    def test_disabled(self):
        self.cfg.write_text('{}'); self.assertEqual(self.run_supervisor(),2); self.launch.assert_not_called()
    def test_crash_limit(self):
        self.assertEqual(self.run_supervisor(),3); self.assertEqual(self.launch.call_count,5)
    def test_graceful_stop(self):
        (self.data/'stop_live_requested.flag').touch(); self.launch.return_value.wait.return_value=0
        self.assertEqual(self.run_supervisor(),0); self.assertEqual(self.launch.call_count,1)
    def test_stop_requested_crash_still_restarts(self):
        (self.data/'stop_live_requested.flag').touch(); self.launch.return_value.wait.side_effect=[1,0]
        self.assertEqual(self.run_supervisor(),0); self.assertEqual(self.launch.call_count,2)
    def test_duplicate(self):
        with lock(self.data/'live.lock'):
            self.assertEqual(self.run_supervisor(),2)
        self.launch.assert_not_called()
