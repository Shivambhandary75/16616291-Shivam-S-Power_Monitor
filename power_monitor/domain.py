"""Domain logic: time parsing, meter mapping, energy allocation, alerts & reports."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc

# (machine_id, cell, machine_type, rated_max_kw, off_kw, idle_max_kw)
MACHINE_DEFS = [
    ("M01", "C1", "VMC-850", 15.0, 0.15, 1.80),
    ("M02", "C1", "VMC-850", 15.0, 0.15, 1.80),
    ("M03", "C1", "CNC Lathe", 11.0, 0.10, 1.20),
    ("M04", "C1", "CNC Lathe", 11.0, 0.10, 1.20),
    ("M05", "C2", "5-Axis Mill", 22.0, 0.20, 2.50),
    ("M06", "C2", "5-Axis Mill", 22.0, 0.20, 2.50),
    ("M07", "C2", "Surface Grinder", 7.5, 0.10, 0.90),
    ("M08", "C2", "Surface Grinder", 7.5, 0.10, 0.90),
    ("M09", "C3", "Boring Mill", 18.5, 0.20, 2.20),
    ("M10", "C3", "Boring Mill", 18.5, 0.20, 2.20),
    ("M11", "C3", "HMC-500", 18.5, 0.20, 2.20),
    ("M12", "C3", "HMC-500", 18.5, 0.20, 2.20),
]

# (user_id, name, role, pin) — PINs are hashed before storage.
USER_DEFS = [
    ("ramesh", "Ramesh", "supervisor", "1111"),
    ("anitha", "Anitha", "supervisor", "2222"),
    ("meenakshi", "Meenakshi", "maintenance", "3333"),
    ("kavitha", "Kavitha", "manager", "4444"),
    ("prakash", "Prakash", "it_admin", "5555"),
]

TARIFF_PRICES = {"normal": 8.00, "peak": 10.50, "offpeak": 6.00}
SHIFTS = ("A", "B", "C")
OVERLOAD_DEBOUNCE_SECONDS = 60.0
IDLE_ALERT_SECONDS = 15 * 60.0

_MALFORMED_DATE_RE = re.compile(r"^(\d{4})-(\d{2})(\d{2})([T ])")


def format_utc(dt: datetime) -> str:
    dt = dt.astimezone(UTC)
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        base += f".{dt.microsecond:06d}"
    return base + "Z"


def parse_utc(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(UTC)


def parse_ts(raw) -> tuple[datetime, bool]:
    """Parse ISO timestamp with Z / offset / naive IST. Repair YYYY-MMDD typo."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("timestamp must be a non-empty string")
    text = raw.strip()
    repaired = False
    m = _MALFORMED_DATE_RE.match(text)
    if m:
        # e.g. 2026-1110T... -> 2026-11-10T...
        text = f"{m.group(1)}-{m.group(2)}-{m.group(3)}{m.group(4)}" + text[m.end():]
        repaired = True
    try:
        dt = parse_utc(text)
    except Exception as exc:
        raise ValueError(f"invalid timestamp {raw!r}: {exc}") from exc
    return dt, repaired


def to_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST)


def tariff_for(dt: datetime) -> str:
    dt_ist = dt.astimezone(IST)
    h = dt_ist.hour
    if 6 <= h < 18:
        return "normal"
    if 18 <= h < 22:
        return "peak"
    return "offpeak"


def shift_for(dt: datetime) -> tuple[str, str]:
    """Return (shift_date YYYY-MM-DD, shift_code). C attributed to start day."""
    dt_ist = dt.astimezone(IST)
    h = dt_ist.hour
    d = dt_ist.date()
    if 6 <= h < 14:
        return d.isoformat(), "A"
    if 14 <= h < 22:
        return d.isoformat(), "B"
    if h >= 22:
        return d.isoformat(), "C"
    return (d - timedelta(days=1)).isoformat(), "C"


def shift_window_utc(shift_date: str, shift_code: str) -> tuple[datetime, datetime]:
    d = date.fromisoformat(shift_date)
    def ist(y, m, day, h):
        return datetime(y, m, day, h, 0, 0, tzinfo=IST).astimezone(UTC)
    if shift_code == "A":
        return ist(d.year, d.month, d.day, 6), ist(d.year, d.month, d.day, 14)
    if shift_code == "B":
        return ist(d.year, d.month, d.day, 14), ist(d.year, d.month, d.day, 22)
    if shift_code == "C":
        nxt = d + timedelta(days=1)
        return ist(d.year, d.month, d.day, 22), ist(nxt.year, nxt.month, nxt.day, 6)
    raise ValueError("shift_code must be A, B or C")


def classify(kw: float, machine: dict) -> str:
    if kw < machine["off_kw"]:
        return "off"
    if kw <= machine["idle_max_kw"]:
        return "idle"
    return "cutting"


def load_machines(conn: sqlite3.Connection) -> dict[str, dict]:
    return {row["machine_id"]: dict(row) for row in conn.execute("SELECT * FROM machines")}


def load_assignments(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM meter_assignments ORDER BY meter_id, valid_from_utc").fetchall()
    return [dict(r) for r in rows]


def resolve_assignment(assignments: list[dict], meter_id: str, ts_utc: str) -> dict | None:
    active = None
    for a in assignments:
        if a["meter_id"] != meter_id:
            continue
        if a["valid_from_utc"] <= ts_utc and (a["valid_to_utc"] is None or ts_utc < a["valid_to_utc"]):
            active = a  # later valid_from wins if malformed overlap exists
    return active


def split_interval(start_utc: datetime, end_utc: datetime, p0: float, p1: float,
                   total_kwh: float, machine: dict) -> list[dict]:
    """Split interval at IST boundaries and allocate total_kwh by power integral."""
    start_ist = start_utc.astimezone(IST)
    end_ist = end_utc.astimezone(IST)
    points = [start_utc, end_utc]
    day = start_ist.date() - timedelta(days=1)
    last_day = end_ist.date() + timedelta(days=1)
    while day <= last_day:
        for h in (0, 6, 14, 18, 22):
            b = datetime(day.year, day.month, day.day, h, 0, 0, tzinfo=IST).astimezone(UTC)
            if start_utc < b < end_utc:
                points.append(b)
        day += timedelta(days=1)
    points = sorted(set(points))
    duration = (end_utc - start_utc).total_seconds()
    total_integral = ((p0 + p1) / 2.0) * (duration / 3600.0)
    out = []
    for a, b in zip(points, points[1:]):
        seg_seconds = (b - a).total_seconds()
        if seg_seconds <= 0:
            continue
        f0 = (a - start_utc).total_seconds() / duration
        f1 = (b - start_utc).total_seconds() / duration
        pa = p0 + (p1 - p0) * f0
        pb = p0 + (p1 - p0) * f1
        avg_p = (pa + pb) / 2.0
        seg_integral = avg_p * (seg_seconds / 3600.0)
        if total_integral > 0:
            share = seg_integral / total_integral
        else:
            share = seg_seconds / duration
        seg_kwh = max(0.0, total_kwh * share)
        mid_ist = (a + timedelta(seconds=seg_seconds / 2)).astimezone(IST)
        tariff = tariff_for(mid_ist)
        s_date, s_code = shift_for(mid_ist)
        out.append({
            "ts_start_utc": format_utc(a),
            "ts_end_utc": format_utc(b),
            "shift_date": s_date,
            "shift_code": s_code,
            "tariff": tariff,
            "kwh": seg_kwh,
            "avg_kw": avg_p,
            "state": classify(avg_p, machine),
            "cost": seg_kwh * TARIFF_PRICES[tariff],
        })
    return out


def compute_intervals(conn: sqlite3.Connection) -> list[dict]:
    """Build allocated energy segments from immutable raw readings."""
    machines = load_machines(conn)
    assignments = load_assignments(conn)
    rows = conn.execute(
        "SELECT * FROM raw_telemetry WHERE is_fault=0 ORDER BY meter_id, ts_utc, id"
    ).fetchall()
    by_meter: dict[str, list[dict]] = {}
    for r in rows:
        by_meter.setdefault(r["meter_id"], []).append(dict(r))

    segments: list[dict] = []
    for meter_id, packets in by_meter.items():
        prev = None
        for pkt in packets:
            ts = parse_utc(pkt["ts_utc"])
            a_curr = resolve_assignment(assignments, meter_id, pkt["ts_utc"])
            if a_curr is None or pkt["kw"] is None:
                prev = None
                continue
            ratio = a_curr["ct_ratio"]
            curr = {
                "ts": ts,
                "ts_utc": pkt["ts_utc"],
                "kw": pkt["kw"] * ratio,
                "kwh": pkt["kwh_total"] * ratio if pkt["kwh_total"] is not None else None,
                "machine_id": a_curr["machine_id"],
                "meter_id": meter_id,
            }
            if prev is not None and prev["machine_id"] == curr["machine_id"]:
                dt_seconds = (curr["ts"] - prev["ts"]).total_seconds()
                if dt_seconds > 0:
                    dt_hours = dt_seconds / 3600.0
                    machine = machines[curr["machine_id"]]
                    method = "odometer"
                    delta = None
                    if prev["kwh"] is not None and curr["kwh"] is not None:
                        diff = curr["kwh"] - prev["kwh"]
                        if diff >= 0 and diff <= 3.0 * machine["rated_max_kw"] * dt_hours + 0.01:
                            delta = diff
                        elif diff < 0:
                            method = "reset_integration"
                        else:
                            method = "implausible_integration"
                    else:
                        method = "missing_odometer_integration"
                    if delta is None:
                        delta = max(0.0, ((prev["kw"] + curr["kw"]) / 2.0) * dt_hours)
                    for seg in split_interval(prev["ts"], curr["ts"], prev["kw"], curr["kw"], delta, machine):
                        seg.update({
                            "machine_id": curr["machine_id"],
                            "meter_id": meter_id,
                            "method": method,
                        })
                        segments.append(seg)
            prev = curr
    return segments


def compute_readings(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """Return (valid mapped readings, fault packets mapped to machine if possible)."""
    machines = load_machines(conn)
    assignments = load_assignments(conn)
    valid: list[dict] = []
    faults: list[dict] = []
    for r in conn.execute("SELECT * FROM raw_telemetry ORDER BY ts_utc, id"):
        ts = parse_utc(r["ts_utc"])
        ist = ts.astimezone(IST)
        s_date, s_code = shift_for(ist)
        a = resolve_assignment(assignments, r["meter_id"], r["ts_utc"])
        machine_id = a["machine_id"] if a else None
        if r["is_fault"]:
            faults.append({
                "packet_id": r["packet_id"], "meter_id": r["meter_id"],
                "machine_id": machine_id, "ts_utc": r["ts_utc"],
                "shift_date": s_date, "shift_code": s_code,
            })
        elif a is not None and r["kw"] is not None:
            machine = machines[machine_id]
            kw = r["kw"] * a["ct_ratio"]
            valid.append({
                "packet_id": r["packet_id"], "meter_id": r["meter_id"],
                "machine_id": machine_id, "ts_utc": r["ts_utc"], "kw": kw,
                "state": classify(kw, machine),
                "overload": kw > machine["rated_max_kw"],
                "shift_date": s_date, "shift_code": s_code,
            })
    return valid, faults


def recalc_alerts(conn: sqlite3.Connection) -> None:
    """Recompute deterministic alert episodes from sorted raw data; preserve acks."""
    now = format_utc(datetime.now(UTC))
    machines = load_machines(conn)
    assignments = load_assignments(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM raw_telemetry ORDER BY ts_utc, id")]
    new_alerts: dict[str, dict] = {}

    def add(key, alert_type, machine_id, meter_id, severity, start, end, message, details):
        new_alerts[key] = {
            "alert_key": key, "alert_type": alert_type, "machine_id": machine_id,
            "meter_id": meter_id, "severity": severity, "started_at_utc": start,
            "ended_at_utc": end, "message": message,
            "details_json": json.dumps(details, sort_keys=True),
        }

    # Meter fault episodes: contiguous fault runs per meter in chronological order.
    per_meter_all: dict[str, list[dict]] = {}
    for r in rows:
        per_meter_all.setdefault(r["meter_id"], []).append(r)
    for meter_id, pkts in per_meter_all.items():
        episode = []
        def close_fault_episode(ep):
            if not ep:
                return
            start = ep[0]["ts_utc"]
            end = ep[-1]["ts_utc"]
            add(f"meter_fault:{meter_id}:{start}", "meter_fault", None, meter_id,
                "warning", start, end,
                f"Meter {meter_id}: {len(ep)} fault packet(s) (-999/null); excluded from kWh/peak",
                {"count": len(ep), "packet_ids": [p["packet_id"] for p in ep]})
        for p in pkts:
            if p["is_fault"]:
                episode.append(p)
            else:
                close_fault_episode(episode)
                episode = []
        close_fault_episode(episode)

    # Machine state alerts from valid mapped readings.
    per_machine: dict[str, list[dict]] = {}
    for r in rows:
        if r["is_fault"] or r["kw"] is None:
            continue
        a = resolve_assignment(assignments, r["meter_id"], r["ts_utc"])
        if a is None:
            continue
        machine = machines[a["machine_id"]]
        kw = r["kw"] * a["ct_ratio"]
        rec = {
            "packet_id": r["packet_id"], "meter_id": r["meter_id"],
            "ts_utc": r["ts_utc"], "ts": parse_utc(r["ts_utc"]), "kw": kw,
            "state": classify(kw, machine),
        }
        per_machine.setdefault(a["machine_id"], []).append(rec)

    for machine_id, pkts in per_machine.items():
        machine = machines[machine_id]
        # Sustained overload episodes (>=60s span above rated max).
        episode = []
        def close_overload(ep):
            if not ep:
                return
            span = (ep[-1]["ts"] - ep[0]["ts"]).total_seconds()
            if span >= OVERLOAD_DEBOUNCE_SECONDS:
                start = ep[0]["ts_utc"]
                add(f"overload:{machine_id}:{start}", "overload", machine_id,
                    ep[0]["meter_id"], "critical", start, ep[-1]["ts_utc"],
                    f"{machine_id}: sustained overload {max(p['kw'] for p in ep):.2f} kW "
                    f"(rated {machine['rated_max_kw']} kW) for {int(span)}s",
                    {"duration_seconds": span, "peak_kw": max(p["kw"] for p in ep),
                     "packet_ids": [p["packet_id"] for p in ep]})
        for p in pkts:
            if p["kw"] > machine["rated_max_kw"]:
                episode.append(p)
            else:
                close_overload(episode)
                episode = []
        close_overload(episode)

        # Idle > 15 min episodes.
        i = 0
        while i < len(pkts):
            if pkts[i]["state"] != "idle":
                i += 1
                continue
            j = i
            while j + 1 < len(pkts) and pkts[j + 1]["state"] == "idle":
                j += 1
            start_pkt = pkts[i]
            if j + 1 < len(pkts):
                end_dt = pkts[j + 1]["ts"]
                end_utc = pkts[j + 1]["ts_utc"]
            else:
                end_dt = pkts[j]["ts"]
                end_utc = pkts[j]["ts_utc"]
            span = (end_dt - start_pkt["ts"]).total_seconds()
            if span > IDLE_ALERT_SECONDS:
                start = start_pkt["ts_utc"]
                add(f"idle_excess:{machine_id}:{start}", "idle_excess", machine_id,
                    start_pkt["meter_id"], "warning", start, end_utc,
                    f"{machine_id}: idle for {int(span // 60)} min (spindle/coolant left on?)",
                    {"duration_seconds": span, "packet_count": j - i + 1})
            i = j + 1

        # Cutting -> Off transition heuristic.
        for a, b in zip(pkts, pkts[1:]):
            if a["state"] == "cutting" and b["state"] == "off":
                start = b["ts_utc"]
                add(f"trip_suspected:{machine_id}:{start}", "trip_suspected", machine_id,
                    b["meter_id"], "warning", start, start,
                    f"{machine_id}: possible trip/stop (Cutting {a['kw']:.2f} kW -> Off {b['kw']:.2f} kW)",
                    {"previous_kw": a["kw"], "kw": b["kw"],
                     "previous_packet": a["packet_id"], "packet": b["packet_id"]})

    existing = {r["alert_key"]: dict(r) for r in conn.execute("SELECT * FROM alerts")}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for key, al in new_alerts.items():
            old = existing.get(key)
            if old:
                conn.execute(
                    "UPDATE alerts SET alert_type=?, machine_id=?, meter_id=?, severity=?,"
                    " started_at_utc=?, ended_at_utc=?, message=?, details_json=? WHERE alert_key=?",
                    (al["alert_type"], al["machine_id"], al["meter_id"], al["severity"],
                     al["started_at_utc"], al["ended_at_utc"], al["message"], al["details_json"], key),
                )
            else:
                conn.execute(
                    "INSERT INTO alerts(alert_key, alert_type, machine_id, meter_id, severity,"
                    " started_at_utc, ended_at_utc, message, details_json, created_at, status)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,'open')",
                    (key, al["alert_type"], al["machine_id"], al["meter_id"], al["severity"],
                     al["started_at_utc"], al["ended_at_utc"], al["message"], al["details_json"], now),
                )
        for key, old in existing.items():
            if key not in new_alerts and not old["ack_by"]:
                conn.execute("DELETE FROM alerts WHERE alert_key=?", (key,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def ingest_packets(conn: sqlite3.Connection, payload) -> dict:
    """Validate, dedupe and append packets. Returns counts."""
    if isinstance(payload, dict):
        packets = [payload]
    elif isinstance(payload, list):
        packets = payload
    else:
        raise ValueError("payload must be a JSON object or array of objects")
    counts = {"received": len(packets), "accepted": 0, "duplicates": 0,
              "conflicts": 0, "faults": 0, "invalid": 0, "errors": []}
    now = format_utc(datetime.now(UTC))
    conn.execute("BEGIN IMMEDIATE")
    try:
        for idx, pkt in enumerate(packets):
            if not isinstance(pkt, dict):
                counts["invalid"] += 1
                counts["errors"].append(f"item {idx}: not an object")
                continue
            packet_id = pkt.get("packet_id")
            meter_id = pkt.get("meter_id")
            ts_raw = pkt.get("ts")
            if not isinstance(packet_id, str) or not packet_id.strip():
                counts["invalid"] += 1
                counts["errors"].append(f"item {idx}: missing packet_id")
                continue
            if not isinstance(meter_id, str) or not meter_id.strip():
                counts["invalid"] += 1
                counts["errors"].append(f"{packet_id}: missing meter_id")
                continue
            try:
                ts_dt, repaired = parse_ts(ts_raw)
            except ValueError as exc:
                counts["invalid"] += 1
                counts["errors"].append(f"{packet_id}: {exc}")
                continue
            kw = pkt.get("kw")
            kwh = pkt.get("kwh_total")
            if kw is not None and (isinstance(kw, bool) or not isinstance(kw, (int, float))):
                counts["invalid"] += 1
                counts["errors"].append(f"{packet_id}: kw must be number or null")
                continue
            if kwh is not None and (isinstance(kwh, bool) or not isinstance(kwh, (int, float))):
                counts["invalid"] += 1
                counts["errors"].append(f"{packet_id}: kwh_total must be number or null")
                continue
            fault_reasons = []
            if kw is None:
                fault_reasons.append("kw_null")
            elif kw == -999:
                fault_reasons.append("kw_-999")
            if kwh is None:
                fault_reasons.append("kwh_total_null")
            is_fault = 1 if fault_reasons else 0
            ts_utc = format_utc(ts_dt)
            existing = conn.execute(
                "SELECT * FROM raw_telemetry WHERE packet_id=?", (packet_id,)
            ).fetchone()
            if existing:
                same = (
                    existing["meter_id"] == meter_id
                    and existing["ts_raw"] == ts_raw
                    and _num_eq(existing["kw"], kw)
                    and _num_eq(existing["kwh_total"], kwh)
                )
                if same:
                    counts["duplicates"] += 1
                else:
                    counts["conflicts"] += 1
                    counts["errors"].append(f"{packet_id}: duplicate id with different payload")
                continue
            conn.execute(
                "INSERT INTO raw_telemetry(packet_id, meter_id, ts_utc, ts_raw, kw, kwh_total,"
                " is_fault, fault_reason, ts_repaired, received_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (packet_id, meter_id, ts_utc, ts_raw, kw, kwh, is_fault,
                 ",".join(fault_reasons) if fault_reasons else None,
                 1 if repaired else 0, now),
            )
            counts["accepted"] += 1
            if is_fault:
                counts["faults"] += 1
        conn.execute(
            "INSERT INTO ingest_log(received_at, packet_count, accepted, duplicates, conflicts,"
            " faults, invalid, details_json) VALUES (?,?,?,?,?,?,?,?)",
            (now, counts["received"], counts["accepted"], counts["duplicates"],
             counts["conflicts"], counts["faults"], counts["invalid"],
             json.dumps(counts["errors"][:50])),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    if counts["accepted"] > 0:
        recalc_alerts(conn)
    return counts


def _num_eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return float(a) == float(b)


def _empty_machine_metrics(machine: dict) -> dict:
    return {
        "machine_id": machine["machine_id"],
        "cell": machine["cell"],
        "machine_type": machine["machine_type"],
        "rated_max_kw": machine["rated_max_kw"],
        "raw_kwh": 0.0,
        "raw_cost": 0.0,
        "adjustment_kwh": 0.0,
        "adjustment_cost": 0.0,
        "total_kwh": 0.0,
        "total_cost": 0.0,
        "idle_kwh": 0.0,
        "idle_cost": 0.0,
        "peak_kw": 0.0,
        "fault_count": 0,
        "tariffs": {t: {"kwh": 0.0, "cost": 0.0} for t in TARIFF_PRICES},
    }


def build_report(conn: sqlite3.Connection, buckets: list[tuple[str, str]]) -> dict:
    """Aggregate raw-derived segments/readings/faults + corrections for buckets."""
    machines = load_machines(conn)
    bucket_keys = set(buckets)
    data = {}
    for key in buckets:
        data[key] = {
            "shift_date": key[0], "shift_code": key[1],
            "machines": {mid: _empty_machine_metrics(m) for mid, m in machines.items()},
            "faults_by_meter": {},
            "corrections": [],
        }

    for seg in compute_intervals(conn):
        key = (seg["shift_date"], seg["shift_code"])
        if key not in bucket_keys:
            continue
        m = data[key]["machines"][seg["machine_id"]]
        kwh = seg["kwh"]
        cost = seg["cost"]
        m["raw_kwh"] += kwh
        m["raw_cost"] += cost
        m["tariffs"][seg["tariff"]]["kwh"] += kwh
        m["tariffs"][seg["tariff"]]["cost"] += cost
        if seg["state"] == "idle":
            m["idle_kwh"] += kwh
            m["idle_cost"] += cost

    valid, faults = compute_readings(conn)
    for r in valid:
        key = (r["shift_date"], r["shift_code"])
        if key not in bucket_keys:
            continue
        m = data[key]["machines"][r["machine_id"]]
        if r["kw"] > m["peak_kw"]:
            m["peak_kw"] = r["kw"]

    for f in faults:
        key = (f["shift_date"], f["shift_code"])
        if key not in bucket_keys:
            continue
        meter = f["meter_id"]
        data[key]["faults_by_meter"][meter] = data[key]["faults_by_meter"].get(meter, 0) + 1
        if f["machine_id"]:
            data[key]["machines"][f["machine_id"]]["fault_count"] += 1

    for row in conn.execute("SELECT * FROM corrections ORDER BY id"):
        c = dict(row)
        key = (c["shift_date"], c["shift_code"])
        if key not in bucket_keys:
            continue
        data[key]["corrections"].append(c)
        if c["machine_id"] in data[key]["machines"]:
            m = data[key]["machines"][c["machine_id"]]
            m["adjustment_kwh"] += c["delta_kwh"]
            m["adjustment_cost"] += c["delta_cost"]

    for key in buckets:
        d = data[key]
        for m in d["machines"].values():
            m["total_kwh"] = m["raw_kwh"] + m["adjustment_kwh"]
            m["total_cost"] = m["raw_cost"] + m["adjustment_cost"]

    def summarize(d: dict) -> dict:
        ms = list(d["machines"].values())
        tariffs = {t: {"kwh": 0.0, "cost": 0.0} for t in TARIFF_PRICES}
        for m in ms:
            for t in TARIFF_PRICES:
                tariffs[t]["kwh"] += m["tariffs"][t]["kwh"]
                tariffs[t]["cost"] += m["tariffs"][t]["cost"]
        total_faults = sum(d["faults_by_meter"].values())
        return {
            "raw_kwh": sum(m["raw_kwh"] for m in ms),
            "raw_cost": sum(m["raw_cost"] for m in ms),
            "adjustment_kwh": sum(m["adjustment_kwh"] for m in ms),
            "adjustment_cost": sum(m["adjustment_cost"] for m in ms),
            "total_kwh": sum(m["total_kwh"] for m in ms),
            "total_cost": sum(m["total_cost"] for m in ms),
            "idle_kwh": sum(m["idle_kwh"] for m in ms),
            "idle_cost": sum(m["idle_cost"] for m in ms),
            "peak_kw": max((m["peak_kw"] for m in ms), default=0.0),
            "fault_count": total_faults,
            "tariffs": tariffs,
        }

    def cells_of(d: dict) -> dict:
        cells: dict[str, dict] = {}
        for m in d["machines"].values():
            c = cells.setdefault(m["cell"], {
                "cell": m["cell"], "total_kwh": 0.0, "total_cost": 0.0,
                "idle_kwh": 0.0, "idle_cost": 0.0, "peak_kw": 0.0,
                "fault_count": 0, "machines": [],
            })
            c["total_kwh"] += m["total_kwh"]
            c["total_cost"] += m["total_cost"]
            c["idle_kwh"] += m["idle_kwh"]
            c["idle_cost"] += m["idle_cost"]
            c["peak_kw"] = max(c["peak_kw"], m["peak_kw"])
            c["fault_count"] += m["fault_count"]
            c["machines"].append(m["machine_id"])
        return cells

    def top3(d: dict) -> list[dict]:
        ranked = sorted(
            d["machines"].values(),
            key=lambda m: (-m["idle_cost"], -m["idle_kwh"], -m["total_kwh"], m["machine_id"]),
        )
        return [
            {"rank": i + 1, "machine_id": m["machine_id"], "cell": m["cell"],
             "idle_kwh": m["idle_kwh"], "idle_cost": m["idle_cost"],
             "total_kwh": m["total_kwh"], "total_cost": m["total_cost"]}
            for i, m in enumerate(ranked[:3])
        ]

    result = {
        "buckets": {},
        "summary": {},
        "cells": {},
        "machines": [],
        "top3": [],
        "corrections": [],
    }
    # Per-bucket details
    per_bucket = {}
    combined_machines = {mid: _empty_machine_metrics(m) for mid, m in machines.items()}
    combined_faults: dict[str, int] = {}
    combined_corrections = []
    for key in buckets:
        d = data[key]
        s = summarize(d)
        per_bucket[f"{key[0]}:{key[1]}"] = {
            "shift_date": key[0], "shift_code": key[1],
            "shift_window_utc": [format_utc(shift_window_utc(*key)[0]),
                                 format_utc(shift_window_utc(*key)[1])],
            "summary": s,
            "cells": cells_of(d),
            "top3": top3(d),
            "faults_by_meter": d["faults_by_meter"],
        }
        for mid, m in d["machines"].items():
            cm = combined_machines[mid]
            for f in ("raw_kwh", "raw_cost", "adjustment_kwh", "adjustment_cost",
                      "idle_kwh", "idle_cost"):
                cm[f] += m[f]
            cm["peak_kw"] = max(cm["peak_kw"], m["peak_kw"])
            cm["fault_count"] += m["fault_count"]
            for t in TARIFF_PRICES:
                cm["tariffs"][t]["kwh"] += m["tariffs"][t]["kwh"]
                cm["tariffs"][t]["cost"] += m["tariffs"][t]["cost"]
        for meter, cnt in d["faults_by_meter"].items():
            combined_faults[meter] = combined_faults.get(meter, 0) + cnt
        combined_corrections.extend(d["corrections"])

    for cm in combined_machines.values():
        cm["total_kwh"] = cm["raw_kwh"] + cm["adjustment_kwh"]
        cm["total_cost"] = cm["raw_cost"] + cm["adjustment_cost"]
    combined_data = {"machines": combined_machines, "faults_by_meter": combined_faults}
    result["buckets"] = per_bucket
    result["summary"] = summarize(combined_data)
    result["cells"] = cells_of(combined_data)
    result["machines"] = sorted(combined_machines.values(), key=lambda m: m["machine_id"])
    result["top3"] = top3(combined_data)
    result["corrections"] = combined_corrections

    # For single-bucket reports, flatten top-level convenience fields.
    if len(buckets) == 1:
        first = per_bucket[f"{buckets[0][0]}:{buckets[0][1]}"]
        result.update({
            "shift_date": buckets[0][0], "shift_code": buckets[0][1],
            "shift_window_utc": first["shift_window_utc"],
            "faults_by_meter": first["faults_by_meter"],
        })
    return result


def overview(conn: sqlite3.Connection) -> dict:
    machines = load_machines(conn)
    valid, faults = compute_readings(conn)
    latest: dict[str, dict] = {}
    for r in valid:
        cur = latest.get(r["machine_id"])
        if cur is None or (r["ts_utc"], r["packet_id"]) > (cur["ts_utc"], cur["packet_id"]):
            latest[r["machine_id"]] = r
    open_counts = {r["machine_id"]: r["cnt"] for r in conn.execute(
        "SELECT machine_id, COUNT(*) AS cnt FROM alerts WHERE status='open' GROUP BY machine_id"
    )}
    fault_counts = {r["machine_id"]: r["cnt"] for r in conn.execute(
        "SELECT machine_id, COUNT(*) AS cnt FROM alerts WHERE alert_type='meter_fault' GROUP BY machine_id"
    )}
    cards = []
    for mid in sorted(machines):
        m = machines[mid]
        lr = latest.get(mid)
        cards.append({
            "machine_id": mid, "cell": m["cell"], "machine_type": m["machine_type"],
            "rated_max_kw": m["rated_max_kw"], "off_kw": m["off_kw"],
            "idle_max_kw": m["idle_max_kw"],
            "state": lr["state"] if lr else "unknown",
            "kw": lr["kw"] if lr else None,
            "overload": lr["overload"] if lr else False,
            "last_ts_utc": lr["ts_utc"] if lr else None,
            "last_meter_id": lr["meter_id"] if lr else None,
            "open_alerts": open_counts.get(mid, 0),
            "meter_fault_alerts": fault_counts.get(mid, 0),
        })
    return {"machines": cards, "generated_at": format_utc(datetime.now(UTC))}
