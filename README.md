# 16616291-Shivam-S-Power_Monitor

**Q4 — The CNC Power & Energy Monitor (Unit-2)**

A LAN-only, single-box system that ingests noisy clamp-on meter JSON over HTTP, keeps
raw telemetry immutable, classifies CNC machine states, raises anti-storm alerts with
RCA acknowledgement, and reports per-shift / per-cell energy, Time-of-Day cost, idle
waste and top-3 energy-wasting machines. Built with **Python 3 standard library +
SQLite + vanilla JS** — no external packages, no cloud services, no Docker required.

## Requirements

- Python **3.10+** (tested on Python 3.14) with the bundled `sqlite3` module.
- Nothing else. No `pip install` needed.

## Exact steps to run

```bash
# 1. From the repository root
python3 app.py
```

The app creates `data/power_monitor.db` automatically, seeds the 12 machines, 5 users
and the default meter assignments, and listens on **http://localhost:8080**
(host `0.0.0.0`, port `8080`; override with `PORT=8080 HOST=0.0.0.0` if needed).

```bash
# 2. In a second terminal, load the messy sample gateway feed (duplicates, spike,
#    fault, meter swap/reset, UTC out-of-order, ToD boundary crossing)
curl -s -X POST http://localhost:8080/api/ingest \
  -H 'Content-Type: application/json' \
  --data @sample_feed.json
```

Expected ingest response: `accepted: 11, duplicates: 1, faults: 1, invalid: 0`.
Then open **http://localhost:8080** in a browser and sign in with a PIN:

| User | PIN | Role | Dashboard tabs | Can do |
|---|---|---|---|---|
| Kavitha | `4444` | manager | Shift Report, Weekly Top 3 | read-only reports |
| Ramesh / Anitha | `1111` / `2222` | supervisor | Live & Alerts, Shift Report, Weekly Top 3 | acknowledge alerts + save RCA |
| Meenakshi | `3333` | maintenance | Live & Alerts, Shift Report, Weekly Top 3, Ledger & Meters | + corrections, meter mappings |
| Prakash | `5555` | it_admin | all 4 tabs | full admin |

> The sample data is dated **2026-11-10**. In the Shift Report tab choose
> `2026-11-10`; Shift A totals **3.52 kWh** (M01 + M06), Shift B totals **2.83 kWh**
> for M09 split Normal→Peak at 18:00, and there is **1 fault packet** (PKT-010) with
> **zero overload alerts** for the 8-second PKT-004 spike. The alert feed shows one
> grouped `meter_fault` alert for EM-05A; acknowledge it with an RCA note.

### Reset to a clean database

```bash
# Stop the server first (Ctrl+C), then:
rm -rf data/
python3 app.py
```

### Run the test suite

```bash
python3 -m unittest discover -s tests -v
```

19 tests cover deduplication, duplicate conflicts, append-only triggers, faults,
malformed timestamp repair, meter swap mapping, odometer reset recovery, out-of-order
packets, tariff/shift boundary allocation (17:50–18:10 and 21:50–22:10), 8-second
spike suppression, sustained overload, idle >15 min, RCA persistence, corrections,
and the HTTP API/auth/role flow.

## What is implemented

- **Messy ingest:** accepts one packet object or a JSON array at `POST /api/ingest`;
  parses `Z`/`+05:30`/naive-IST timestamps and repairs the `YYYY-MMDD` typo while
  keeping raw timestamps; deduplicates by `packet_id`; rejects same-ID conflicts without
  modifying raw rows; tags and stores `-999`/null faults for fault counts while
  excluding them from kWh/peak reports.
- **Strict immutability:** `raw_telemetry` and `corrections` are append-only; SQLite
  triggers abort UPDATE/DELETE. Manual corrections sit in a separate ledger with
  `created_by` and `reason` and fold into reports as labelled adjustments.
- **Time-bounded meter identity:** `meter_assignments` maps `meter_id -> machine_id`
  over `[valid_from, valid_to)` with a `ct_ratio`. Seeded so M05 uses EM-05A before
  `2026-11-10T10:00+05:30` and EM-05B from that instant. Out-of-order packets are
  sorted by canonical timestamp and late arrivals recompute derived results.
- **Trustworthy energy:** per-meter consecutive valid readings use odometer deltas;
  negative/reset or implausible deltas fall back to trapezoidal kW integration. Every
  interval is split at IST shift/tariff boundaries (06:00, 14:00, 18:00, 22:00) and
  the measured kWh is allocated proportionally to interpolated power integral, so
  crossing intervals conserve total kWh and price each portion correctly.
- **States & alerts:** Off / Idle / Cutting from each machine's profile. Overload
  alerts require > rated max spanning **≥60 seconds** (one alert per episode, killing
  the 8-second startup-surge alert storm). Idle >15 min creates one alert per episode;
  meter faults group into one alert per contiguous fault run; Cutting→Off emits an
  advisory `trip_suspected` alert. Alerts are keyed deterministically and acknowledgements
  with RCA notes survive recomputation.
- **Reports:** per-shift and per-cell total kWh, ToD tariff split (Normal ₹8.00,
  Peak ₹10.50, Off-Peak ₹6.00), idle-waste kWh and ₹, peak valid kW, fault counts,
  top-3 energy-wasting machines ranked by idle cost (also show total kWh/cost), and
  7-day weekly report with per-shift breakdown and weekly top-3. Shift C after midnight
  is attributed to the previous day's C shift.
- **Dashboard:** login, live 12-machine tiles, alert feed with acknowledge + RCA form,
  shift report, weekly top-3, corrections ledger and meter-mapping panels.

## HTTP API quick reference

Public: `GET /api/health`, `POST /api/login {pin}`, `POST /api/ingest` (single object
or array), `POST /api/logout`.

Authenticated (`Authorization: Bearer <token>`):

| Method & path | Purpose |
|---|---|
| `GET /api/me` | current user |
| `GET /api/overview` | machine tiles with latest state/kW/meter and open alert count |
| `GET /api/alerts?status=open\|all` | alert list with details and RCA |
| `POST /api/alerts/{id}/ack` `{rca_note}` | supervisor/maintenance/admin acknowledgement |
| `GET /api/reports/shift?date=YYYY-MM-DD&shift=A\|B\|C` | shift summary, cells, machines, tariffs, top-3, faults, corrections |
| `GET /api/reports/week?start=YYYY-MM-DD` | 7-day report: 21 shift buckets + weekly totals/top-3 |
| `GET/POST /api/meter-assignments` | list/add time-bounded machine↔meter mappings (maintenance/admin) |
| `GET/POST /api/corrections` | list/add manual adjustment ledger (maintenance/admin) |
| `GET /api/ingest/stats` | recent ingest batch counters |

Example:

```bash
TOKEN=$(curl -s -X POST http://localhost:8080/api/login \
  -H 'Content-Type: application/json' -d '{"pin":"4444"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s "http://localhost:8080/api/reports/shift?date=2026-11-10&shift=A" \
  -H "Authorization: Bearer $TOKEN"
```

## Project layout

```
app.py                      HTTP server + routing + auth/roles (stdlib)
power_monitor/db.py         SQLite schema, triggers, seeds, PIN hashing
power_monitor/domain.py     parsing, mapping, energy allocation, alerts, reports
static/                     dashboard (index.html, app.js, style.css)
sample_feed.json            cleaned copy of the brief's messy gateway feed
tests/                      unittest domain + HTTP API integration tests
DESIGN.md                   data model, pipeline, alerting, API, trade-offs
ASSUMPTIONS.md              numbered assumptions and edge-case conventions
DECISIONS.md                summary + ADRs + where the AI was wrong
PROMPTS.md                  chronological raw prompt log
APPROACH.md                 candidate's own-words write-up (write this yourself!)
```

## Security / secrets

- No API keys or secrets are required or stored by this application. Never commit
  `.env` or credentials (`.env` and local DB files are listed in `.gitignore`).
- PINs are stored as salted PBKDF2 hashes in local SQLite, not as plaintext source data.
- Gateway ingest is intentionally unauthenticated for the LAN-only brief; the UI and
  report API require a logged-in session. This is not internet-facing.

See `DESIGN.md` for design rationale, `ASSUMPTIONS.md` for edge-case conventions and
`DECISIONS.md` for ADRs and trade-offs.
