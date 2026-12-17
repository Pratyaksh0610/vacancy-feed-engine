import json
from pathlib import Path
import tempfile
import unittest

from collector import canonical, normalize, plan, write_run, now

Q = {"term": "software engineer", "location": "India", "remote": False}
BASE = {"site": "naukri", "id": "123", "title": "Senior Software Engineer", "company": "Example",
        "job_url": "https://www.naukri.com/job-listings-example-123?utm_source=search",
        "experience_range": "1-7 years", "date_posted": None}
class CollectorTests(unittest.TestCase):
    def test_tracking(self):
        self.assertEqual(canonical("https://in.linkedin.com/jobs/view/example-123/?trk=foo"), "https://www.linkedin.com/jobs/view/123")
        self.assertEqual(canonical("https://www.indeed.com/viewjob?jk=123&utm_source=y"), "https://www.indeed.com/viewjob?jk=123")
    def test_high_recall(self):
        row = normalize(BASE, Q, "now")
        self.assertEqual(row["title"], "Senior Software Engineer")
        self.assertEqual(row["experience_range"], "1-7 years")
        self.assertEqual(row["date_precision"], "unknown")
        self.assertEqual(normalize({**BASE, "experience_range": None}, Q, "now")["experience_range"], "")
        self.assertNotEqual(row["key"], normalize({**BASE, "id": "124"}, Q, "now")["key"])
    def test_excerpt(self):
        row = normalize({**BASE, "description": "x"*3000+"\n1-7 years of experience required"}, Q, "now")
        self.assertIn("1-7 years", row["description_excerpt"])
    def test_invalid_url(self):
        self.assertIsNone(normalize({**BASE, "job_url":"not a url"}, Q, "now"))
    def test_dedup_and_manifest(self):
        row = normalize(BASE, Q, "now")
        other = normalize({**BASE, "id":"124"}, Q, "now")
        config = {"sources":["naukri"], "hours_old":48}
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            m=write_run(p, "20261217T000000Z-12345678", now().isoformat(), "smoke", [row,row,other], [], config)
            self.assertEqual(m["raw_count"],3)
            self.assertEqual(m["unique_count"],2)
            self.assertEqual(len(json.loads((p / m["shards"][0]["path"].removeprefix("data/")).read_text())),2)
            self.assertEqual(json.loads((p/"latest.json").read_text())["runs"][0]["unique_count"],2)
    def test_plan(self):
        config=json.loads(Path("config.json").read_text())
        p=plan(config,False)
        self.assertTrue(any(x["remote"] for x in p))
        self.assertTrue(any(x["location"]==config["national_location"] for x in p))
        self.assertTrue(any(x["location"]==config["hubs"][0] for x in p))
        self.assertEqual(len(plan(config,True)),1)
if __name__ == "__main__":
    unittest.main()
