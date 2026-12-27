# Diagnostic integrity and semantic investigation

This record separates **confirmed findings** from **open hypotheses**. No
device was contacted for this milestone: all numbers come from stored evidence
in a read-only snapshot of the operational database, taken with SQLite's backup
API (103 414 cycles, 4.99 M measurements, 350 diagnostic snapshots at the time
of the snapshot). Raw values, timestamps, catalogue/decoder identities and
semantic statuses are preserved.

## 1. Diagnostic snapshot integrity (root cause, confirmed)

`EvidenceQueries.extended_diagnostics` selected the newest snapshot per plan by
`started_at` **regardless of completion state**. A snapshot created at the start
of a plan has `completed_at = NULL` and no blocks until its first request
returns, so an in-progress attempt replaced the last completed observation in
the API response. The viewer then evaluated zero blocks and displayed
"Coverage blocks: 0/0", "Fault map: unavailable" and "None active in the stored
response".

Stored evidence of the reported case: one `diagnostics_fault_status` snapshot
for the Labor installation with `completed_at = NULL` (started 15:10:54, one
block recorded) while the previous completed snapshot (15:09:53, two successful
fault blocks) still held full coverage. The operator observed the drawer while
that attempt was a few seconds old.

Implemented behaviour:

- `snapshot`/`blocks` are always the newest **terminal** snapshot
  (`completed`, `partial`, `interrupted`).
- `latest_attempt` reports the newest attempt, including `in_progress` and the
  number of blocks already recorded; a started snapshot is stored with the
  additive status `in_progress` (no schema change; historical rows are treated
  as in progress when `completed_at` is `NULL`).
- `latest_field_observations` carries the newest successful observation of each
  block with its own timestamp, so a partial or failed attempt cannot erase
  earlier evidence.
- `last_success_at` and `last_failure` are reported separately.
- `coverage` distinguishes reviewed, mask-supported, acquired, unsupported and
  unread words per reviewed block, using the stored capability masks.
- `overdue` (age > target interval) is distinct from `stale` (age > 2 × target).
- The viewer never states a fault conclusion without evaluated words; zero
  active bits are reported only for the words actually read, with unsupported
  and unread words listed as unobserved.

## 2. Register 0x0426 (confirmed interpretation candidate)

Manufacturer documentation names `0x0426` "generation time today". Per-block
timestamps (not snapshot start times) were used to pair the `runtime` block
(`0x0426`) with the `inverter_clock` block in the same plan.

| Evidence | ARI | Labor |
|---|---|---|
| Paired observations | 16 | 12 |
| Observation period | ~76 min | ~76 min |
| Offset raw − clock minutes | below 1 min | below 2 min |
| Increment | +1 per elapsed minute | +1 per elapsed minute |

The raw value equals the inverter clock's **minutes since local midnight**
within two minutes and advances with elapsed time, including at night with no
PV generation. It is therefore not a generation-duration counter. The earlier
operator observation that appeared not to match paired values from different
snapshots; the later value belonged to the later clock reading.

Presentation: a versioned candidate `inverter-time-of-day/1`
(`observed_candidate_not_validated`) is shown next to the preserved documented
definition; no measurement or calculation uses it, and the timezone is not
established by the device.

`0x0427`/`0x0428` (generation time total) and `0x0429`/`0x042A` (service time
total) advanced by the same +76 minutes over the same interval, i.e. they
advance with elapsed time. Whether they accumulate generation time or operating
time cannot be decided from this period and remains unresolved; no renaming.

## 3. BMS-origin registers (firmware-specific scaling resolved; capacity unit open)

**Update 2026-12-27:** static inverter-firmware disassembly and raw evidence
establish firmware-specific scaling for the `0x900E–0x9013` block: V120005
uses documented scales (`0x900E` ×1, `0x9010` ×0.1 A, `0x9011` ×0.1 °C),
while V112351 returns unscaled internal BMS fields (capacity ×0.1, current
×0.01 A, temperature ×1 °C). The original findings below remain preserved as
historical evidence; the capacity physical unit (0.1 % vs 0.1 Ah) and BMS
current sign/measurement point remain unresolved. See
[BMS pack telemetry firmware scaling](research/bms-pack-telemetry-firmware-scaling-20261227.md).

### 0x900E — "Realtime_Capacity"

| Observation | ARI | Labor |
|---|---|---|
| Raw relation to the BMS SOC in the same block | one raw count per percentage point | about ten raw counts per percentage point |
| Raw range in the observation window | small two-digit values | high three-digit values |
| BMS SOC range | 30–31 % | 91–92 % |

The documented `%` unit is contradicted by the Labor values, which reach
hundreds of percent under the catalogue scale. Two hypotheses remain open and
are **numerically degenerate** with the available pack sizes:

1. remaining capacity in 0.1 Ah (the raw value would be about a tenth of an
   ampere-hour per count, consistent with the observed pack SOC ranges), or
2. firmware-dependent scaling of a percentage (ARI at 1:1, Labor at 0.1 %).

The two BMS firmware identities differ (stage/major/custom/minor `86.1.0.33`
vs `86.1.0.12`), so firmware-dependent scaling is plausible, but no experiment
in the stored evidence breaks the degeneracy. No correction is applied: the
viewer shows the raw value with "unit unresolved" and both hypotheses, while the
catalogue definition and technical evidence keep the original unit and raw
words.

### 0x900F / 0x9010 — BMS voltage and current

- BMS voltage stayed near a low-voltage level (tens of volts) on both
  installations while the inverter battery interface reported several hundred
  volts. These are **different measurement scopes**; no conversion factor is
  derived or applied. Correlation is weak over the narrow observed ranges.
- BMS current: under the documented ×0.1 A scale, the BMS reported values in
  the tens of amperes while the inverter battery current at the same moments
  (offset below one second) stayed below one ampere. The sign relation differs
  between the two devices (negative correlation on one, positive on the other)
  and signs disagree at several samples. The BMS current sign, scale and
  measurement point remain unresolved; a BMS power candidate is therefore
  **not** computed or promoted.
- BMS SOC tracks the inverter SOC exactly with a constant offset (ARI +4
  percentage points, Labor +3; slope 1.0 over 17/13 pairs). The sources remain
  separate: a constant offset does not establish which estimate is correct.

## 4. Timestamp-aligned comparison mechanism

`tools/diagnostic_comparison.py` is a read-only offline tool with three modes:

- `summary` lists decoded diagnostic fields and their plan kinds;
- `pair` aligns each diagnostic observation with the nearest stored inverter
  measurement using real timestamps, an explicit tolerance (default 2 s), no
  interpolation, and reports offsets, ranges, Pearson correlation and a
  least-squares fit;
- `counters` computes counter increments between consecutive counter
  observations, separates resets/rollovers and coverage gaps, and integrates the
  stored power samples over the same interval (trapezoidal, split at gaps).

Every result carries source timestamps, raw words, snapshot identity and a
limitations list. Helper behaviour is covered by
`tests/test_diagnostic_comparison.py`.

## 5. Device energy counters (partly resolved)

Quantization: daily counters increment in 0.01 kWh, lifetime counters in
0.1 kWh. Over the 80-minute observation window (17 ARI / 14 Labor counter
observations):

| Counter (ARI) | Counter delta ÷ sample-integrated power |
|---|---:|
| PV energy today | 1.09 |
| PV energy lifetime | 0.91 |
| Battery charge today | 1.20 |
| Battery discharge today | no discharge counted; net integration only |
| Load energy today | 1.36 |
| Grid purchase/feed-in today | integral near zero at PCC; not comparable |

PV counter increments agree with the integrated PV interface power within one
quantum; battery, load and grid comparisons are dominated by quantization
(36 kJ per daily count at a few hundred watts over five minutes) and by
unestablished scope boundaries. Labor was at night/idle, so its counters did not
move and cannot discriminate scales. No counter reset or rollover occurred and
no midnight boundary was observed. Device-reported energy remains independent
of viewer-integrated energy; no counter definition was changed.

## 6. 0x0667 signed battery total power candidate

Stored metadata observations (49 ARI, 55 Labor) contain only the two smallest
raw counts. As a signed I16 × 0.1 kW candidate these are 0.0 or 0.1 kW, against
instantaneous inverter battery power in the tens to low hundreds of watts within
0.3 s. The candidate is consistent in magnitude with the 0.1 kW quantum, but no
negative raw value was observed, so the sign convention remains unvalidated. The candidate stays
separate from the live battery power measurement.

## 7. Freshness and scheduling presentation

Target interval, observation age, overdue and stale are now distinct. An
observation older than its target interval is `overdue` but still usable; only
more than twice the target is `stale`. The operator's 483–489 s observations
against a 300 s target are therefore overdue, not current and not stale.

The 6-minute in-progress fault attempt observed in the stored evidence shows
that a plan can wait several cycles for a deferral slot; the scheduler was not
changed, because no defect was established and increasing request frequency is
out of scope. The viewer now states that acquisition is in progress and shows
the age of the last completed observation.

## 8. Not changed

- Acquisition plan, transport, intervals, request allowlist, catalogue and
  database schema are unchanged.
- No CT/PT compensation, no new physical requests, no sign-convention changes.
- No BMS power, corrected capacity or renamed system counter is used as an
  engineering measurement.
