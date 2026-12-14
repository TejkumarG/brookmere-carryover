"""HTTP API tests. Skipped when FastAPI is not installed (the command line needs no packages)."""

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACK = os.path.join(ROOT, "data", "pack_v2")
sys.path.insert(0, ROOT)

try:
    from fastapi.testclient import TestClient

    from carryover.api import app
except ImportError:  # pragma: no cover
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="carryover-api-")
        self.out = os.path.join(self.tmp, "out")
        self.client = TestClient(app)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_pack(self, **extra):
        return self.client.post("/runs", json={"pack_dir": PACK, "out_dir": self.out, **extra})

    def test_run_matches_command_line(self):
        r = self.run_pack()
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["status"], body["result"]["carried"], body["result"]["queue"],
                          body["result"]["lost_reviews"]), ("ok", 251, 17, 4))
        # rerun applies nothing twice
        self.assertEqual(self.run_pack().json()["result"]["new_ledger_events"], 0)

    def test_queue_summary_rows_lost_issues(self):
        self.run_pack()
        q = self.client.get("/runs/queue", params={"out_dir": self.out}).json()
        self.assertEqual(q["total"], 17)
        self.assertEqual(q["rows"][0]["priority"], "high")
        self.assertEqual(self.client.get("/runs/rows", params={"out_dir": self.out, "action": "carry"})
                         .json()["total"], 251)
        self.assertEqual(self.client.get("/runs/lost", params={"out_dir": self.out}).json()["total"], 4)
        self.assertIn("steps", self.client.get("/runs/summary", params={"out_dir": self.out}).json())
        self.assertEqual(self.client.get("/runs/issues", params={"out_dir": self.out}).json()["total"], 0)

    def test_undo_then_rerun(self):
        self.run_pack()
        row = self.client.get("/runs/rows", params={"out_dir": self.out, "action": "carry", "limit": 1}).json()["rows"][0]
        r = self.client.post("/carries/undo", json={"out_dir": self.out, "carry_id": row["carry_id"], "by": "test"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.run_pack().json()["result"]["carried"], 250)
        missing = self.client.post("/carries/undo", json={"out_dir": self.out, "carry_id": "nope", "by": "test"})
        self.assertEqual(missing.status_code, 404)

    def test_errors_are_clean(self):
        bad = self.client.post("/runs", json={"pack_dir": os.path.join(self.tmp, "missing"), "out_dir": self.out})
        self.assertEqual((bad.status_code, bad.json()["status"]), (200, "input_error"))
        self.assertEqual(self.client.get("/runs/queue", params={"out_dir": self.out}).status_code, 404)
        self.assertEqual(self.run_pack(max_queue_fraction=2).status_code, 422)
        self.assertEqual(self.client.get("/packs/validate", params={"pack_dir": PACK}).json()["versions"], [1, 2])


if __name__ == "__main__":
    unittest.main()
