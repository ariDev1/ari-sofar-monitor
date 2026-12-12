# Offline electrical consistency analysis (v0.4.3b0)

`scripts/analyze_electrical_consistency.py` reads persisted SQLite evidence in a
single read-only snapshot per device and writes a reproducible JSON report plus
a machine-readable anomaly export. It never contacts a device, never writes to
the database and never promotes a diagnostic value into production
qualification or energy integration.

```sh
.venv/bin/python scripts/analyze_electrical_consistency.py \
    --database ari-sofar.sqlite --config config.toml \
    --start 2026-12-11T14:30:00Z --end 2026-12-12T17:30:00Z \
    --output /tmp/opencode/consistency.json \
    --anomalies /tmp/opencode/consistency-anomalies.json
```

Devices are labelled `device_1`/`device_2`; no serials, addresses or private
identifiers are emitted. The report records the exact UTC interval and states
that every aggregate is diagnostic. Running the same interval twice produces
the same report apart from the generation timestamp.

## Existing utilities reused, not duplicated

| Utility | What it already does | Why it was not extended |
|---|---|---|
| `calculations.integrate_signed_energy` | Signed integration with explicit failures and coverage | **Reused directly** |
| `auxiliary.mask_supports` / `mask_self_bits_set` | Mask bit interpretation and self-bit validation | **Reused directly** |
| `counters.compare_counter_endpoints` | Counter identity, success, interval, daily-boundary and reset policy | **Reused directly by the web API and this report** |
| `web/queries.energy` | Same integration behind the HTTP API | Requires a running service; this is a read-only report |
| `evidence_export.py` | Bounded raw/decoded export by request/response window | Exports rows, not cross-quantity aggregates |
| `tools/auxiliary_acceptance.py`, `tools/state_transition_acceptance.py` | Physical, operator-authorized acquisition tools | They contact devices; this analysis must not |
| `tests/fixtures` | Sanitized persisted evidence | Test input only |

## Integrity rules

* One deferred read transaction per device; every query in the report sees the
  same snapshot.
* Each measurement is validated against its block and cycle: block/cycle/device
  identity, expected block name (`ac`, `pv`, `battery`) and address range.
  Mismatches are excluded and exported, never silently used.
* Duplicate `(cycle, measurement)` identities are **not** overwritten: both rows
  are excluded and both measurement/block IDs are exported.
* A capability mask is interpreted only when its own self-bits (`base+0..base+3`)
  are set. Otherwise the mask state is `self_bits_clear`, capability is unknown
  for every bit, and the event is exported.
* Energy samples use the original decoded measurement
  `response_received_at` timestamp, not the block request time. Request-start
  and response-received acquisition offsets are reported separately.
* Failed AC requests, cycles without blocks, incomplete measurements, legacy
  AC layouts and duplicate AC blocks exclude their interval from integration.
  Coverage is never filled with zero power.

## Classification

Each device report carries an explicit `classification` block: the nominal
energy integration is the only production-consistent value, mask-supported
phase sums and qualified apparent-power inputs are measurement-qualified
diagnostics, and mask-unsupported phase values, `abs(P) > S` records, nonactive
power, mixed-source ratios, the AC/DC residual and counter increments are
diagnostic only. The classification describes the report; it never changes
production qualification.

## Metrics

* Phase active-power sum versus independently reported total, reported three
  ways: all reported words, mask-supported only, and mask-unsupported
  (diagnostic). Positive, negative and zero differences are counted separately.
* PCC phase sum versus reported PCC total.
* Apparent power: valid-input count and measurement-qualified count. The ratio
  is reported twice and never conflated: `signed` is `P / (U·I)` (negative
  percentiles are expected when active power is negative) and `absolute` is
  `|P| / (U·I)` (non-negative at every percentile). `abs(P) > S`
  inconsistencies are counted separately for positive and negative active
  power, with measurement IDs, block/cycle IDs, raw words, values, timestamps
  and catalogue/decoder identities in the anomaly export.
* Zero apparent power and zero current are explicit categories. A nonzero
  active power with zero apparent power is recorded as an inconsistency and is
  never divided. A negative non-active radicand returns unavailable; the value
  is never clamped to zero.
* The unsigned non-active magnitude is reported in **VA** (not var; Q remains
  the separately measured reactive power in var), only from a non-negative
  radicand, with valid and measurement-qualified counts kept separate.
* Total inverter Q: distribution, distinct values, changes and nonzero count. A
  zero total Q is an observation, not by itself evidence of measurement failure.
* Value grid: distinct `P_total` values, observed steps and smallest nonzero
  step (raw units, no smoothing).
* Reported total S for inverter and PCC (zero on the tested devices).
* Acquisition offsets: request-start and response-received spreads separately.
  Blocks are sequential, not simultaneous.
* Missing/failed coverage: cycles without blocks, without a block type, failed
  blocks, overruns and gaps.
* Signed energy integration under two windows: the established nominal policy
  (two configured poll intervals, matching the graphical endpoint) and an
  adaptive diagnostic window (at least 1.5× the observed median cadence). Both
  results and exclusion reasons are reported; the nominal result is the
  production-consistent one.
* Counters: series are split by catalogue/definition/decoder/unit identity and
  never merged. A reset, a daily boundary, an invalid interval or a failed
  observation closes the segment without counting an increment; resets are
  never classified as energy. Endpoint block IDs, snapshot IDs, raw words,
  values and observation timestamps are preserved.
* Candidate `P_ac − (P_pv − P_battery)` residual from sequential blocks:
  diagnostic only, never labelled a conversion loss.

## Operating state and current-floor analysis

* State source: `0x0404` (`SysState`, U16). Only documented codes are mapped;
  the 2021 protocol documents `2 = grid-connected`. Every other code remains
  `unknown_code_N`; a cycle without a stored state measurement is
  `state_not_observed`. State is never carried forward, interpolated or
  inferred from electrical values.
* State status is explicit per cycle: `acquired`, `failed`,
  `measurement_unavailable` or `not_requested`. A state block that exists but
  failed is not reported as "no state". The persisted evidence cannot
  distinguish a historical *deferred* read from *not requested*, because a
  deferred read creates no block; this remains a documented limitation.
* A separate `last_known_state` context reports the previous acquired state,
  its age, fresh/stale counts and a 60 s research freshness heuristic. It is
  never promoted to a same-cycle observation and is not used in
  state-conditioned bins.
* State and electrical values are grouped by the **same persisted cycle only**.
  The report prints the state-vs-AC/PV/battery response offsets and the
  all-block request spread, and states that blocks are sequential, not
  simultaneous.
* Operating segments are contiguous cycle runs with the same state category and
  the same catalogue/decoder identity. A cycle-start gap larger than the
  reported tolerance (10 s or 10× the observed median cadence, whichever is
  larger) breaks a segment. Failed blocks, missing AC blocks and missing state
  observations are counted, never filled.
* Known-state cycles that predate the current `0x0480/62` AC layout are
  included in the state-conditioned **power bins only**, under their own block
  layout label (`0x0484/42`) and with capability marked unavailable. They are
  diagnostic-only and are never pooled with mask-qualified current-layout
  metrics or energy integration.
* Current-floor bins use absolute active power: exactly 0 W, >0–10, >10–50,
  >50–100, >100–250, >250–500 and >500 W. Positive and negative directions are
  kept separate. Each bin reports observation count, coverage, voltage,
  current, apparent power, non-active magnitude (VA), signed PF and absolute
  PF, with min/max/median/RMS/percentiles.
* The current-floor assessment uses **research heuristic parameters**, not
  manufacturer specifications or physical thresholds: at least 10 zero-power
  and 10 low-power (0–10 W positive) observations, and a zero-power median
  current that is positive and within 15 % of the low-power median. A
  high-power median, when available, is reported for contrast. This is a
  descriptive assessment of the analysed interval: it is not a statistical
  equivalence test and it does not verify temporal persistence beyond the
  interval. The summary counts physical phases once even when a phase is
  assessed in more than one register layout. A cause is not inferred.
* Total-Q transitions list every adjacent value change **within the same AC
  block layout** with exact measurement and block/cycle IDs, timestamps, mask
  status and neighbouring active power, apparent power, battery power, PV power
  and state category. Current-layout and legacy-layout series are never mixed.
  These are associations only: phase Q is never inferred from total Q, and a
  zero total Q is not proof that no reactive or non-active phenomenon exists.

## Internal DC bus and state correlations

When stored `dc_bus_voltage` measurements exist, the analysis reports their
count/distribution, values by operating-state category, and diagnostic
correlations with total active power, summed phase current, PV power, battery
power and the unsigned phase non-active magnitude. The bus remains a
provisional documented candidate; correlations are not causal, and the
non-active sum is not signed or qualified reactive power. State-conditioned
sections use only same-cycle observations.

## Counter continuity

`counters.compare_counter_endpoints` distinguishes an **endpoint difference**
from a continuous increment. Every result declares
`continuous_increment_verified: false`. The daily boundary is compared on an
explicit UTC acquisition-date basis; the inverter's documented reset timezone is
**unresolved**, and the result says so (`reset_timezone_status:
"unresolved"`). The web API additionally inspects intermediate stored
observations and reports resets, failed reads and incompatible identities. No
historical catalogue identity is rewritten to enable a comparison.

## Anomaly export

The main report contains bounded examples (25 per kind) with counts and a
`truncated` flag. `--anomalies PATH` (or `<output>.anomalies.json` by default
when `--output` is used) writes the complete records so every excluded or
contradictory observation can be reproduced from its measurement/block/cycle
identifiers and original words.

## Tests

`tests/test_consistency_analysis.py` builds synthetic databases and covers:
positive and negative `P = ±300 W` with `S = 250 VA`, the `P = ±250 W`
boundary, `P = 0, S = 0`, nonzero power with zero apparent power, invalid mask
self-bits, a failed AC block between valid samples, variable request latency,
counter resets and daily boundaries, mixed catalogue versions, cycles without
blocks, duplicate measurement identities, context mismatches, read-only access
and reproducibility, the documented state mapping and unknown codes, segment
breaks on catalogue versions, power bins and the current-floor assessment, and
total-Q transition provenance. `tests/test_auxiliary.py` covers the self-bit
rule, the F32 decoder, the counter timezone/continuity policy and intermediate
counter observations.
