import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from bridge import validate_feed,private_url,auth_env
from collector import normalize,write_run

class BridgeTests(unittest.TestCase):
    def make_feed(self,root):
        row=normalize({"site":"example","id":"1","title":"Engineer","company":"Example","job_url":"https://example.com/jobs/1"},{"term":"engineer","location":"Example"},"now")
        write_run(root/"data","20261217T000000Z-12345678","now","smoke",[row],[],{"sources":["example"],"hours_old":15})
    def test_valid(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            self.make_feed(p)
            self.assertEqual(validate_feed(p),"20261217T000000Z-12345678")
    def test_invalid_shard_path(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.make_feed(p)
            m=p/"data/runs/20261217T000000Z-12345678/manifest.json"
            j=json.loads(m.read_text());j["shards"][0]["path"]="../../secret.json";m.write_text(json.dumps(j))
            with self.assertRaises(ValueError):validate_feed(p)
    def test_invalid_count(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.make_feed(p)
            m=p/"data/latest.json";j=json.loads(m.read_text());j["runs"][0]["unique_count"]=999;m.write_text(json.dumps(j))
            with self.assertRaises(ValueError):validate_feed(p)
    @patch.dict("os.environ",{"PRIVATE_REPOSITORY":"owner/private-feed","PRIVATE_REPOSITORY_TOKEN":"test-only"},clear=True)
    def test_credential_not_in_url(self):
        self.assertEqual(private_url(),"https://github.com/owner/private-feed.git")
        env=auth_env()
        self.assertNotIn("PRIVATE_REPOSITORY_TOKEN",env)
        self.assertNotIn("test-only",env["GIT_CONFIG_VALUE_0"])
    @patch.dict("os.environ",{"PRIVATE_REPOSITORY":"https://untrusted.example"},clear=True)
    def test_destination_rejected(self):
        with self.assertRaises(ValueError):private_url()
