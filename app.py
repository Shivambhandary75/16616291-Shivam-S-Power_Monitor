#!/usr/bin/env python3
"""CNC Power & Energy Monitor — zero-dependency HTTP server (stdlib only)."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from power_monitor import domain
from power_monitor.db import connect, init_db, verify_pin

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

ACK_ROLES = {"supervisor", "maintenance", "it_admin"}
ADMIN_ROLES = {"maintenance", "it_admin"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server_version = "CNCPowerMonitor/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------- helpers ----------
    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj):
        self._send(status, json.dumps(obj, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 5_000_000:
            raise ApiError(413, "payload too large")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ApiError(400, f"invalid JSON body: {exc}")

    def _bearer_token(self):
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    def _user(self, conn: sqlite3.Connection, required=True):
        token = self._bearer_token()
        if not token:
            if required:
                raise ApiError(401, "authentication required")
            return None, None
        row = conn.execute(
            "SELECT u.user_id, u.name, u.role FROM sessions s JOIN users u ON u.user_id=s.user_id"
            " WHERE s.token=?", (token,)
        ).fetchone()
        if not row:
            if required:
                raise ApiError(401, "invalid or expired session")
            return None, None
        return dict(row), token

    def _serve_static(self, path: str):
        if path in ("/", "/index.html"):
            rel = "index.html"
        elif path.startswith("/static/"):
            rel = path[len("/static/"):]
        else:
            raise ApiError(404, "not found")
        full = os.path.abspath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.abspath(STATIC_DIR) + os.sep) and full != os.path.join(os.path.abspath(STATIC_DIR), "index.html"):
            raise ApiError(403, "forbidden")
        if not os.path.isfile(full):
            raise ApiError(404, "not found")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype)

    def _dispatch(self, method: str):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        q = lambda k, default=None: (qs.get(k) or [default])[0]
        try:
            if method == "GET" and not path.startswith("/api/"):
                return self._serve_static(path)

            conn = connect()
            try:
                return self._route(method, path, q, conn)
            finally:
                conn.close()
        except ApiError as exc:
            self._json(exc.status, {"error": exc.message})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except sqlite3.IntegrityError as exc:
            self._json(409, {"error": f"database constraint: {exc}"})
        except Exception as exc:  # pragma: no cover - safety net
            self.log_message("unhandled error: %r", exc)
            self._json(500, {"error": "internal server error"})

    def _route(self, method: str, path: str, q, conn: sqlite3.Connection):
        # Public endpoints
        if method == "GET" and path == "/api/health":
            return self._json(200, {"status": "ok", "service": "cnc-power-monitor"})
        if method == "POST" and path == "/api/login":
            return self._login(conn)
        if method == "POST" and path == "/api/ingest":
            body = self._read_json()
            counts = domain.ingest_packets(conn, body)
            return self._json(200, counts)
        if method == "GET" and path == "/api/ingest/stats":
            self._user(conn)
            logs = [dict(r) for r in conn.execute(
                "SELECT * FROM ingest_log ORDER BY id DESC LIMIT 20")]
            return self._json(200, {"batches": logs})
        if method == "POST" and path == "/api/logout":
            user, token = self._user(conn, required=False)
            if token:
                conn.execute("DELETE FROM sessions WHERE token=?", (token,))
            return self._json(200, {"ok": True})
        if method == "GET" and path == "/api/me":
            user, _ = self._user(conn)
            return self._json(200, {"user": user})

        # Everything below needs authentication
        user, _ = self._user(conn)

        if method == "GET" and path == "/api/overview":
            return self._json(200, domain.overview(conn))

        if method == "GET" and path == "/api/alerts":
            status = q("status", "open")
            if status == "all":
                rows = conn.execute(
                    "SELECT a.*, u.name AS ack_by_name FROM alerts a"
                    " LEFT JOIN users u ON u.user_id=a.ack_by"
                    " ORDER BY a.started_at_utc DESC, a.id DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT a.*, u.name AS ack_by_name FROM alerts a"
                    " LEFT JOIN users u ON u.user_id=a.ack_by"
                    " WHERE a.status=? ORDER BY a.started_at_utc DESC, a.id DESC", (status,)).fetchall()
            alerts = []
            for r in rows:
                d = dict(r)
                try:
                    d["details"] = json.loads(d.pop("details_json") or "{}")
                except Exception:
                    d["details"] = {}
                alerts.append(d)
            return self._json(200, {"alerts": alerts, "count": len(alerts)})

        m = re.match(r"^/api/alerts/(\d+)/ack$", path)
        if method == "POST" and m:
            if user["role"] not in ACK_ROLES:
                raise ApiError(403, "role not permitted to acknowledge alerts")
            alert_id = int(m.group(1))
            body = self._read_json()
            note = (body.get("rca_note") or "").strip()
            if not note:
                raise ApiError(400, "rca_note is required to acknowledge an alert")
            row = conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
            if not row:
                raise ApiError(404, "alert not found")
            if row["ack_by"]:
                raise ApiError(409, "alert already acknowledged")
            now = domain.format_utc(datetime.now(timezone.utc))
            conn.execute(
                "UPDATE alerts SET ack_by=?, ack_at=?, rca_note=?, status='acknowledged' WHERE id=?",
                (user["user_id"], now, note, alert_id),
            )
            updated = dict(conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone())
            updated["details"] = json.loads(updated.pop("details_json") or "{}")
            return self._json(200, {"alert": updated})

        if method == "GET" and path == "/api/reports/shift":
            d = q("date")
            shift = (q("shift") or "").upper()
            if not d:
                raise ApiError(400, "date=YYYY-MM-DD is required")
            try:
                date.fromisoformat(d)
            except ValueError:
                raise ApiError(400, "invalid date (expected YYYY-MM-DD)")
            if shift not in domain.SHIFTS:
                raise ApiError(400, "shift must be A, B or C")
            report = domain.build_report(conn, [(d, shift)])
            report["generated_at"] = domain.format_utc(datetime.now(timezone.utc))
            return self._json(200, report)

        if method == "GET" and path == "/api/reports/week":
            start = q("start")
            if not start:
                raise ApiError(400, "start=YYYY-MM-DD is required")
            try:
                start_d = date.fromisoformat(start)
            except ValueError:
                raise ApiError(400, "invalid start date (expected YYYY-MM-DD)")
            buckets = []
            for i in range(7):
                d = (start_d + timedelta(days=i)).isoformat()
                for code in domain.SHIFTS:
                    buckets.append((d, code))
            report = domain.build_report(conn, buckets)
            report["start_date"] = start
            report["end_date"] = (start_d + timedelta(days=6)).isoformat()
            report["generated_at"] = domain.format_utc(datetime.now(timezone.utc))
            return self._json(200, report)

        if method == "GET" and path == "/api/meter-assignments":
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM meter_assignments ORDER BY meter_id, valid_from_utc")]
            return self._json(200, {"assignments": rows})

        if method == "POST" and path == "/api/meter-assignments":
            if user["role"] not in ADMIN_ROLES:
                raise ApiError(403, "role not permitted to modify meter assignments")
            return self._create_assignment(conn, user)

        if method == "GET" and path == "/api/corrections":
            rows = [dict(r) for r in conn.execute(
                "SELECT c.*, u.name AS created_by_name FROM corrections c"
                " LEFT JOIN users u ON u.user_id=c.created_by ORDER BY c.id DESC")]
            return self._json(200, {"corrections": rows})

        if method == "POST" and path == "/api/corrections":
            if user["role"] not in ADMIN_ROLES:
                raise ApiError(403, "role not permitted to add corrections")
            return self._create_correction(conn, user)

        raise ApiError(404, "not found")

    def _login(self, conn):
        body = self._read_json()
        pin = str(body.get("pin") or "").strip()
        if not pin:
            raise ApiError(400, "pin is required")
        users = conn.execute("SELECT * FROM users").fetchall()
        matched = None
        for u in users:
            if verify_pin(pin, u["pin_hash"], u["pin_salt"]):
                matched = u
                break
        if not matched:
            raise ApiError(401, "invalid pin")
        token = secrets.token_urlsafe(24)
        now = domain.format_utc(datetime.now(timezone.utc))
        conn.execute("INSERT INTO sessions(token, user_id, created_at) VALUES (?,?,?)",
                     (token, matched["user_id"], now))
        return self._json(200, {
            "token": token,
            "user": {"user_id": matched["user_id"], "name": matched["name"], "role": matched["role"]},
        })

    def _create_assignment(self, conn, user):
        body = self._read_json()
        meter_id = str(body.get("meter_id") or "").strip()
        machine_id = str(body.get("machine_id") or "").strip()
        if not meter_id or not machine_id:
            raise ApiError(400, "meter_id and machine_id are required")
        if not conn.execute("SELECT 1 FROM machines WHERE machine_id=?", (machine_id,)).fetchone():
            raise ApiError(400, f"unknown machine_id {machine_id}")
        try:
            valid_from = domain.parse_ts(body.get("valid_from"))[0]
            valid_to = domain.parse_ts(body["valid_to"])[0] if body.get("valid_to") else None
        except Exception as exc:
            raise ApiError(400, f"invalid valid_from/valid_to: {exc}")
        if valid_to is not None and valid_to <= valid_from:
            raise ApiError(400, "valid_to must be after valid_from")
        try:
            ct_ratio = float(body.get("ct_ratio", 1.0))
        except (TypeError, ValueError):
            raise ApiError(400, "ct_ratio must be a number > 0")
        if ct_ratio <= 0:
            raise ApiError(400, "ct_ratio must be > 0")
        note = (body.get("note") or "").strip() or None
        vf = domain.format_utc(valid_from)
        vt = domain.format_utc(valid_to) if valid_to else None
        existing = conn.execute(
            "SELECT * FROM meter_assignments WHERE meter_id=? OR machine_id=?",
            (meter_id, machine_id)).fetchall()
        for ex in existing:
            ex_from = ex["valid_from_utc"]
            ex_to = ex["valid_to_utc"]
            overlaps = (ex_to is None or vf < ex_to) and (vt is None or ex_from < vt)
            if overlaps:
                raise ApiError(409, f"overlapping assignment for {ex['meter_id']} / {ex['machine_id']}")
        now = domain.format_utc(datetime.now(timezone.utc))
        cur = conn.execute(
            "INSERT INTO meter_assignments(meter_id, machine_id, valid_from_utc, valid_to_utc,"
            " ct_ratio, note, created_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (meter_id, machine_id, vf, vt, ct_ratio, note, user["user_id"], now),
        )
        domain.recalc_alerts(conn)
        row = dict(conn.execute("SELECT * FROM meter_assignments WHERE id=?", (cur.lastrowid,)).fetchone())
        return self._json(201, {"assignment": row})

    def _create_correction(self, conn, user):
        body = self._read_json()
        machine_id = str(body.get("machine_id") or "").strip()
        shift_date = str(body.get("shift_date") or "").strip()
        shift_code = str(body.get("shift_code") or "").strip().upper()
        reason = str(body.get("reason") or "").strip()
        if not machine_id or not conn.execute(
                "SELECT 1 FROM machines WHERE machine_id=?", (machine_id,)).fetchone():
            raise ApiError(400, "valid machine_id is required")
        try:
            date.fromisoformat(shift_date)
        except ValueError:
            raise ApiError(400, "shift_date must be YYYY-MM-DD")
        if shift_code not in domain.SHIFTS:
            raise ApiError(400, "shift_code must be A, B or C")
        if not reason:
            raise ApiError(400, "reason is required")
        try:
            delta_kwh = float(body.get("delta_kwh", 0))
            delta_cost = float(body.get("delta_cost", 0))
        except (TypeError, ValueError):
            raise ApiError(400, "delta_kwh and delta_cost must be numbers")
        now = domain.format_utc(datetime.now(timezone.utc))
        cur = conn.execute(
            "INSERT INTO corrections(machine_id, shift_date, shift_code, delta_kwh, delta_cost,"
            " reason, created_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (machine_id, shift_date, shift_code, delta_kwh, delta_cost, reason,
             user["user_id"], now),
        )
        row = dict(conn.execute("SELECT * FROM corrections WHERE id=?", (cur.lastrowid,)).fetchone())
        return self._json(201, {"correction": row})

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def main(argv=None):
    parser = argparse.ArgumentParser(description="CNC Power & Energy Monitor")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args(argv)
    conn = connect()
    try:
        init_db(conn)
    finally:
        conn.close()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"CNC Power Monitor running at http://localhost:{args.port} (LAN {args.host}:{args.port})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
