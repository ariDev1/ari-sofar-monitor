# ARI versus Labor EMS comparative research report (software foundation)

Status: 2026-12-16, Phase 2 research foundation. This report defines the
comparative method and records what is established versus still unknown; it
does not publish new private operational measurements. The reusable comparison
engine is in `src/ari_sofar/ems/reporting.py` and is exercised on synthetic data
by `tests/test_ems_runtime.py` and `tests/test_ems_browser.py`.

## Method and boundaries

Historical replay and shadow mode persist normalized frames separately from
the production measurement database. Both installations are evaluated with the
same sign conventions, units, strategies, constraints and output schema:

* PCC active power: positive import / negative export (SOFAR telemetry
  positive-export convention is inverted by −1 and original values retained).
* Battery power/bounds: positive charging / negative discharging.
* PV: positive generation; inverter AC: positive delivered towards AC system.
* PCC phase powers, inverter terminal phase powers, battery DC power, PV power
  and load/estimated boundaries are kept separate. Independently sampled
  channels are preserved with their timestamps and ages; no simultaneity or
  interpolation is assumed.
* Phase metrics are descriptive: positive/negative phase totals, opposing
  power, phase spread, cancellation `C_phase` only above a configured noise
  threshold. Cancellation is not efficiency or proof of generation, and no
  independent per-phase inverter command is fabricated.

`comparison_report` / `GET /api/v1/ems/comparison` produces per-device
aggregates (mean/median/min/max/count/missing), overlap detection, per-metric
status (`compared_descriptive_only_not_causal`,
`not_comparable_missing_measurement`, `not_comparable_no_overlapping_frames`),
firmware difference notes, hypothetical target summaries by strategy, and
explicit limitations when coverage is absent or windows do not overlap.
`analyze_event_window` supports annotated converter/manual events with
baseline/during/after differences, residual phase imbalance, response-latency
observations constrained by acquisition resolution and settling statistics.

## Established differences from the completed read-only research phase

The prior [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md)
and [external-energy-management research](external-energy-management.md)
established:

| Area | ARI | Labor | Status / limitation |
|---|---|---|---|
| Firmware / protocol | `V120005` / `01.36` | `V112351` / `01.08` | Read-verified; firmware-specific control behavior not proven |
| PCC sample mode `0x1060` | `1` power meter | `0` not used | Confirmed setting difference; mode-0 nonzero PCC provenance unresolved |
| CT ratio `0x1062` | `40` | `40` | Identical setting; physical CT scaling unverified |
| EPS `0x1029` | disabled `0` | enabled `1` | Confirmed difference; no off-grid state or proven regulation effect observed |
| Unbalanced Support `0x1038` | enabled `1` | enabled `1` | Identical setting; effective behavior/app FAIL unresolved |
| Feed-in limitation `0x1023/1024` | disabled / 0 | disabled / 0 | Identical; remote limits inactive |
| Safety/grid profile raw `0x2005` | `1008` (`0x03F0`) | `608` (`0x0260`) | Confirmed raw difference; encoding/effect unresolved |
| Country raw `0x2004` | `3328` (`0x0D00`) | identical | Mapping unresolved |
| Battery config | 35 A charge/discharge, DOD/EOD 80/80 | 14 A, DOD/EOD 90/90 | Confirmed difference; BMS/state/temperature confounders |
| External-control/Passive masks and readbacks | identical Remote1 `0x000FFFFFFFFF0FFF`, Remote3 `0x000003FFFFFFFFFF`; same values | identical | No external-control capability/value difference found; dynamic control untested |
| Phase/PCC telemetry | strong phase imbalance/negative L2 observed under excitation | different retained excitation/state | Descriptive difference; no sole cause proven |

## Existing observed issues the EMS comparison is intended to resolve

1. Why aggregate PCC near zero coexists with substantial opposing phase flows
   and negative individual phase active power (and whether phase cancellation
   differs under matched excitation).
2. How PCC active power relates to inverter phase power allocation, battery
   charging, DC bus voltage, `0x1060`, firmware/safety profile and battery/BMS
   conditions under comparable converter/capacitor/battery states.
3. Whether hypothetical `zero_pcc`, `charge_only`, `fixed_battery_power` and
   phase-aware diagnostics behave differently when evaluated on each device's
   actual recorded frames, without yet transmitting any command.
4. What response latency/settling/residual imbalance can be quantified around
   annotated converter activation/deactivation events; where sampling cadence,
   gaps or missing battery limits make that unreliable, the report says so.

## Current limitations and next data collection

* No new live-controlled experiment or write was performed in Phase 2. The EMS
  consumes existing persisted telemetry; if historical measurements lack
  battery BMS power limits, fault indicators, energy-storage mode, DC bus or
  phase powers, decisions explicitly mark missing/unknown feasibility rather
  than inventing them.
* Comparisons are descriptive only; causation cannot be inferred from
  correlation or non-overlapping windows. Candidate causes remain PCC sample
  mode/source, effective firmware/algorithm/safety profile, EPS/Unbalanced
  Support behavior, battery/BMS state and measurement boundary/CT/meter
  interpretation.
* Recommended next operation: after operator-approved shadow-mode deployment or
  offline replay on representative windows, annotate matched converter events,
  run identical strategies on both devices, and review phase-cancellation,
  battery bounds and hypothetical target agreement before designing any
  supervised physical-control experiment. See [ems.md](../ems.md) for commands
  and [ems-architecture.md](../ems-architecture.md) for safety gates.
