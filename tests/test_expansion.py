import time
import unittest
from unittest.mock import patch
from collector import collect_site, source_queue
from ats import raw_row, fetch_board, PartialBoard
Q={"term":"software engineer","location":"India","remote":False}
CONFIG={"sources":["naukri"],"batch_size":2,"query_timeout_seconds":5,"hours_old":48}
def row(i):
    return {"site":"naukri","id":str(i),"title":"Software Engineer","company":"Example","job_url":f"https://example.com/jobs/{i}"}
class ExpansionTests(unittest.TestCase):
    @patch("collector.time.sleep")
    @patch("collector.fetch_query")
    def test_pagination_keeps_all_pages(self,fetch,sleep):
        fetch.side_effect=[([row(1),row(2)],"returned",""),([row(3),row(4)],"returned",""),([row(5)],"returned","")]
        rows,coverage,pending=collect_site("naukri",CONFIG,[Q],[],time.monotonic()+100,"now",False)
        self.assertEqual(len(rows),5)
        self.assertEqual([c["offset"] for c in coverage],[0,2,4])
        self.assertEqual(pending,[])
    @patch("collector.time.sleep")
    @patch("collector.fetch_query")
    def test_repeated_page_stops(self,fetch,sleep):
        fetch.return_value=([row(1),row(2)],"returned","")
        rows,coverage,pending=collect_site("naukri",CONFIG,[Q],[],time.monotonic()+100,"now",False)
        self.assertEqual(len(coverage),2)
        self.assertEqual(coverage[-1]["status"],"repeated_page")
        self.assertEqual(len(pending),0)
    @patch("collector.fetch_query")
    def test_block_defers(self,fetch):
        fetch.return_value=([],"partial","HTTP 429")
        rows,coverage,pending=collect_site("naukri",CONFIG,[Q],[],time.monotonic()+100,"now",False)
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(len(pending),1)
        self.assertEqual(coverage[-1]["status"],"deferred")
    def test_queue_precedence(self):
        pending=[{**Q,"offset":50}]
        self.assertEqual(list(source_queue([Q],pending)),pending)
    def test_unknown_date_preserved(self):
        gh=raw_row({"company":"X","slug":"x","provider":"greenhouse"},{"id":1,"title":"Software Engineer","absolute_url":"https://example.com/job/1","updated_at":"2026-12-17"})
        self.assertNotIn("date_posted",gh)
        self.assertEqual(gh["site"],"ats_greenhouse")
    @patch("ats.time.sleep")
    @patch("ats.get_json")
    def test_lever_partial_preserves_previous(self,get,sleep):
        get.side_effect=[[{"id":i} for i in range(100)],TimeoutError()]
        with self.assertRaises(PartialBoard) as e:
            fetch_board({"provider":"lever","slug":"x"},time.monotonic()+60)
        self.assertEqual(len(e.exception.jobs),100)
    @patch("ats.get_json")
    def test_smartrecruiters_public_only(self,get):
        get.return_value={"content":[{"id":"42","name":"Software Engineer","releasedDate":"2026-12-17","location":{"city":"Bengaluru","country":"in"}}]}
        board={"provider":"smartrecruiters","slug":"x","company":"X"}
        row=raw_row(board,fetch_board(board,time.monotonic()+60)[0])
        self.assertIn("destination=PUBLIC",get.call_args.args[0])
        self.assertEqual(row["job_url"],"https://jobs.smartrecruiters.com/x/42")
        self.assertEqual(row["date_posted"],"2026-12-17")
