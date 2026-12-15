# DESIGN — CNC Power & Energy Monitor (Unit-2)

## 1. Goal & scope (90-minute vertical slice)

A LAN-only, single-box system that accepts messy meter JSON over HTTP, keeps raw
telemetry immutable, turns it into trustworthy machine states/alerts, and produces
per-shift and per-cell energy, ToD cost, idle-waste and top-3 reports. Built with
Python 3 stdlib (HTTP server + SQLite) and a vanilla JS dashboard, so it starts with
one command and no external dependencies. App listens on `0.0.0.0:8080`.

**Stack:** Python 3 standard library (`http.server`, `sqlite3`, `json`), SQLite in WAL
mode, static HTML/CSS/JS. No cloud services, no external runtime packages.

## 2. Data model (SQLite)

| Table | Purpose / key rules |
|---|---|
| `machines` | M01–M12 with cell, machine type, rated_max_kw, off_kw, idle_max_kw, cutting range from the brief. |
| `meter_assignments` | Time-bounded `meter_id -> machine_id` mapping: `valid_from_utc`, `valid_to_utc` (NULL = open), `ct_ratio`. Non-overlapping per meter. EM-05A is valid for M05 before `2026-11-10T10:00+05:30`; EM-05B from that instant onward. |
| `raw_telemetry` | **Append-only** packets: `packet_id` UNIQUE, `meter_id`, canonical `ts_utc`, raw `ts_raw`, raw `kw`, raw `kwh_total`, `is_fault`, `received_at`. SQLite triggers abort UPDATE/DELETE. Duplicate `packet_id` is ignored; conflicting duplicate payload is rejected and counted. |
| `users` / `sessions` | Fixed users with PIN login: Ramesh 1111, Anitha 2222 (supervisor); Meenakshi 3333 (maintenance); Kavitha 4444 (manager); Prakash 5555 (it_admin). Sessions are opaque bearer tokens. |
| `alerts` | Derived alert episodes with deterministic key (`type:machine:episode_start`), ack/RCA fields (`ack_by`, `ack_at`, `rca_note`). Re-evaluation on new packets preserves acknowledgements. |
| `corrections` | Separate manual adjustment ledger: machine, shift date/code, `delta_kwh`, `delta_cost`, `reason`, `created_by`, `created_at`. Raw telemetry is never edited. |
| `ingest_log` | Counters/reject reasons per ingest batch for observability (duplicates, faults, invalid). |

All timestamps are stored in UTC. Reporting converts to IST with a fixed `+05:30`
offset (no DST), so the system does not depend on host timezone data.

## 3. Ingestion pipeline

1. Accept a single JSON packet or a JSON array at `POST /api/ingest`.
2. **Parse time tolerantly:** accept `Z`, `+05:30`, and repair the known malformed
   date shape `YYYY-1110T...` (`YYYY-MMDD` -> `YYYY-MM-DD`) while preserving the raw
   string. Timestamps without an offset are assumed IST. Unparseable packets are
   rejected and counted (not silently dropped).
3. **Deduplicate** on `packet_id`; DB `UNIQUE` constraint is the final authority.
4. **Fault tagging:** `kw` missing/null/`-999` or `kwh_total` missing/null is stored as
   a fault (`is_fault=1`). Fault rows are kept for fault counts but excluded from
   energy and peak calculations. A null/absent `kwh_total` with a valid `kw` is
   marked fault because the brief treats `-999`/null as faults; valid power-only
   meters can be supported later by easing this rule.
5. Raw insert commits first; derived alerts are recomputed from sorted raw data.

## 4. Meter identity, CT ratio, and energy math

- Each valid packet is resolved to a machine using its **timestamp** and the
  assignment active at that instant (`valid_from <= ts < valid_to`). EM-05A before
  10:00 and EM-05B from 10:00 both fold into M05 seamlessly. Packets with no active
  assignment are still stored raw (counted as unmapped in ingest stats) but do not
  enter machine reports until an assignment exists.
- Effective values = raw value × `ct_ratio` of the assignment (default 1.0). The
  sample swap has ratio 1.0; admins can add time-bounded assignments with a different
  ratio.
- **Per physical meter**, sort valid readings by timestamp. For each consecutive pair
  `(prev, curr)`:
  - If `curr.kwh_total >= prev.kwh_total`, `delta = curr - prev` (odometer delta).
  - If it decreases (reset/breaker trip), delta is treated as a reset and recovered
    by trapezoidal power integration `(prev.kw + curr.kw)/2 * dt_hours`.
  - If odometer delta exceeds a sanity bound (`3 × rated_max × dt_hours`), fall back
    to the same trapezoidal integration.
  - Meter swaps split sequences by `meter_id`, so EM-05A's 510.40 and EM-05B's 0.45
    never produce a negative delta.
- **Boundary allocation:** each interval is cut at IST shift/tariff boundaries
  (06:00, 14:00, 18:00, 22:00). Linear power between the two readings gives the
  integral for each sub-segment; the authoritative interval delta is allocated
  proportionally to those integrals. This splits energy between adjacent tariffs
  (e.g. 17:50–18:10) and shifts (e.g. 21:50–22:10) without inventing or losing kWh.
  Sub-segment state is classified from its average interpolated power.
- **Idle waste:** energy allocated to sub-segments classified `idle` is counted as
  idle kWh and priced at that segment's ToD tariff. Off and Cutting are not waste.
- **Peak:** per machine, max valid effective `kw` (faults excluded; flagged transient
  spikes remain visible as peak). Sustained overload is an alert concern, not a
  separate peak definition.
- **Corrections** are added after raw-derived aggregation, per machine/shift, and
  reported with an explicit adjustment line and audit list.

## 5. Machine states & alerting

State thresholds come from the machine profile: `Off` below off threshold, `Idle`
between off and idle max, `Cutting` above idle max (anything above `rated_max` is
also Cutting and an overload candidate). Fault rows are `Unknown`.

- **Anti-alert-storm overload:** an overload episode requires `kw > rated_max` across
  valid readings spanning at least **60 seconds**. The 8-second 17.5→6.1 kW spike
  closes in 8 s, so it produces no alert. One deterministic alert per episode; no
  repeats while the episode persists.
- **Idle > 15 min:** consecutive valid readings whose state is `Idle` form an episode
  lasting until the next non-idle reading (or last observation); if the span exceeds
  15 minutes, emit one `idle_excess` alert per episode.
- **Mid-shift trip (heuristic):** a `Cutting` reading followed by an `Off` reading
  within an active shift emits one `trip_suspected` alert for that transition.
- **Meter faults:** contiguous fault readings per meter form one `meter_fault` episode
  (start timestamp as key), so repeated `-999` packets cannot flood alerts; count is
  shown in reports.
- Alerts are regenerated from sorted raw data for the affected machine on ingest.
  Ack/RCA columns are keyed by deterministic episode key and preserved across
  recomputation. Supervisors/maintenance/admin can acknowledge with an RCA note.

## 6. Reports & API surface

- `POST /api/login` `{pin}` -> token + user; auth via `Authorization: Bearer <token>`.
- `POST /api/ingest` (gateway, no UI login) — accepts packet(s), returns
  accepted/duplicate/fault/invalid counts.
- `GET /api/overview` — machine cards with current state/kW/cell, open alerts count.
- `GET /api/alerts` / `POST /api/alerts/{id}/ack` — alert feed and RCA acknowledgement.
- `GET /api/reports/shift?date=YYYY-MM-DD&shift=A|B|C` — totals, per-cell, per-machine,
  tariff split kWh/cost, idle waste kWh/₹, faults, peak kW, top-3 by idle waste,
  applied corrections.
- `GET /api/reports/week?start=YYYY-MM-DD` — 7-day per-shift breakdown and weekly top-3.
- `GET/POST /api/meter-assignments` — inspect/add time-bounded meter mappings (admin).
- `GET/POST /api/corrections` — inspect/add adjustment ledger (maintenance/admin).
- Static dashboard at `/` with login, live machine tiles, alerts with ack/RCA,
  shift/week reports, corrections and mappings panels.

**Shift attribution (IST):** A 06:00–14:00, B 14:00–22:00, C 22:00–06:00 attributed
to the calendar day the shift started (00:00–06:00 belongs to previous day's C).
**Tariffs (IST):** Normal 06:00–18:00 ₹8.00, Peak 18:00–22:00 ₹10.50, Off-Peak
22:00–06:00 ₹6.00.

## 7. Trade-offs / non-goals

- Raw-derived intervals are recomputed per report instead of materialised; exact,
  simple, adequate for 12 machines at 10-minute cadence. At much higher volume a
  rollup table would be added.
- Discrete readings define state; between sparse readings we assume linear power.
- Trip detection is a documented heuristic (cannot know operator intent from power
  alone), so it is labelled `trip_suspected`.
- LAN HTTP with no TLS; PIN auth is demo-grade (hashed PINs in DB, sessions stored
  locally). No cloud, no external AI in the runtime.
