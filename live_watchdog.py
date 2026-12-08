"""Mean-reversion-only process supervision; no exchange calls or credentials."""
import json, logging, os, subprocess, sys, time
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from live_engine import lock
ROOT=Path(__file__).resolve().parent
LOG=logging.getLogger('mr_watchdog')

def supervise(root=ROOT, launch=subprocess.Popen, clock=time.monotonic, sleep=time.sleep):
    data=root/'data'; data.mkdir(exist_ok=True)
    cfg=json.loads((root/'live_config.json').read_text(encoding='utf-8-sig'))
    if cfg.get('enable_live') is not True or cfg.get('dedicated_portfolio_confirmed') is not True:
        LOG.error('Live opt-in absent; watchdog will not start'); return 2
    crashes=deque()
    with lock(data/'live_watchdog.lock'):
        while True:
            # Refuse to launch alongside manually started runner.
            try:
                with lock(data/'live.lock'): pass
            except OSError:
                LOG.error('Live engine lock already held; refusing duplicate child'); return 2
            LOG.info('Launching mean-reversion child')
            # No shell, no pause, no credentials in command line. Child has its own lock.
            child=launch([sys.executable,'-u',str(root/'live_engine.py'),'run','--confirm-live'],cwd=str(root),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            rc=child.wait()
            if rc==0 and (data/'stop_live_requested.flag').exists():
                LOG.info('Child confirmed graceful stop'); return 0
            now=clock(); crashes.append(now)
            while crashes and now-crashes[0]>600: crashes.popleft()
            LOG.error('Child exited code=%s; recent exits=%s/5',rc,len(crashes))
            if len(crashes)>=5:
                LOG.critical('Restart limit reached; inspect live.log and verify Coinbase protection manually'); return 3
            sleep(min(60,10*len(crashes)))

def main():
    data=ROOT/'data'; data.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s | %(levelname)s | %(message)s',handlers=[RotatingFileHandler(data/'live_watchdog.log',maxBytes=2_000_000,backupCount=3,encoding='utf-8'),logging.StreamHandler()])
    try: return supervise()
    except (OSError,ValueError,RuntimeError) as ex:
        LOG.error('Watchdog startup failed: %s',ex); return 2
if __name__=='__main__': sys.exit(main())
