# ASSUMPTIONS

1. **Single plant, fixed IST offset.** All shift/tariff boundaries are interpreted in
   IST (`UTC+05:30`, no DST). Incoming timestamps with `Z` or offsets are converted
   to UTC for storage and back to IST for bucketing.
2. **Shifts:** A = 06:00–14:00, B = 14:00–22:00, C = 22:00–06:00. Hours 00:00–06:00
   are attributed to the previous calendar day's C shift.
3. **Tariffs:** Normal 06:00–18:00 = ₹8.00/kWh; Peak 18:00–22:00 = ₹10.50/kWh;
   Off-Peak 22:00–06:00 = ₹6.00/kWh. Tariff boundaries do not depend on shift.
4. **Meter swap time:** The brief states EM-05A -> EM-05B on M05 at 10:00 on the
   sample date 2026-11-10. Seeded mapping uses `2026-11-10T10:00:00+05:30` as the
   exclusive-end/start boundary. Other meters are seeded to their machines from
   2020-01-01 open-ended. Admins can add more time-bounded mappings.
5. **CT ratio:** Modeled as a multiplier on the raw `kw` and odometer values for the
   active assignment. Seeded at 1.0 because the brief gives no numeric ratio value.
   A changed CT ratio should be entered via a new time-bounded assignment record.
6. **Fault definition:** A packet is fault-tagged when `kw` is null/missing/`-999`
   or `kwh_total` is null/missing. Fault packets remain in `raw_telemetry` and are
   counted, never deleted, and excluded from kWh/peak calculations. `kwh_total == 0`
   is valid (post-reset), not a fault.
7. **Malformed timestamp repair:** The sample PKT-004 timestamp
   `2026-1110T06:15:00+05:30` is repaired to `2026-11-10T06:15:00+05:30` for
   processing while the raw string is preserved. Other unparseable timestamps cause
   the packet to be rejected with a counted reason.
8. **Duplicates:** `packet_id` is the idempotency key. An identical duplicate is
   silently ignored (counted). A same-ID packet with different content is rejected
   and counted as a conflict; the original raw packet is unchanged.
9. **Odometer reset/implausible delta:** Negative delta triggers trapezoidal
   power integration over the interval. A delta above `3 × rated_max × dt_hours`
   is treated as implausible and also falls back to trapezoidal integration. A
   zero-delta with positive power is kept as reported by the odometer (assuming
   valid), but the sanity check protects report totals.
10. **Interval allocation:** Odometer delta is authoritative when plausible; it is
    split across tariff/shift boundaries in proportion to the integral of linearly
    interpolated power. Intervals are between consecutive valid readings of the
    **same meter**; only one closed interval between readings is evaluated, no
    extrapolation beyond the last reading.
11. **Out-of-order data:** Energy intervals and alerts are computed from telemetry
    sorted by canonical timestamp, not arrival order. Late-arriving packets therefore
    correct earlier ordering/energy on the next evaluation.
12. **State classification:** Off `< off_kw`, Idle `off_kw .. idle_max_kw`, Cutting
    `> idle_max_kw` (including values over rated max, flagged for overload checks).
    For report sub-segments, state is classified from the segment's average
    interpolated kW. Alerts use discrete readings.
13. **Overload debounce:** "Sustained" means overloaded valid readings spanning at
    least 60 seconds for the same machine. An 8-second spike cannot qualify.
14. **Idle alert duration:** An idle episode begins at the first Idle reading and ends
    at the next non-Idle reading, or the last observed reading if still idle. Alert
    fires only if that span is strictly `> 15 minutes`. One alert per episode.
15. **Trip alert:** No dedicated breaker-trip signal exists in the feed, so a
    `Cutting -> Off` transition is reported as `trip_suspected` (advisory, one per
    transition). It may include normal end-of-cycle stops; operators can dismiss via
    acknowledgement. Meter faults produce grouped `meter_fault` alerts instead.
16. **Peak demand:** Reported peak is the maximum valid effective kW reading in the
    bucket; faults are excluded. Transient spikes are excluded from overload alerts
    but remain the honest maximum valid reading.
17. **Top machines:** "Top 3 energy-wasting" is ranked by idle-waste cost (₹),
    descending; total energy/cost per machine are also returned. Weekly top-3 uses
    the same ranking over a 7-day window from the requested start date.
18. **Manual corrections:** Corrections are explicit `delta_kwh` / `delta_cost`
    adjustments for a machine and shift date/code with who/why; they are folded into
    totals/idle ranking only as labelled adjustments and never mutate raw packets.
19. **Roles:** supervisors (Ramesh/Anitha) can view and acknowledge/RCA alerts;
    maintenance (Meenakshi) can also add corrections and mappings; manager (Kavitha)
    views reports/alerts; it_admin (Prakash) can do everything administrative.
    PINs are stored as salted PBKDF2 hashes in local SQLite, not in source.
20. **Auth/ingest:** Gateway ingest is LAN-only and unauthenticated; the UI/report
    API requires a logged-in session. No external keys or cloud services are used.
21. **Data volume:** Reports recompute from raw telemetry on request; acceptable for
    12 machines and sparse 10-minute feeds. SQLite WAL allows concurrent reads.
22. **Sample data:** PKT-002 etc. absent from the sample are simply not required;
    metrics are computed from packets actually received.
