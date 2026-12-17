import json
import tempfile
import unittest
from pathlib import Path
from preprocess import annotate
from collector import normalize,write_run
from bridge import validate_feed

POLICY={"mode":"shadow","target_years":2,"eligible_country_aliases":["Exampleland","EL"],
        "other_country_aliases":["Otherland"],"minimum_fixed_annual":60000,
        "fixed_currency_aliases":["USD"],"annual_salary_units":{"k/year":1000}}
NOW="2026-01-01T12:00:00+00:00"
def sample(**kw):
    return {"experience_range":"","job_type":"","location":"","remote":"","description_excerpt":"","posted_date":"",**kw}
def axis(name,**kw):
    return annotate(sample(**kw),POLICY,NOW,15)["axes"][name]["status"]

class PreprocessTests(unittest.TestCase):
    def test_inclusive_ranges(self):
        for text in ("1-3","2-4","2–7 years","1 to 4 yrs","0-2 years","2+ years","2 years+","minimum 2 years"):
            with self.subTest(text=text):self.assertEqual(axis("experience",experience_range=text),"pass")
    def test_outside_ranges(self):
        for text in ("3-5","3+","4+ years","0-1 years","minimum 3 years","up to 1 year"):
            with self.subTest(text=text):self.assertEqual(axis("experience",experience_range=text),"exclude")
    def test_ambiguous_experience(self):
        for text in ("","3 years preferred","3 years","1–4 or 5–7 years","3 to 1 years","3+ years or equivalent"):
            with self.subTest(text=text):self.assertEqual(axis("experience",experience_range=text),"unknown")
        self.assertEqual(axis("experience",experience_range="3+",description_excerpt="Experience: 1-3 years"),"unknown")
        self.assertEqual(axis("experience",experience_range="3+",description_excerpt="2 years preferred"),"unknown")
    def test_explicit_required(self):
        self.assertEqual(axis("experience",description_excerpt="Minimum 3 years of experience required"),"exclude")
        self.assertEqual(axis("experience",description_excerpt="Minimum experience: 3 years"),"exclude")
    def test_employment(self):
        for job_type in ("contract","fixed-term","part-time","internship","temporary","full-time contract","contract-to-hire"):
            self.assertEqual(axis("employment",job_type=job_type),"exclude")
        self.assertEqual(axis("employment",job_type="fulltime"),"unknown")
        self.assertEqual(axis("employment",job_type="permanent full-time"),"pass")
        self.assertEqual(axis("employment",job_type="full-time",description_excerpt="Employment type: contract"),"exclude")
        self.assertEqual(axis("employment",job_type="permanent full-time",description_excerpt="Employment type: contract"),"unknown")
    def test_country(self):
        self.assertEqual(axis("location",location="Any city, Exampleland"),"pass")
        self.assertEqual(axis("location",location="City, Otherland",remote="False"),"exclude")
        self.assertEqual(axis("location",location="City, Otherland",remote="True"),"unknown")
        self.assertEqual(axis("location",location="City, Otherland"),"unknown")
        self.assertEqual(axis("location",location="City, Otherland",remote=False,description_excerpt="Can work remotely"),"unknown")
        self.assertEqual(axis("location",location="City, Otherland, Exampleland",remote=False),"unknown")
    def test_salary(self):
        for text in ("CTC: USD 20-40 k/year","Salary: USD 20-40 k/year","Estimated fixed salary: USD 20-40 k/year","Fixed pay: USD 20-40 k/year plus bonus",""):
            self.assertEqual(axis("compensation",description_excerpt=text,salary={"max_amount":"40000"}),"unknown")
        self.assertEqual(axis("compensation",description_excerpt="Fixed pay: USD 20–40 k/year"),"exclude")
        self.assertEqual(axis("compensation",description_excerpt="Fixed pay: USD 50–60 k/year"),"pass")
        self.assertEqual(axis("compensation",description_excerpt="Fixed pay: USD 50–80 k/year"),"pass")
        self.assertEqual(axis("compensation",description_excerpt="Fixed pay: USD 20–40 k/year\nFixed pay: USD 60-80 k/year"),"unknown")
    def test_posted_date_only(self):
        self.assertEqual(annotate(sample(posted_date="2026-01-01"),POLICY,NOW,15)["freshness"],"recent_or_uncertain_date_only")
        self.assertEqual(annotate(sample(posted_date="2025-12-01"),POLICY,NOW,15)["freshness"],"older_date_only")
    def test_shadow_preserves_rejected_and_conflicts(self):
        q={"term":"engineer","location":"Exampleland"}
        raw={"site":"example","id":"1","title":"Engineer","company":"Example","job_url":"https://example.com/jobs/1","experience_range":"3+"}
        a=normalize(raw,q,NOW)
        b=normalize({**raw,"id":"2","experience_range":"1-3"},q,NOW)
        c=normalize({**raw,"id":"2","experience_range":"5+"},q,NOW)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            m=write_run(root/"data","20260101T000000Z-12345678",NOW,"scheduled",[a,b,c],[],{"sources":["example"],"hours_old":15,"preprocessing":POLICY})
            rows=[r for sh in m["shards"] for r in json.loads((root/sh["path"]).read_text())]
            self.assertEqual(len(rows),2)
            self.assertEqual(m["preprocessing"]["raw_records_removed"],0)
            self.assertEqual(rows[0]["preprocessing"]["classification"],"proposed_exclusion")
            self.assertEqual(rows[1]["preprocessing"]["classification"],"review")
            self.assertTrue(rows[1]["preprocessing"]["conflicting_source_evidence"])
            self.assertEqual(rows[1]["preprocessing"]["exact_url_duplicate_hint"],rows[0]["key"])
            self.assertEqual(validate_feed(root),m["run_id"])
