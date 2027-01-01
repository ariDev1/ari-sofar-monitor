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
| EPS `0x1029` | Physically confirmed enabled by operator LCD photographs dated 2026-12-19; exact enum pending fresh read (2026-12-14 digital `0` is historical only, not current) | 2026-12-14 digital `1` enabled/no cold start; fresh read pending | Operator-supplied physical observation + historical acquired evidence; no off-grid state or proven regulation effect observed |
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

## Phase 4.1 live read-only evidence extension

Status: 2026-12-16. The live Control Readiness workspace and reviewed read-only
acquisition schedule add evidence that was previously stale or unavailable in
production. The comparison remains descriptive; firmware, battery state,
operating conditions and transport cadence confound any causal claim.

| Dimension | ARI (`inverter_home`) | Labor (`inverter_lab`) | Interpretation |
|---|---|---|---|
| Identity / transport | `HYD 10KTL-3PH`, `V120005`, protocol `01.36`, remote RTU via gateway/tunnel | `HYD 8KTL-3PH`, `V112351`, protocol `01.08`, SOLARMAN v5 | Read-verified; firmware-specific semantics unverified |
| Remote1 / Remote3 masks | `0x000FFFFFFFFF0FFF` / `0x000003FFFFFFFFFF` | identical | Fresh, self-bit valid, required targets supported; no difference |
| Energy storage mode `0x1110` | `0` self-use | `0` self-use | Fresh; both autonomous |
| Passive timeout/action `0x1184/2` | `0 s` / `0` force standby | identical | Both disabled/inert; physical behavior unverified |
| Gdes / Blo / Bup `0x1187/6` | `0 / 0 / 0 W` raw `[0,0]` ×3 | identical | Fresh; zero not physical control proof |
| Configured battery limits `0x104B/2` | `35 A / 35 A` | `14 A / 14 A` | Confirmed difference; inverter-held config, not BMS permission |
| Pack current limits `0x0644/2` | `2.66 A` charge / `13.33 A` discharge | `13.33 A / 13.33 A` | Confirmed live difference; constant over observed power/SOC/temp variation; BMS authority unresolved |
| BMS alarm words `0x9016/2` | raw `[4096,0]`, bit 28 set (persistent) | raw `[0,0]` | Raw difference; bit meanings unpublished, zero not alarm-free |
| BMS protection words `0x9014/0x9015` | `0 / 0` | `0 / 0` | Raw zero; not confirmed clear without bit semantics |
| BMS realtime `0x900E/8` | voltage ~53.6–53.8 V, current variable negative/positive, capacity 50, SOC 51 % | voltage ~52.5 V, current variable, capacity 945, SOC 95 % | Separate unverified source; boundary/scale/sign unresolved; not merged with inverter battery telemetry |
| Fault words supported ranges | 24/30 words zero, 6 mask-unsupported | same | Incomplete coverage, never confirmed fault-free; firmware map applicability unverified |
| Inverter operating state `0x0404` | `2` on-grid | `2` on-grid | Fresh when acquired; provisional code interpretation |
| DC bus `0x06CC` | ~666–674 V during final acceptance | ~679–688 V | Descriptive difference; measurement boundary provisional; Labor freshness limited by adaptive outliers |
| Battery SOC/temperature/power | SOC 44 %, 6 °C, power 0…+360 W (final acceptance; -130…+460 W in extended observation) | SOC 86 %, 22 °C, power 0…+110 W (final acceptance; extended included small discharge) | Different operating conditions; no causal inference |
| Measurement freshness | Mostly control-fresh after per-device tuning; occasional trailing scheduling staleness | SOLARMAN throughput-limited; mode/limits sometimes and fault/BMS/DC-bus often older than control max ages | Explicit readiness limitations; safety deadlines not relaxed |

New evidence did not establish a causal explanation for the installations'
different energy-management behavior. It established that external-control
configuration/masks and autonomous mode are currently identical, configured
battery limits differ, pack current-limit values differ while remaining
constant under observed conditions, and BMS/limit semantics remain unresolved.
