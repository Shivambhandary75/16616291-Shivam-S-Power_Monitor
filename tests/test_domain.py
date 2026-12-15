"""Domain tests: ingestion, immutability, mapping, resets, boundaries, alerts."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from power_monitor import domain
from power_monitor.db import connect, init_db


class DomainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def feed(self, packets):
        return domain.ingest_packets(self.conn, packets)

    def pkt(self, pid, meter, ts, kw, kwh):
        return {"packet_id": pid, "meter_id": meter, "ts": ts, "kw": kw, "kwh_total": kwh}

    # ---------- ingestion / immutability ----------
    def test_sample_feed_dedupe_fault_and_repair(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_feed.json")) as fh:
            packets = json.load(fh)
        counts = self.feed(packets)
        self.assertEqual(counts["received"], 12)
        self.assertEqual(counts["accepted"], 11)
        self.assertEqual(counts["duplicates"], 1)
        self.assertEqual(counts["faults"], 1)
        self.assertEqual(counts["invalid"], 0)
        total = self.conn.execute("SELECT COUNT(*) FROM raw_telemetry").fetchone()[0]
        self.assertEqual(total, 11)
        pkt4 = self.conn.execute("SELECT * FROM raw_telemetry WHERE packet_id='PKT-004'").fetchone()
        self.assertEqual(pkt4["ts_utc"], "2026-11-10T00:45:00Z")
        self.assertEqual(pkt4["ts_repaired"], 1)
        self.assertEqual(pkt4["ts_raw"], "2026-1110T06:15:00+05:30")
        fault = self.conn.execute("SELECT * FROM raw_telemetry WHERE packet_id='PKT-010'").fetchone()
        self.assertEqual(fault["is_fault"], 1)
        self.assertEqual(fault["kw"], -999.0)

    def test_raw_telemetry_is_append_only(self):
        self.feed([self.pkt("A1", "EM-01A", "2026-11-10T06:00:00+05:30", 1.0, 10.0)])
        with self.assertRaises(Exception):
            self.conn.execute("UPDATE raw_telemetry SET kw=2.0 WHERE packet_id='A1'")
        with self.assertRaises(Exception):
            self.conn.execute("DELETE FROM raw_telemetry WHERE packet_id='A1'")
        row = self.conn.execute("SELECT kw FROM raw_telemetry WHERE packet_id='A1'").fetchone()
        self.assertEqual(row["kw"], 1.0)

    def test_duplicate_conflict_keeps_original(self):
        self.feed([self.pkt("A1", "EM-01A", "2026-11-10T06:00:00+05:30", 1.0, 10.0)])
        counts = self.feed([self.pkt("A1", "EM-01A", "2026-11-10T06:00:00+05:30", 9.9, 99.0)])
        self.assertEqual(counts["conflicts"], 1)
        row = self.conn.execute("SELECT kw FROM raw_telemetry WHERE packet_id='A1'").fetchone()
        self.assertEqual(row["kw"], 1.0)

    def test_faults_excluded_from_energy_and_peak_but_counted(self):
        self.feed([
            self.pkt("F1", "EM-01A", "2026-11-10T06:00:00+05:30", 5.0, 100.0),
            self.pkt("F2", "EM-01A", "2026-11-10T06:10:00+05:30", -999.0, None),
        ])
        report = domain.build_report(self.conn, [("2026-11-10", "A")])
        m01 = [m for m in report["machines"] if m["machine_id"] == "M01"][0]
        self.assertEqual(m01["total_kwh"], 0.0)  # no closed valid interval, fault excluded
        self.assertEqual(m01["fault_count"], 1)
        self.assertEqual(report["summary"]["fault_count"], 1)
        self.assertEqual(m01["peak_kw"], 5.0)

    # ---------- mapping / swap ----------
    def test_meter_machine_time_bounded_mapping(self):
        assignments = domain.load_assignments(self.conn)
        # 09:30 IST EM-05A -> M05; 10:05 IST EM-05B -> M05
        a = domain.resolve_assignment(assignments, "EM-05A", "2026-11-10T04:00:00Z")
        b = domain.resolve_assignment(assignments, "EM-05B", "2026-11-10T04:35:00Z")
        self.assertEqual(a["machine_id"], "M05")
        self.assertEqual(b["machine_id"], "M05")
        # boundary: 10:00 IST = 04:30 UTC is exclusive end for A and inclusive start for B
        self.assertIsNone(domain.resolve_assignment(assignments, "EM-05A", "2026-11-10T04:30:00Z"))
        self.assertEqual(
            domain.resolve_assignment(assignments, "EM-05B", "2026-11-10T04:30:00Z")["machine_id"],
            "M05",
        )

    def test_swap_does_not_create_negative_delta(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_feed.json")) as fh:
            self.feed(json.load(fh))
        segs = domain.compute_intervals(self.conn)
        for s in segs:
            self.assertGreaterEqual(s["kwh"], 0.0)
        # M05 has no closed interval in sample (EM-05A only one valid + fault, EM-05B one valid)
        self.assertFalse(any(s["machine_id"] == "M05" for s in segs))

    # ---------- energy math ----------
    def test_reset_odometer_uses_trapezoid_not_negative(self):
        self.feed([
            self.pkt("R1", "EM-01A", "2026-11-10T06:00:00+05:30", 5.0, 100.0),
            self.pkt("R2", "EM-01A", "2026-11-10T06:10:00+05:30", 5.0, 0.8),
        ])
        segs = domain.compute_intervals(self.conn)
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0]["kwh"], 5.0 / 6.0, places=6)
        self.assertEqual(segs[0]["method"], "reset_integration")

    def test_out_of_order_packet_sorted_by_timestamp(self):
        self.feed([
            self.pkt("O1", "EM-06A", "2026-11-10T08:25:00Z", 11.40, 820.50),
            self.pkt("O2", "EM-06A", "2026-11-10T08:15:00Z", 11.00, 818.60),
        ])
        segs = domain.compute_intervals(self.conn)
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0]["kwh"], 1.90, places=6)
        self.assertEqual(segs[0]["ts_start_utc"], "2026-11-10T08:15:00Z")

    def test_tariff_boundary_allocation_1750_to_1810(self):
        self.feed([
            self.pkt("B1", "EM-09A", "2026-11-10T17:50:00+05:30", 8.40, 400.00),
            self.pkt("B2", "EM-09A", "2026-11-10T18:10:00+05:30", 8.60, 402.83),
        ])
        segs = domain.compute_intervals(self.conn)
        self.assertEqual(len(segs), 2)
        total = sum(s["kwh"] for s in segs)
        self.assertAlmostEqual(total, 2.83, places=6)
        norm = [s for s in segs if s["tariff"] == "normal"]
        peak = [s for s in segs if s["tariff"] == "peak"]
        self.assertEqual(len(norm), 1)
        self.assertEqual(len(peak), 1)
        self.assertAlmostEqual(norm[0]["kwh"], 2.83 * (8.45 * 10 / 60) / (8.5 * 20 / 60), places=6)
        self.assertAlmostEqual(peak[0]["kwh"], 2.83 * (8.55 * 10 / 60) / (8.5 * 20 / 60), places=6)
        self.assertEqual(norm[0]["shift_code"], "B")
        self.assertEqual(peak[0]["shift_code"], "B")

    def test_shift_and_tariff_boundary_2150_to_2210(self):
        self.feed([
            self.pkt("S1", "EM-09A", "2026-11-10T21:50:00+05:30", 8.40, 400.00),
            self.pkt("S2", "EM-09A", "2026-11-10T22:10:00+05:30", 8.60, 402.83),
        ])
        segs = domain.compute_intervals(self.conn)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0]["shift_code"], "B")
        self.assertEqual(segs[0]["tariff"], "peak")
        self.assertEqual(segs[1]["shift_code"], "C")
        self.assertEqual(segs[1]["tariff"], "offpeak")
        self.assertEqual(segs[1]["shift_date"], "2026-11-10")
        self.assertAlmostEqual(sum(s["kwh"] for s in segs), 2.83, places=6)

    def test_shift_attribution_after_midnight_to_previous_day_C(self):
        d, code = domain.shift_for(domain.parse_utc("2026-11-10T00:30:00+05:30"))
        self.assertEqual((d, code), ("2026-11-09", "C"))
        # 2026-11-10T18:30Z = 2026-11-11 00:00 IST -> C of 2026-11-10
        self.assertEqual(domain.shift_for(domain.parse_utc("2026-11-10T18:30:00Z")),
                         ("2026-11-10", "C"))

    # ---------- alerts ----------
    def test_sample_feed_8_second_spike_no_overload_alert(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_feed.json")) as fh:
            self.feed(json.load(fh))
        alerts = [dict(r) for r in self.conn.execute("SELECT * FROM alerts")]
        self.assertFalse(any(a["alert_type"] == "overload" for a in alerts))
        faults = [a for a in alerts if a["alert_type"] == "meter_fault"]
        self.assertEqual(len(faults), 1)
        self.assertEqual(faults[0]["meter_id"], "EM-05A")

    def test_sustained_overload_creates_one_alert(self):
        self.feed([
            self.pkt("L1", "EM-01A", "2026-11-10T07:00:00+05:30", 16.0, 100.0),
            self.pkt("L2", "EM-01A", "2026-11-10T07:00:30+05:30", 16.2, 100.1),
            self.pkt("L3", "EM-01A", "2026-11-10T07:01:05+05:30", 16.1, 100.3),
            self.pkt("L4", "EM-01A", "2026-11-10T07:02:00+05:30", 6.0, 100.5),
        ])
        alerts = [dict(r) for r in self.conn.execute("SELECT * FROM alerts WHERE alert_type='overload'")]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["machine_id"], "M01")
        self.assertIn("65s", alerts[0]["message"])

    def test_idle_over_15_min_alert_and_rca_preserved(self):
        self.feed([
            self.pkt("I1", "EM-02A", "2026-11-10T08:00:00+05:30", 0.80, 10.00),
            self.pkt("I2", "EM-02A", "2026-11-10T08:10:00+05:30", 0.75, 10.10),
            self.pkt("I3", "EM-02A", "2026-11-10T08:20:00+05:30", 0.80, 10.20),
            self.pkt("I4", "EM-02A", "2026-11-10T08:25:00+05:30", 6.00, 10.50),
        ])
        alerts = [dict(r) for r in self.conn.execute("SELECT * FROM alerts WHERE alert_type='idle_excess'")]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["machine_id"], "M02")
        self.conn.execute(
            "UPDATE alerts SET ack_by='ramesh', ack_at='2026-11-10T03:00:00Z',"
            " rca_note='operator left coolant pump on during tea break', status='acknowledged'"
            " WHERE id=?", (alerts[0]["id"],)
        )
        # Late packet triggers recalc; ack/RCA must survive.
        self.feed([self.pkt("I5", "EM-02A", "2026-11-10T08:35:00+05:30", 6.10, 10.60)])
        again = self.conn.execute("SELECT * FROM alerts WHERE alert_type='idle_excess'").fetchone()
        self.assertEqual(again["ack_by"], "ramesh")
        self.assertEqual(again["rca_note"], "operator left coolant pump on during tea break")
        self.assertEqual(again["status"], "acknowledged")

    def test_cutting_to_off_emits_trip_suspected(self):
        self.feed([
            self.pkt("T1", "EM-01A", "2026-11-10T08:00:00+05:30", 6.00, 10.00),
            self.pkt("T2", "EM-01A", "2026-11-10T08:05:00+05:30", 0.05, 10.10),
        ])
        alerts = [dict(r) for r in self.conn.execute(
            "SELECT * FROM alerts WHERE alert_type='trip_suspected'")]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["machine_id"], "M01")

    def test_ct_ratio_scales_power_and_odometer(self):
        # Historical assignment EM-99A for M01 before the default 2020 start.
        self.conn.execute(
            "INSERT INTO meter_assignments(meter_id, machine_id, valid_from_utc, valid_to_utc,"
            " ct_ratio, note, created_by, created_at) VALUES"
            " ('EM-99A','M01','2019-01-01T00:00:00Z','2020-01-01T00:00:00Z',2.0,'CT test','test','2019-01-01T00:00:00Z')"
        )
        self.feed([
            self.pkt("K1", "EM-99A", "2019-06-01T10:00:00+05:30", 3.00, 100.00),
            self.pkt("K2", "EM-99A", "2019-06-01T10:10:00+05:30", 3.00, 100.50),
        ])
        segs = domain.compute_intervals(self.conn)
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0]["kwh"], 1.0, places=6)  # 0.50 delta * 2.0 CT ratio
        self.assertAlmostEqual(segs[0]["avg_kw"], 6.0, places=6)

    def test_idle_under_15_min_no_alert(self):
        self.feed([
            self.pkt("J1", "EM-02A", "2026-11-10T08:00:00+05:30", 0.80, 10.00),
            self.pkt("J2", "EM-02A", "2026-11-10T08:10:00+05:30", 0.75, 10.10),
            self.pkt("J3", "EM-02A", "2026-11-10T08:14:00+05:30", 6.00, 10.30),
        ])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE alert_type='idle_excess'").fetchone()[0]
        self.assertEqual(count, 0)

    # ---------- reports / idle waste / corrections ----------
    def test_idle_waste_and_cost_in_shift_report(self):
        self.feed([
            self.pkt("W1", "EM-02A", "2026-11-10T08:00:00+05:30", 0.80, 10.00),
            self.pkt("W2", "EM-02A", "2026-11-10T08:10:00+05:30", 0.80, 10.133333),
        ])
        report = domain.build_report(self.conn, [("2026-11-10", "A")])
        m02 = [m for m in report["machines"] if m["machine_id"] == "M02"][0]
        self.assertAlmostEqual(m02["idle_kwh"], 0.133333, places=5)
        self.assertAlmostEqual(m02["idle_cost"], 0.133333 * 8.0, places=4)
        self.assertEqual(report["cells"]["C1"]["total_kwh"], m02["total_kwh"])

    def test_corrections_ledger_folded_into_report(self):
        self.feed([self.pkt("C1", "EM-01A", "2026-11-10T06:00:00+05:30", 5.0, 100.0)])
        self.conn.execute(
            "INSERT INTO corrections(machine_id, shift_date, shift_code, delta_kwh, delta_cost,"
            " reason, created_by, created_at) VALUES"
            " ('M01','2026-11-10','A',2.5,20.0,'CT ratio correction','meenakshi','2026-11-10T05:00:00Z')"
        )
        report = domain.build_report(self.conn, [("2026-11-10", "A")])
        m01 = [m for m in report["machines"] if m["machine_id"] == "M01"][0]
        self.assertAlmostEqual(m01["adjustment_kwh"], 2.5)
        self.assertAlmostEqual(m01["total_kwh"], m01["raw_kwh"] + 2.5)
        self.assertEqual(report["summary"]["adjustment_cost"], 20.0)
        self.assertEqual(len(report["corrections"]), 1)
        # raw untouched
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM raw_telemetry").fetchone()[0], 1)

    def test_sample_shift_report_totals(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_feed.json")) as fh:
            self.feed(json.load(fh))
        report = domain.build_report(self.conn, [("2026-11-10", "A")])
        # Shift A: M01 1.05+0.55+0.02 + M06 1.90 = 3.52; M09 is 17:50-18:10 (shift B).
        self.assertAlmostEqual(report["summary"]["total_kwh"], 3.52, places=6)
        self.assertEqual(report["summary"]["fault_count"], 1)
        self.assertEqual(len(report["top3"]), 3)
        report_b = domain.build_report(self.conn, [("2026-11-10", "B")])
        self.assertAlmostEqual(report_b["summary"]["total_kwh"], 2.83, places=6)
        self.assertEqual(report_b["top3"][0]["machine_id"], "M09")


if __name__ == "__main__":
    unittest.main()
