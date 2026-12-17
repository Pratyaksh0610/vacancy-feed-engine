import unittest
from collector import source_queue, catchup_window

class WindowTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(catchup_window("2026-12-17T02:30:00+00:00",None,15,48),(15,False))
    def test_gap(self):
        self.assertEqual(catchup_window("2026-12-17T12:30:00+00:00","2026-12-17T02:30:00+00:00",15,48),(25,False))
        self.assertEqual(catchup_window("2026-12-19T12:30:00+00:00","2026-12-17T02:30:00+00:00",15,48),(48,True))
    def test_resume_restarts_offset_and_interleaves(self):
        a={"term":"frontend engineer","location":"India","remote":False}
        b={**a,"term":"backend engineer"}
        c={**a,"term":"SDE"}
        pending=[{**c,"offset":100,"anchor":"2026-12-17T02:30:00+00:00"}]
        q=list(source_queue([a,b,c],pending,"2026-12-17T12:30:00+00:00",15,48))
        self.assertEqual([x["term"] for x in q],[a["term"],c["term"],b["term"]])
        self.assertEqual([x["window_hours"] for x in q],[15,25,15])
        self.assertEqual(q[1]["offset"],0)
        self.assertTrue(q[1]["resumed"])
    def test_missed_run_catchup(self):
        a={"term":"SDE","location":"India","remote":False}
        q=list(source_queue([a],[],"2026-12-17T12:30:00+00:00",15,48,"2026-12-16T12:30:00+00:00"))
        self.assertEqual(q[0]["window_hours"],39)
