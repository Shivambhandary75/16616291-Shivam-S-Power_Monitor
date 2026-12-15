# DECISIONS

## Summary — What works / What partly works / What I did not do

**What works (implemented and tested):**
- Append-only raw telemetry with SQLite triggers blocking UPDATE/DELETE; packet
  deduplication and conflict detection; tolerant UTC/IST timestamp parsing.
- Fault packets (`-999`/null) stored and counted, excluded from kWh/peak reports.
- Time-bounded meter-to-machine mapping (EM-05A -> EM-05B swap at 10:00) and
  CT-ratio multiplier.
- Odometer delta with reset/implausible fallback to trapezoidal power integration;
  out-of-order packets sorted by timestamp.
- Tariff/shift boundary splitting of intervals (17:50–18:10, 21:50–22:10).
- Machine state classification, idle >15 min alerts, anti-storm sustained overload
  (>=60 s above rated max), grouped meter-fault alerts, trip heuristic.
- Alert acknowledgement with RCA note, persisted by deterministic alert key.
- Per-shift and per-cell kWh, ToD cost, idle waste kWh/₹, peak kW, fault counts,
  top-3 idle-waste machines per shift/week, separate corrections ledger folded in.
- PIN login for the five named users, role checks, vanilla JS dashboard, HTTP API,
  seed script/sample feed, unit/integration tests.

**What partly works / heuristics:**
- Trip detection is a heuristic (`Cutting -> Off`) because no breaker status signal
  exists; labelled `trip_suspected` to avoid overclaiming.
- Peak demand is max valid instantaneous kW; spike filtering applies to overload
  alerts, not to the reported peak value.
- Idle duration/energy between sparse samples assumes state persists until the next
  valid sample and linear power between readings.
- CT ratio is modeled but seeded to 1.0 (no numeric value supplied in brief).

**What I did not do (intentionally out of 90-minute scope):**
- No Docker Compose (optional in brief); zero-dependency Python start command instead.
- No TLS / SSO / gateway device authentication on ingest (LAN-only brief).
- No materialised rollup tables; reports recompute from raw data (correct, simple).
- No mobile push/SMS notifications; alerts are in the dashboard/API (no cloud IoT).
- No automatic meter-swap discovery from data; mappings are explicit/auditable.

## ADR records

### ADR-01: Python stdlib + SQLite + vanilla JS instead of FastAPI/React/Docker
- **Decision:** Build the HTTP server on `http.server.ThreadingHTTPServer`, SQLite via
  stdlib `sqlite3`, and serve a static single-page dashboard. One command:
  `python3 app.py`.
- **Alternatives:** FastAPI + uvicorn + React, Node/Express, Go service.
- **Why:** Environment has no FastAPI installed and zero-dependency start eliminates
  setup/network failures during evaluation; SQLite gives durable ACID storage and
  triggers for immutability. Small 12-machine dataset fits comfortably.
- **Revisit if:** concurrent write volume grows or richer API validation/OpenAPI docs
  are required; then port handlers to FastAPI with same schema/domain logic.

### ADR-02: Append-only raw table with derived views, not mutable current-state rows
- **Decision:** Store all packets in `raw_telemetry` with UNIQUE `packet_id`; block
  UPDATE/DELETE with triggers. Store adjustments in separate `corrections` table.
  Recompute energy intervals and alert episodes from sorted raw telemetry.
- **Alternatives:** Update machine latest-state rows; store precomputed energy per
  packet on ingest.
- **Why:** Meets strict immutability, handles late/out-of-order packets correctly,
  and preserves auditability of who/why corrections. Recompute is cheap at this scale.
- **Revisit if:** raw volume makes report recomputation slow -> add idempotent rollup
  tables that can be rebuilt from raw.

### ADR-03: Odometer delta authoritative; trapezoid fallback on reset/implausible delta
- **Decision:** Use `kwh_total` differences when monotonic and physically plausible;
  on reset (negative) or implausible jump, integrate linearly interpolated kW.
- **Alternatives:** Always integrate kW; ignore resets; use `curr.kwh_total` after reset.
- **Why:** Odometer is closest to revenue-grade truth (e.g., 17:50–18:10 delta 2.83
  kWh), while trapezoid handles missing/reset odometer without negative garbage.
- **Revisit if:** meter provides event flags for reset or higher-frequency samples
  (trapezoid accuracy improves with shorter intervals).

### ADR-04: Allocate interval delta proportionally to power integral across boundaries
- **Decision:** Split each interval at IST shift/tariff boundaries and allocate the
  measured delta proportionally to trapezoidal energy integral per sub-segment.
- **Alternatives:** Assign whole interval to starting or ending tariff; split evenly
  by time; ignore boundaries.
- **Why:** Physically consistent when power changes across boundary, conserves total
  kWh exactly, directly answers 17:50–18:10 and 21:50–22:10 question.
- **Revisit if:** interval spans large power swings or long outages; use sub-meter
  sampling or work-time weighting.

### ADR-05: Deterministic alert episodes + sustained-duration debounce
- **Decision:** Keys like `overload:M01:<episode_start>`; overload requires readings
  > rated_max spanning >= 60 s; idle episode > 15 min; meter fault runs grouped per
  meter episode. Recompute preserves ack/RCA columns.
- **Alternatives:** Threshold on single sample; fixed per-packet alert rows; external
  cooldown table.
- **Why:** Directly neutralises PKT-004 8-second spike and avoids repeat alerts
  while condition persists; ack/RCA survives late-arriving packets.
- **Revisit if:** more nuanced hysteresis needed (e.g., overload threshold 110% of
  rated max or two-sample confirmations) or alerts need push delivery.

### ADR-06: Time-bounded meter assignments with CT ratio
- **Decision:** `meter_assignments(meter_id, machine_id, valid_from, valid_to,
  ct_ratio)` resolved by packet timestamp; seeded EM-05A `[2020, 2026-11-10T10:00+05:30)`
  and EM-05B `[2026-11-10T10:00+05:30, ∞)` for M05.
- **Alternatives:** Current mapping table only; rename meter IDs on ingest.
- **Why:** Meter identity ≠ machine identity over time; preserves historical correct
  attribution across swaps and supports CT ratio changes with audit trail.
- **Revisit if:** project moves multiple machines per meter (already many-to-one
  via separate assignments) or needs full audit log of mapping edits.

### ADR-07: Deterministic local auth with role gates, hashed PINs
- **Decision:** Seed five users with roles and PBKDF2-hashed PINs; sessions in SQLite;
  bearer token for API; UI login by user+pin. Ingest endpoint open on LAN.
- **Alternatives:** HTTP basic auth; no auth; env-configured passwords.
- **Why:** Matches named plant users/roles from brief and keeps demo reproducible
  without secret files. No API keys committed.
- **Revisit if:** deployed beyond trusted LAN -> require gateway API keys, TLS, rotate
  PINs, session expiry cleanup.

### ADR-08: Idle ranking by idle-waste cost; return total energy/cost alongside
- **Decision:** Top-3 "energy-wasting" ranked by idle ₹; include total kWh/cost in
  same payload so manager can inspect alternative ranking.
- **Alternatives:** Rank by total kWh/cost.
- **Why:** Stakeholder separately asks for total kWh/cost and idle waste; "wasting"
  naturally maps to idle burn. Transparently documented in ASSUMPTIONS #17.
- **Revisit if:** Kavitha confirms she wants total-consumption ranking instead; data
  already present to change sort key.

## Where the AI was wrong and how I caught it

- **Raw sample feed is not valid JSON.** The brief's feed has `//` comments,
  trailing commas, and a typo `2026-1110T...`. An initial assumption that it could be
  curled directly would have broken ingest. Caught while preparing the sample file
  and tests; created a cleaned `sample_feed.json` preserving the duplicate and
  malformed timestamp, and added tolerant date repair plus preserved `ts_raw`.
- **Naively grouping energy by machine would hide meter resets/swaps.** Treating
  all readings of M05 as one odometer sequence would compare EM-05A's 510.40 to
  EM-05B's 0.45 and produce a huge negative/fallback interval. Caught in design
  review; sequences are now grouped by `meter_id` first, then mapped to machine.
- **A single-sample threshold would trigger on the 17.5 kW spike.** The brief's
  anti-storm requirement rules out `kw > rated_max` immediate alerting; added the
  60-second span requirement and deterministic episode key, verified by test that
  PKT-004 creates zero overload alerts.
- **Assigning an interval crossing 18:00 wholly to one tariff biases cost.** Caught
  by working the 17:50–18:10 example by hand; implemented boundary splitting with
  proportional allocation and a test asserting both tariff shares sum to the 2.83 kWh
  odometer delta.
- **Date parsing with `datetime.fromisoformat` accepted the malformed date only
  after repair.** Direct `fromisoformat('2026-1110T...')` raises ValueError; added a
  narrow regex repair for `YYYY-MMDD` before parsing, plus explicit IST assumption
  for naive timestamps, then tested UTC/IST equivalence.
- **I mislabelled the 17:50–18:10 sample as shift A.** Shift A is 06:00–14:00; 17:50
  is shift B (14:00–22:00). The test `test_sample_shift_report_totals` failed with
  3.52 vs 6.35 kWh, exposing that M09's 2.83 kWh belongs in shift B. Updated tests
  and dashboard note; verified shift A = 3.52 kWh (M01+M06), shift B = 2.83 kWh (M09).
- **Timezone helper bug caught by tests.** `shift_for`/`tariff_for` originally assumed
  their input was already IST, so passing a UTC-aware datetime gave wrong shifts.
  Fixed both helpers to call `.astimezone(IST)` internally; tests pass for
  `00:30+05:30` -> previous-day C and `18:30Z` -> next-day 00:00 IST -> previous-day C.
