"""HTTP API integration tests using a temporary DB and ephemeral port."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from power_monitor.db import connect, init_db


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["POWER_DB"] = os.path.join(cls.tmp.name, "api.db")
        conn = connect()
        init_db(conn)
        conn.close()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app_module.Handler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        os.environ.pop("POWER_DB", None)

    def request(self, method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read().decode())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode())

    def login(self, pin):
        status, body = self.request("POST", "/api/login", {"pin": pin})
        self.assertEqual(status, 200, body)
        return body["token"], body["user"]

    def test_full_flow(self):
        # health public
        status, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")

        # auth required for protected endpoints
        status, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 401)
        status, _ = self.request("POST", "/api/login", {"pin": "9999"})
        self.assertEqual(status, 401)

        tokens = {}
        for pin, uid in [("1111", "ramesh"), ("2222", "anitha"), ("3333", "meenakshi"),
                         ("4444", "kavitha"), ("5555", "prakash")]:
            tok, user = self.login(pin)
            self.assertEqual(user["user_id"], uid)
            tokens[uid] = tok

        # ingest sample feed without login
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_feed.json")) as fh:
            feed = json.load(fh)
        status, counts = self.request("POST", "/api/ingest", feed)
        self.assertEqual(status, 200)
        self.assertEqual(counts["accepted"], 11)
        self.assertEqual(counts["duplicates"], 1)
        self.assertEqual(counts["faults"], 1)
        # re-ingest is idempotent
        status, counts2 = self.request("POST", "/api/ingest", feed)
        self.assertEqual(counts2["accepted"], 0)
        self.assertEqual(counts2["duplicates"], 12)

        # overview
        status, ov = self.request("GET", "/api/overview", token=tokens["kavitha"])
        self.assertEqual(status, 200)
        by_id = {m["machine_id"]: m for m in ov["machines"]}
        self.assertEqual(len(by_id), 12)
        self.assertEqual(by_id["M01"]["state"], "cutting")
        self.assertEqual(by_id["M05"]["last_meter_id"], "EM-05B")
        self.assertEqual(by_id["M05"]["last_ts_utc"], "2026-11-10T04:35:00Z")

        # alerts: only meter_fault from sample
        status, al = self.request("GET", "/api/alerts?status=all", token=tokens["ramesh"])
        self.assertEqual(status, 200)
        self.assertEqual(al["count"], 1)
        alert_id = al["alerts"][0]["id"]
        self.assertEqual(al["alerts"][0]["alert_type"], "meter_fault")

        # manager cannot ack; supervisor can ack with RCA note
        status, _ = self.request("POST", f"/api/alerts/{alert_id}/ack",
                                 {"rca_note": "check CT wiring"}, token=tokens["kavitha"])
        self.assertEqual(status, 403)
        status, _ = self.request("POST", f"/api/alerts/{alert_id}/ack",
                                 {"rca_note": ""}, token=tokens["ramesh"])
        self.assertEqual(status, 400)
        status, acked = self.request(
            "POST", f"/api/alerts/{alert_id}/ack",
            {"rca_note": "operator left coolant pump on during tea break"},
            token=tokens["ramesh"])
        self.assertEqual(status, 200)
        self.assertEqual(acked["alert"]["rca_note"],
                         "operator left coolant pump on during tea break")
        self.assertEqual(acked["alert"]["ack_by"], "ramesh")
        status, open_al = self.request("GET", "/api/alerts?status=open", token=tokens["ramesh"])
        self.assertEqual(open_al["count"], 0)

        # shift report
        status, rep = self.request("GET", "/api/reports/shift?date=2026-11-10&shift=A",
                                   token=tokens["kavitha"])
        self.assertEqual(status, 200)
        self.assertAlmostEqual(rep["summary"]["total_kwh"], 3.52, places=5)
        self.assertEqual(rep["summary"]["fault_count"], 1)
        self.assertEqual(len(rep["top3"]), 3)
        status, rep_b = self.request("GET", "/api/reports/shift?date=2026-11-10&shift=B",
                                     token=tokens["kavitha"])
        self.assertEqual(status, 200)
        self.assertAlmostEqual(rep_b["summary"]["total_kwh"], 2.83, places=5)
        self.assertAlmostEqual(rep_b["summary"]["tariffs"]["peak"]["kwh"],
                               2.83 * (8.55 * 10 / 60) / (8.5 * 20 / 60), places=5)
        self.assertAlmostEqual(rep_b["summary"]["tariffs"]["normal"]["kwh"],
                               2.83 * (8.45 * 10 / 60) / (8.5 * 20 / 60), places=5)
        status, _ = self.request("GET", "/api/reports/shift?date=bad&shift=A", token=tokens["kavitha"])
        self.assertEqual(status, 400)

        # supervisor cannot add correction; maintenance can; report reflects it
        status, _ = self.request("POST", "/api/corrections", {
            "machine_id": "M01", "shift_date": "2026-11-10", "shift_code": "A",
            "delta_kwh": 1.0, "delta_cost": 8.0, "reason": "test",
        }, token=tokens["ramesh"])
        self.assertEqual(status, 403)
        status, corr = self.request("POST", "/api/corrections", {
            "machine_id": "M09", "shift_date": "2026-11-10", "shift_code": "A",
            "delta_kwh": 1.0, "delta_cost": 10.5, "reason": "CT ratio adjustment after swap",
        }, token=tokens["meenakshi"])
        self.assertEqual(status, 201)
        self.assertEqual(corr["correction"]["created_by"], "meenakshi")
        status, rep2 = self.request("GET", "/api/reports/shift?date=2026-11-10&shift=A",
                                    token=tokens["kavitha"])
        self.assertAlmostEqual(rep2["summary"]["total_kwh"], 4.52, places=5)
        self.assertAlmostEqual(rep2["summary"]["total_cost"],
                               rep["summary"]["total_cost"] + 10.5, places=5)
        self.assertEqual(len(rep2["corrections"]), 1)

        # mappings: list, reject overlap, accept non-overlap
        status, maps = self.request("GET", "/api/meter-assignments", token=tokens["prakash"])
        self.assertEqual(status, 200)
        self.assertTrue(any(a["meter_id"] == "EM-05B" for a in maps["assignments"]))
        status, _ = self.request("POST", "/api/meter-assignments", {
            "meter_id": "EM-99A", "machine_id": "M01",
            "valid_from": "2026-11-10T06:00:00+05:30", "to": None,
            "ct_ratio": 1.0, "note": "overlap test",
        }, token=tokens["prakash"])
        self.assertEqual(status, 409)
        status, _ = self.request("POST", "/api/meter-assignments", {
            "meter_id": "EM-99A", "machine_id": "M01",
            "valid_from": "2019-01-01T00:00:00+05:30", "valid_to": "2020-01-01T00:00:00+05:30",
            "ct_ratio": 2.0, "note": "historical test",
        }, token=tokens["prakash"])
        self.assertEqual(status, 201)
        status, _ = self.request("POST", "/api/meter-assignments", {
            "meter_id": "EM-98A", "machine_id": "M01",
            "valid_from": "2019-06-01T00:00:00+05:30", "valid_to": "2020-06-01T00:00:00+05:30",
            "ct_ratio": 1.0,
        }, token=tokens["prakash"])
        self.assertEqual(status, 409)

        # week report
        status, week = self.request("GET", "/api/reports/week?start=2026-11-10",
                                    token=tokens["kavitha"])
        self.assertEqual(status, 200)
        self.assertEqual(len(week["buckets"]), 21)
        self.assertEqual(week["start_date"], "2026-11-10")
        self.assertEqual(week["end_date"], "2026-11-16")
        self.assertEqual(len(week["top3"]), 3)

        # static UI served
        with urllib.request.urlopen(self.base + "/") as res:
            html = res.read().decode()
        self.assertIn("Unit-2 CNC Power Monitor", html)


if __name__ == "__main__":
    unittest.main()
