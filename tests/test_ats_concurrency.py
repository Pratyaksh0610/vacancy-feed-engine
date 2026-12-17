import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from ats import collect_ats

class AtsConcurrencyTests(unittest.TestCase):
    def test_provider_serial_and_blocked(self):
        pause=time.sleep;lock=threading.Lock(); active=set(); observed=[]; peak=[0]
        class Blocked(Exception):code=429
        def fetch(board,deadline):
            p=board["provider"]
            with lock:
                self.assertNotIn(p,active)
                active.add(p);peak[0]=max(peak[0],len(active));observed.append((p,board["slug"]))
            pause(.02)
            with lock:active.remove(p)
            if p=="lever":raise Blocked()
            return []
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);registry=root/"registry.json"
            boards=[{"provider":p,"slug":str(i),"company":"Example"} for i in range(2) for p in ("greenhouse","ashby","lever","smartrecruiters")]
            registry.write_text(json.dumps({"boards":boards}))
            cfg={"registry_path":str(registry),"runtime_budget_seconds":30,"ats_budget_seconds":30,"ats_active_boards":500,"ats_concurrency":3}
            with patch("ats.fetch_board",side_effect=fetch),patch("ats.time.sleep",side_effect=lambda v:None):
                rows,cov=collect_ats(cfg,root,"now",False,lambda *a:None)
            self.assertLessEqual(peak[0],3)
            self.assertEqual(sum(x[0]=="lever" for x in observed),1)
            self.assertEqual(len(cov),len(boards))
            self.assertEqual(sum(c["status"]=="deferred" for c in cov),1)
