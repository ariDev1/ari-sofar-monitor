# Labor Self-use R/C load and delta-capacitor experiment — 2026-12-22

**Device:** `inverter_lab` (Labor, firmware V112351 / protocol 01.08)
**Operating mode:** Self-use (`0x1110 = 0`)
**Analysis date:** 2026-12-22
**Operator experiment:** Phase A delta capacitors disconnected / no external loads;
Phase B three nominal 40 W light bulbs (nominal total 120 W) added with
capacitors disconnected; Phase C bulbs removed and delta capacitors reconnected.
Exact switching timestamps were not supplied and were detected from telemetry.
**Scope:** read-only analysis of preserved production monitoring rows; no
physical inverter command, setting change, service restart, firmware change,
configuration change or new experiment was performed.

> **Evidence boundary.** Raw rows and raw register words are preserved in a
> private evidence bundle outside Git (`.private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load/`,
> SHA-256 manifest `SHA256SUMS`). This report, the analysis script and sanitized
> plots in Git contain no credentials, serial numbers, network addresses,
> production configuration or raw capture files. All times are UTC unless
> marked Vienna local (CET, UTC+1 on 2026-12-22).

## 1. Preservation and evidence bundle

The production database was read through a single SQLite read transaction on
the live WAL snapshot (read-only URI, no writes, no monitoring interruption).
The preservation script `research/measurement/preserve_production_window.py`
exported raw compressed JSONL rows with original timestamps and raw words:

| Export | Rows | Window / scope |
|---|---:|---|
| `cycles.jsonl.gz` | 2,726 | `inverter_lab`, 2026-12-22 10:40:01.764–11:25:44.333 UTC |
| `measurements.jsonl.gz` | 146,785 | All measurement rows for those cycles, raw words preserved |
| `blocks.jsonl.gz` | 24,125 | All raw register blocks for those cycles |
| `auxiliary_snapshots.jsonl.gz` | 265 | Lab metadata/diagnostics including 6 h preceding window |
| `auxiliary_blocks.jsonl.gz` | 623 | Raw auxiliary register blocks |
| `auxiliary_values.jsonl.gz` | 613 | Raw auxiliary values/decoded payloads |
| `system_log_events.jsonl.gz` | 12 | System log events in window (no experiment command; only service/ARI events) |
| `schema_manifest.json` | — | Source table schemas |
| `manifest.json` / `SHA256SUMS` | — | Row counts, file sizes, SHA-256 integrity manifest |

`sha256sum -c SHA256SUMS` verified every exported file. Raw data quality in the
experiment interval: all 2,726 cycles had `communication_outcome=success`
(2,711 `overrun=0`, 14 `overrun=1`, 1 paused cycle); every one of the 24,125
blocks had `outcome=decode_outcome=storage_outcome=success`. Missing samples
are retained as missing (not interpolated): `battery1_power` present in 2,725
cycles, `load_active_power_total` 2,725, `dc_bus_voltage` 303 (adaptive ~5 s),
`inverter_operating_state` 2,020, and all present state samples equal code 2.
No production command was issued by this analysis.

The primary requested window ending at the preservation cutoff is
**2026-12-22 11:15:44.333–11:25:44.333 UTC** (10 min), with the additional
**11:10:44.333–11:15:44.333 UTC** (5 min) baseline. Detection also used the
wider pre-experiment bundle start at 10:40:01.764 UTC; the stable-phase analysis
uses guarded windows around automatically detected transitions.

## 2. Automatically reconstructed experiment timeline

Change points were detected from signal-specific measurement timestamps, not
from a fixed nominal schedule. The detector uses hysteresis on mean PCC phase
current for capacitor state and sustained LOAD/EPS total power for bulb state
(implementation: `research/measurement/analyze_labor_rc_experiment.py`).
Because blocks are read sequentially within a ~1 s cycle (mean offsets relative
to AC-block response: PV +0.065 s, battery +0.131 s, LOAD total +0.260 s;
95th percentile |offset| ≤0.14/0.27/0.08 s; maximum 0.80 s), a transition can
span one mixed cycle. The intervals below are detection intervals, not exact
physical switch instants.

### Transition detection table

| Event | Signal / detection rule | Detected interval UTC | Detected interval Vienna local (CET, UTC+1) | Key before → after / settling observations |
|---|---|---|---|---|
| Capacitor disconnect (Phase A start) | mean PCC phase current (AC block); hysteresis step: sustained mean PCC current <1.5 A after baseline ~6.8 A | 2026-12-22T11:16:26.989199+00:00 to 2026-12-22T11:16:28.986462+00:00 (midpoint 2026-12-22T11:16:27.987831+00:00) | 2026-12-22T12:16:26.989199+01:00 to 2026-12-22T12:16:28.986462+01:00 | mean PCC current 6.85 → 3.78 (partial cycle) → 0.38 A; LOAD/EPS later settles 190→20→10→0 W |
| Bulbs connected (Phase B start) | LOAD/EPS active power total (0x0504); first sustained LOAD/EPS total >=50 W after capacitor-off low-load interval; settled at 90 W | 2026-12-22T11:17:59.264389+00:00 to 2026-12-22T11:18:00.254610+00:00 (midpoint 2026-12-22T11:17:59.759499+00:00) | 2026-12-22T12:17:59.264389+01:00 to 2026-12-22T12:18:00.254610+01:00 | LOAD/EPS 0 → 60 → 90 W (settled 11:18:01 UTC) |
| Bulbs removed (Phase C precursor) | LOAD/EPS active power total (0x0504); first sustained LOAD/EPS total <75 W after stable 90 W interval; settled at 0 W | 2026-12-22T11:21:11.050792+00:00 to 2026-12-22T11:21:12.041411+00:00 (midpoint 2026-12-22T11:21:11.546102+00:00) | 2026-12-22T12:21:11.050792+01:00 to 2026-12-22T12:21:12.041411+01:00 | LOAD/EPS 90 → 30 → 0 W (settled 11:21:14 UTC) |
| Capacitors reconnected (Phase C start) | mean PCC phase current (AC block); hysteresis step: sustained mean PCC current >3.5 A after low-current interval | 2026-12-22T11:21:26.004505+00:00 to 2026-12-22T11:21:27.825617+00:00 (midpoint 2026-12-22T11:21:26.915061+00:00) | 2026-12-22T12:21:26.004505+01:00 to 2026-12-22T12:21:27.825617+01:00 | mean PCC current 0.32 → 6.99 A; LOAD/EPS then 0→60→160→170 W |

Phase A load-settling steps detected after capacitor disconnect: [{"previous_w": null, "time": "2026-12-22T11:16:29.241225+00:00", "time_local": "2026-12-22T12:16:29.241225+01:00", "value_w": 20.0}, {"previous_w": 20.0, "time": "2026-12-22T11:17:03.253944+00:00", "time_local": "2026-12-22T12:17:03.253944+01:00", "value_w": 10.0}, {"previous_w": 10.0, "time": "2026-12-22T11:17:09.260755+00:00", "time_local": "2026-12-22T12:17:09.260755+01:00", "value_w": 0.0}]



**Interpretation of substeps.** After the capacitor-disconnect event, the
LOAD/EPS total register stepped `190 → 20` W at 11:16:29, `20 → 10` W at
11:17:03, and `10 → 0` W at 11:17:09 UTC, while PCC current had already fallen
to ~0.3–0.4 A. The 2 s-guarded Phase A window starts after the final load-off
step. At bulb connection, LOAD/EPS went `0 → 60 → 90` W in two consecutive
cycles; at bulb removal it went `90 → 30 → 0` W over ~3 s. At capacitor
reconnect, PCC current jumped first (`0.32 → 6.99` A at 11:21:27.826 UTC),
LOAD/EPS then went `0 → 60 → 160 → 170` W, battery briefly stayed near zero and
then stepped to +200 W at 11:21:30.956 UTC before settling; inverter total
first became clearly negative (−140 W) at 11:21:31.819 UTC and then settled
near −60 W. An 8 s guard after the capacitor-reconnect detection excludes the
overshoot transient from stable Phase C.

### Stable-phase windows

| Phase | UTC window | Vienna local window (CET) | Duration | Guard/notes |
|---|---|---|---:|---|
| Baseline (capacitor-connected, 5 min preceding requested window) | 2026-12-22T11:10:44.332557+00:00 to 2026-12-22T11:15:44.332557+00:00 | 2026-12-22T12:10:44.332557+01:00 to 2026-12-22T12:15:44.332557+01:00 | 300.000 s | Requested 5 min preceding primary window; all capacitor-connected. |
| Baseline (all preserved pre-experiment data) | 2026-12-22T10:40:01.763554+00:00 to 2026-12-22T11:16:24.989199+00:00 | 2026-12-22T11:40:01.763554+01:00 to 2026-12-22T12:16:24.989199+01:00 | 2183.226 s | All preserved pre-experiment data; context only. |
| Phase A (capacitors disconnected, no external loads) | 2026-12-22T11:17:11.260755+00:00 to 2026-12-22T11:17:58.254610+00:00 | 2026-12-22T12:17:11.260755+01:00 to 2026-12-22T12:17:58.254610+01:00 | 46.994 s | 2 s guards around last load-off step and bulb-on; 190→20→10→0 load settling excluded. |
| Phase B (capacitors disconnected, three 40 W nominal bulbs) | 2026-12-22T11:18:03.251972+00:00 to 2026-12-22T11:21:09.050792+00:00 | 2026-12-22T12:18:03.251972+01:00 to 2026-12-22T12:21:09.050792+01:00 | 185.799 s | 2 s guards around bulbs-on/off; stable LOAD/EPS 90 W. |
| Phase C (bulbs removed, capacitors reconnected) | 2026-12-22T11:21:35.825617+00:00 to 2026-12-22T11:25:44.332557+00:00 | 2026-12-22T12:21:35.825617+01:00 to 2026-12-22T12:25:44.332557+01:00 | 248.507 s | 8 s guard after capacitor reconnect excludes battery/inverter overshoot; extends to preservation cutoff. |
| Transition control (bulbs removed, capacitors still off) | 2026-12-22T11:21:16.038384+00:00 to 2026-12-22T11:21:24.004505+00:00 | 2026-12-22T12:21:16.038384+01:00 to 2026-12-22T12:21:24.004505+01:00 | 7.966 s | Short transition-control interval; bulbs off, capacitors still off; not a stable main phase. |



**Plot references (sanitized SVG):**
[Power overview](assets/labor-selfuse-rc-load-20261222/01_power_overview.svg),
[PCC/inverter currents](assets/labor-selfuse-rc-load-20261222/02_currents.svg),
[DC-bus voltage](assets/labor-selfuse-rc-load-20261222/03_dc_bus.svg),
[Energy balance and residual](assets/labor-selfuse-rc-load-20261222/04_energy_balance.svg).

The plots shade the baseline pre-5-min, Phase A, Phase B and Phase C windows
and mark the four detected transitions. They are generated offline from the
preserved bundle by the analysis script; they are not live dashboards.

## 3. Stable-phase statistics

### 3.1 Definitions, validity and masks

* Values are raw decoded catalogue fields; signs are preserved: battery power
  and current are **positive charging, negative discharging**; inverter AC
  active power is **positive AC output, negative AC-side draw**; PCC active
  power uses the preserved raw sign convention (near zero in this experiment);
  LOAD/EPS active power is consumption-positive.
* Derived values:
  * `Battery V×I = battery1_voltage × battery1_current`.
  * `Apparent phase (S) = AC phase voltage × phase current`; total apparent
    `S_total = Σ S_phase` (arithmetic phase sum).
  * `Calculated PF = signed active phase power / S_phase`; total PF uses
    reported active total divided by `S_total`.
  * `Estimated nonactive total = sqrt(max(0, S_total² − P_total²))` using the
    phase-sum apparent total; per-phase nonactive is `sqrt(max(0,S_phase²−P_phase²))`.
    These are **calculated estimates** from V×I, not reported reactive power.
  * `Residual P = battery1_power + inverter_active_power_total − PV_total`;
    `Residual V×I` replaces battery power by `battery1_voltage × battery1_current`.
  * `Inverter − PCC = inverter_active_power_total − pcc_active_power_total`.
* The reported inverter/PCC reactive totals and apparent totals are `0` in all
  cycles (catalogue `unvalidated_preserved` / capability-mask caveats); they
  are reported as raw zero values and not treated as true zero reactive power.
  Calculated apparent/PF/nonactive estimates are reported separately.
* Firmware masks recorded in preserved metadata/diagnostics: `general_capability_mask=0x000000000000001F`,
  `system_info_capability_mask=0x000000001FFFEFEF`, `config_battery_mask=0x0000000407FFFFFF`,
  `battery_totals_mask=0x0000038000000FFF`, `bms_system_mask=0x000000010FFFFFFF`,
  `energy_statistics_mask=0x000000000FFFFFFF`, `internal_measurement_mask=0x000001F80001FFFF`,
  `realtime_sysinfo_mask=0x3FFFFFC10581FFFF`, `remote_control_mask=0x000FFFFFFFFF0FFF`,
  `remote3_mask=0x000003FFFFFFFFFF`, `battery_block_mask=0x00000000000007FF`.
  Fields not present in a snapshot are left missing; no values are imputed.
* The BMS blocks are sparse (`diagnostics_bms` cadence ~seconds–minutes in this
  bundle; only one BMS snapshot falls inside the reconstructed experiment
  phases, during Phase B). Their semantics are `documented_unverified` and
  their decoded total voltage/current disagree with main battery telemetry
  (§3.4); they are preserved and reported raw but excluded from energy balance.

### 3.2 Cross-phase summary of key conditions

| Metric | Baseline pre-5min | Phase A | Phase B | Phase C |
|---|---:|---:|---:|---:|
| Battery P-register (W) | 28.36 ± 17.67 (n=298) | -38.30 ± 35.71 (n=47) | -158.42 ± 22.49 (n=183) | 77.67 ± 17.63 (n=249) |
| Battery V×I (W) | 31.12 ± 17.88 (n=298) | -40.36 ± 36.42 (n=47) | -161.42 ± 22.08 (n=183) | 80.36 ± 17.32 (n=249) |
| Battery current (A) | 0.08 ± 0.04 (n=298) | -0.10 ± 0.09 (n=47) | -0.40 ± 0.05 (n=183) | 0.20 ± 0.04 (n=249) |
| Inverter AC total (W) | -10.81 ± 14.19 (n=298) | 56.81 ± 30.51 (n=47) | 177.16 ± 24.42 (n=183) | -59.64 ± 17.33 (n=249) |
| LOAD/EPS total 0x0504 (W) | 193.05 ± 4.61 (n=298) | 0.00 ± 0.00 (n=47) | 90.00 ± 0.00 (n=183) | 161.08 ± 3.12 (n=249) |
| System load 0x04AF (W) | 0.67 ± 3.00 (n=298) | 57.23 ± 21.54 (n=47) | 176.72 ± 21.56 (n=183) | 0.00 ± 0.00 (n=249) |
| PCC active total (W) | -0.64 ± 7.15 (n=298) | -0.21 ± 16.74 (n=47) | 0.44 ± 8.18 (n=183) | 0.56 ± 5.79 (n=249) |
| PCC mean current (A) | 6.86 ± 0.01 (n=298) | 0.33 ± 0.02 (n=47) | 0.31 ± 0.02 (n=183) | 7.45 ± 0.01 (n=249) |
| Inverter mean current (A) | 0.65 ± 0.01 (n=298) | 0.66 ± 0.01 (n=47) | 0.70 ± 0.02 (n=183) | 0.68 ± 0.01 (n=249) |
| Battery voltage (V) | 406.16 ± 2.09 (n=298) | 405.06 ± 0.97 (n=47) | 403.72 ± 0.14 (n=183) | 405.76 ± 0.73 (n=249) |
| DC-bus total voltage (V) | 692.19 ± 2.27 (n=50) | 690.00 ± 2.11 (n=8) | 688.79 ± 1.03 (n=33) | 692.21 ± 1.18 (n=42) |
| Residual P-reg (W) | 17.55 ± 21.50 (n=298) | 18.51 ± 45.78 (n=47) | 18.74 ± 35.21 (n=183) | 18.03 ± 24.74 (n=249) |
| Residual V×I (W) | 20.32 ± 21.95 (n=298) | 16.45 ± 46.82 (n=47) | 15.74 ± 34.72 (n=183) | 20.72 ± 24.35 (n=249) |
| Battery SOC (%) | 79.00 ± 0.00 (n=298) | 79.00 ± 0.00 (n=47) | 79.00 ± 0.00 (n=183) | 79.00 ± 0.00 (n=249) |
| Operating state code | 2.00 ± 0.00 (n=170) | 2.00 ± 0.00 (n=47) | 2.00 ± 0.00 (n=180) | 2.00 ± 0.00 (n=237) |


### 3.3 Full per-phase statistics tables

Each table below reports sample count `n`, mean, median, minimum, maximum and
sample standard deviation (SD) computed over all cycles whose completed timestamp
falls in the stable phase window. Derived quantities are defined in §3.1.
A missing metric (`n=0`) is not fabricated; sparse auxiliary values are reported
separately in §3.4. The full machine-readable statistics are produced by
`research/measurement/analyze_labor_rc_experiment.py` in private evidence output
(`phase_stats.csv` and `labor_rc_experiment_summary.json`).



#### Baseline (capacitor-connected, 5 min preceding requested window)

UTC 2026-12-22T11:10:44.332557+00:00 to 2026-12-22T11:15:44.332557+00:00 (300.000 s); Vienna 2026-12-22T12:10:44.332557+01:00 to 2026-12-22T12:15:44.332557+01:00

| Metric | n | Mean | Median | Min | Max | Std (sample) |
|---|---:|---:|---:|---:|---:|---:|
| PV1 voltage (V) | 298 | 41.801 | 41.800 | 41.800 | 41.900 | 0.0082 |
| PV1 current (A) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV1 power (W) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 voltage (V) | 298 | 101.32 | 101.30 | 101.20 | 101.40 | 0.0714 |
| PV2 current (A) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 power (W) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV total power (W) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Battery voltage (V) | 298 | 406.16 | 405.50 | 399.10 | 414.50 | 2.088 |
| Battery current (A) | 298 | 0.0766 | 0.0700 | 0.0000 | 0.2400 | 0.0440 |
| Battery power register (W) | 298 | 28.356 | 30.000 | 0.0000 | 100.00 | 17.666 |
| Battery V×I (W) | 298 | 31.123 | 28.385 | 0.0000 | 98.256 | 17.884 |
| Battery P−V×I (W) | 298 | -2.768 | -2.436 | -9.668 | 3.720 | 3.260 |
| Battery SOC (%) | 298 | 79.000 | 79.000 | 79.000 | 79.000 | 0.0000 |
| Battery temperature (°C) | 298 | 23.000 | 23.000 | 23.000 | 23.000 | 0.0000 |
| Inverter AC P L1 (W) | 298 | -14.832 | -10.000 | -30.000 | 0.0000 | 6.627 |
| Inverter AC P L2 (W) | 298 | -5.336 | 0.0000 | -20.000 | 10.000 | 5.865 |
| Inverter AC P L3 (W) | 298 | 10.168 | 10.000 | -10.000 | 20.000 | 7.718 |
| Inverter AC P total (W) | 298 | -10.805 | -10.000 | -60.000 | 20.000 | 14.190 |
| Inverter reactive P total reported (var) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter apparent P total reported (VA) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter current L1 (A) | 298 | 0.6890 | 0.6900 | 0.6700 | 0.7300 | 0.0103 |
| Inverter current L2 (A) | 298 | 0.6344 | 0.6300 | 0.6100 | 0.6800 | 0.0133 |
| Inverter current L3 (A) | 298 | 0.6236 | 0.6200 | 0.6000 | 0.6600 | 0.0101 |
| Inverter current mean (A) | 298 | 0.6490 | 0.6467 | 0.6367 | 0.6833 | 0.0076 |
| AC voltage L1 (V) | 298 | 230.58 | 230.60 | 230.30 | 230.90 | 0.1354 |
| AC voltage L2 (V) | 298 | 231.45 | 231.50 | 230.80 | 231.90 | 0.2648 |
| AC voltage L3 (V) | 298 | 233.20 | 233.20 | 232.40 | 233.50 | 0.1702 |
| AC frequency (Hz) | 298 | 49.997 | 50.000 | 49.970 | 50.020 | 0.0116 |
| Inverter apparent L1 V×I (VA) | 298 | 158.88 | 159.05 | 154.37 | 168.41 | 2.352 |
| Inverter apparent L2 V×I (VA) | 298 | 146.82 | 145.97 | 141.28 | 157.15 | 3.007 |
| Inverter apparent L3 V×I (VA) | 298 | 145.41 | 144.65 | 139.98 | 153.98 | 2.364 |
| Inverter apparent total sum V×I (VA) | 298 | 451.11 | 449.66 | 442.63 | 475.03 | 5.291 |
| Inverter calculated PF L1 | 298 | -0.0932 | -0.0647 | -0.1912 | 0.0000 | 0.0412 |
| Inverter calculated PF L2 | 298 | -0.0361 | 0.0000 | -0.1373 | 0.0674 | 0.0396 |
| Inverter calculated PF L3 | 298 | 0.0703 | 0.0691 | -0.0649 | 0.1407 | 0.0533 |
| Inverter calculated PF total | 298 | -0.0239 | -0.0222 | -0.1263 | 0.0431 | 0.0312 |
| Inverter nonactive est L1 (var) | 298 | 158.05 | 157.85 | 153.07 | 165.72 | 2.217 |
| Inverter nonactive est L2 (var) | 298 | 146.61 | 145.91 | 141.28 | 156.83 | 2.932 |
| Inverter nonactive est L3 (var) | 298 | 144.85 | 144.30 | 139.62 | 153.65 | 2.587 |
| Inverter nonactive est total (var) | 298 | 450.76 | 449.42 | 442.24 | 471.22 | 5.118 |
| PCC AC P L1 (W) | 298 | -0.2013 | 0.0000 | -20.000 | 10.000 | 2.836 |
| PCC AC P L2 (W) | 298 | -0.4362 | 0.0000 | -20.000 | 10.000 | 3.405 |
| PCC AC P L3 (W) | 298 | 0.0000 | 0.0000 | -10.000 | 10.000 | 3.670 |
| PCC AC P total (W) | 298 | -0.6376 | 0.0000 | -50.000 | 20.000 | 7.149 |
| PCC reactive P total reported (var) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC apparent P total reported (VA) | 298 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC current L1 (A) | 298 | 6.919 | 6.920 | 6.850 | 6.950 | 0.0147 |
| PCC current L2 (A) | 298 | 6.758 | 6.760 | 6.700 | 6.790 | 0.0182 |
| PCC current L3 (A) | 298 | 6.906 | 6.920 | 6.850 | 6.940 | 0.0190 |
| PCC current mean (A) | 298 | 6.861 | 6.863 | 6.800 | 6.883 | 0.0110 |
| PCC apparent L1 V×I (VA) | 298 | 1595.50 | 1595.75 | 1577.56 | 1604.76 | 3.870 |
| PCC apparent L2 V×I (VA) | 298 | 1564.28 | 1564.94 | 1549.04 | 1573.92 | 5.676 |
| PCC apparent L3 V×I (VA) | 298 | 1610.54 | 1613.05 | 1594.68 | 1619.80 | 4.841 |
| PCC apparent total sum V×I (VA) | 298 | 4770.31 | 4771.70 | 4722.65 | 4787.79 | 9.531 |
| PCC calculated PF L1 | 298 | -0.0001 | 0.0000 | -0.0125 | 0.0063 | 0.0018 |
| PCC calculated PF L2 | 298 | -0.0003 | 0.0000 | -0.0128 | 0.0064 | 0.0022 |
| PCC calculated PF L3 | 298 | 0.0000 | 0.0000 | -0.0062 | 0.0063 | 0.0023 |
| PCC calculated PF total | 298 | -0.0001 | 0.0000 | -0.0105 | 0.0042 | 0.0015 |
| PCC nonactive est L1 (var) | 298 | 1595.49 | 1595.75 | 1577.56 | 1604.76 | 3.869 |
| PCC nonactive est L2 (var) | 298 | 1564.27 | 1564.94 | 1549.04 | 1573.92 | 5.676 |
| PCC nonactive est L3 (var) | 298 | 1610.53 | 1613.05 | 1594.68 | 1619.80 | 4.842 |
| PCC nonactive est total (var) | 298 | 4770.31 | 4771.70 | 4722.63 | 4787.78 | 9.530 |
| LOAD/EPS P L1 (W) | 298 | 52.483 | 50.000 | 50.000 | 60.000 | 4.328 |
| LOAD/EPS P L2 (W) | 298 | 70.604 | 70.000 | 70.000 | 80.000 | 2.386 |
| LOAD/EPS P L3 (W) | 298 | 70.000 | 70.000 | 70.000 | 70.000 | 0.0000 |
| LOAD/EPS P total (W) | 298 | 193.05 | 190.00 | 190.00 | 200.00 | 4.613 |
| System load 0x04AF (W) | 298 | 0.6711 | 0.0000 | 0.0000 | 30.000 | 2.996 |
| DC-bus total voltage (V) | 50 | 692.19 | 692.95 | 685.20 | 695.40 | 2.265 |
| Inverter operating state (code) | 170 | 2.000 | 2.000 | 2.000 | 2.000 | 0.0000 |
| Residual P_bat+P_inv−P_pv (W) | 298 | 17.550 | 20.000 | -50.000 | 70.000 | 21.502 |
| Residual V×I+P_inv−P_pv (W) | 298 | 20.318 | 20.570 | -48.027 | 73.080 | 21.946 |
| Inverter total − PCC total (W) | 298 | -10.168 | -10.000 | -50.000 | 20.000 | 13.244 |
| 0x04AF − (inverter−PCC) (W) | 298 | 10.839 | 10.000 | -20.000 | 60.000 | 13.269 |

#### Phase A (capacitors disconnected, no external loads)

UTC 2026-12-22T11:17:11.260755+00:00 to 2026-12-22T11:17:58.254610+00:00 (46.994 s); Vienna 2026-12-22T12:17:11.260755+01:00 to 2026-12-22T12:17:58.254610+01:00

| Metric | n | Mean | Median | Min | Max | Std (sample) |
|---|---:|---:|---:|---:|---:|---:|
| PV1 voltage (V) | 47 | 41.900 | 41.900 | 41.900 | 41.900 | 0.0000 |
| PV1 current (A) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV1 power (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 voltage (V) | 47 | 101.11 | 101.10 | 101.00 | 101.20 | 0.0510 |
| PV2 current (A) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 power (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV total power (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Battery voltage (V) | 47 | 405.06 | 404.70 | 403.80 | 407.00 | 0.9679 |
| Battery current (A) | 47 | -0.0998 | -0.0900 | -0.2800 | 0.0200 | 0.0901 |
| Battery power register (W) | 47 | -38.298 | -30.000 | -110.00 | 10.000 | 35.711 |
| Battery V×I (W) | 47 | -40.360 | -36.387 | -113.18 | 8.140 | 36.422 |
| Battery P−V×I (W) | 47 | 2.063 | 0.9600 | -8.134 | 8.308 | 3.730 |
| Battery SOC (%) | 47 | 79.000 | 79.000 | 79.000 | 79.000 | 0.0000 |
| Battery temperature (°C) | 47 | 23.000 | 23.000 | 23.000 | 23.000 | 0.0000 |
| Inverter AC P L1 (W) | 47 | 15.106 | 10.000 | 0.0000 | 40.000 | 10.606 |
| Inverter AC P L2 (W) | 47 | 13.617 | 10.000 | 0.0000 | 40.000 | 10.092 |
| Inverter AC P L3 (W) | 47 | 15.957 | 20.000 | 0.0000 | 40.000 | 10.766 |
| Inverter AC P total (W) | 47 | 56.809 | 60.000 | 10.000 | 140.00 | 30.511 |
| Inverter reactive P total reported (var) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter apparent P total reported (VA) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter current L1 (A) | 47 | 0.6779 | 0.6800 | 0.6500 | 0.7000 | 0.0116 |
| Inverter current L2 (A) | 47 | 0.6830 | 0.6800 | 0.6600 | 0.7200 | 0.0157 |
| Inverter current L3 (A) | 47 | 0.6121 | 0.6100 | 0.5900 | 0.6400 | 0.0114 |
| Inverter current mean (A) | 47 | 0.6577 | 0.6567 | 0.6367 | 0.6800 | 0.0108 |
| AC voltage L1 (V) | 47 | 231.01 | 231.00 | 230.60 | 231.40 | 0.1489 |
| AC voltage L2 (V) | 47 | 231.31 | 231.30 | 230.60 | 231.70 | 0.2216 |
| AC voltage L3 (V) | 47 | 233.28 | 233.30 | 232.80 | 233.50 | 0.1659 |
| AC frequency (Hz) | 47 | 49.997 | 50.000 | 49.990 | 50.010 | 0.0062 |
| Inverter apparent L1 V×I (VA) | 47 | 156.60 | 157.08 | 150.22 | 161.70 | 2.681 |
| Inverter apparent L2 V×I (VA) | 47 | 157.98 | 157.35 | 152.72 | 166.03 | 3.548 |
| Inverter apparent L3 V×I (VA) | 47 | 142.80 | 142.31 | 137.71 | 149.25 | 2.655 |
| Inverter apparent total sum V×I (VA) | 47 | 457.38 | 456.62 | 442.89 | 473.03 | 7.547 |
| Inverter calculated PF L1 | 47 | 0.0961 | 0.0647 | 0.0000 | 0.2474 | 0.0670 |
| Inverter calculated PF L2 | 47 | 0.0856 | 0.0645 | 0.0000 | 0.2471 | 0.0629 |
| Inverter calculated PF L3 | 47 | 0.1109 | 0.1383 | 0.0000 | 0.2680 | 0.0740 |
| Inverter calculated PF total | 47 | 0.1237 | 0.1302 | 0.0219 | 0.2961 | 0.0653 |
| Inverter nonactive est L1 (var) | 47 | 155.52 | 155.80 | 148.88 | 161.39 | 2.484 |
| Inverter nonactive est L2 (var) | 47 | 157.08 | 156.83 | 151.61 | 164.82 | 3.280 |
| Inverter nonactive est L3 (var) | 47 | 141.51 | 141.84 | 137.71 | 146.70 | 2.142 |
| Inverter nonactive est total (var) | 47 | 452.85 | 451.00 | 442.78 | 470.38 | 6.411 |
| PCC AC P L1 (W) | 47 | -1.064 | 0.0000 | -10.000 | 10.000 | 5.983 |
| PCC AC P L2 (W) | 47 | -0.6383 | 0.0000 | -10.000 | 10.000 | 6.045 |
| PCC AC P L3 (W) | 47 | 1.489 | 0.0000 | -10.000 | 20.000 | 5.890 |
| PCC AC P total (W) | 47 | -0.2128 | 0.0000 | -30.000 | 40.000 | 16.745 |
| PCC reactive P total reported (var) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC apparent P total reported (VA) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC current L1 (A) | 47 | 0.3226 | 0.3100 | 0.2900 | 0.3600 | 0.0197 |
| PCC current L2 (A) | 47 | 0.3123 | 0.3100 | 0.2800 | 0.3600 | 0.0201 |
| PCC current L3 (A) | 47 | 0.3609 | 0.3600 | 0.3100 | 0.3900 | 0.0169 |
| PCC current mean (A) | 47 | 0.3319 | 0.3267 | 0.2967 | 0.3700 | 0.0171 |
| PCC apparent L1 V×I (VA) | 47 | 74.515 | 71.641 | 66.990 | 83.196 | 4.564 |
| PCC apparent L2 V×I (VA) | 47 | 72.250 | 71.734 | 64.736 | 83.268 | 4.670 |
| PCC apparent L3 V×I (VA) | 47 | 84.181 | 84.024 | 72.261 | 90.987 | 3.967 |
| PCC apparent total sum V×I (VA) | 47 | 230.95 | 227.36 | 206.31 | 257.38 | 11.940 |
| PCC calculated PF L1 | 47 | -0.0137 | 0.0000 | -0.1396 | 0.1493 | 0.0785 |
| PCC calculated PF L2 | 47 | -0.0086 | 0.0000 | -0.1395 | 0.1495 | 0.0817 |
| PCC calculated PF L3 | 47 | 0.0171 | 0.0000 | -0.1191 | 0.2256 | 0.0687 |
| PCC calculated PF total | 47 | -0.0010 | 0.0000 | -0.1320 | 0.1597 | 0.0710 |
| PCC nonactive est L1 (var) | 47 | 74.277 | 71.641 | 66.239 | 83.160 | 4.473 |
| PCC nonactive est L2 (var) | 47 | 72.005 | 71.703 | 64.736 | 82.665 | 4.579 |
| PCC nonactive est L3 (var) | 47 | 83.969 | 84.024 | 72.261 | 90.987 | 3.898 |
| PCC nonactive est total (var) | 47 | 230.36 | 227.31 | 206.31 | 255.62 | 11.713 |
| LOAD/EPS P L1 (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| LOAD/EPS P L2 (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| LOAD/EPS P L3 (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| LOAD/EPS P total (W) | 47 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| System load 0x04AF (W) | 47 | 57.234 | 50.000 | 20.000 | 110.00 | 21.539 |
| DC-bus total voltage (V) | 8 | 690.00 | 689.55 | 687.50 | 694.30 | 2.109 |
| Inverter operating state (code) | 47 | 2.000 | 2.000 | 2.000 | 2.000 | 0.0000 |
| Residual P_bat+P_inv−P_pv (W) | 47 | 18.511 | 20.000 | -80.000 | 140.00 | 45.777 |
| Residual V×I+P_inv−P_pv (W) | 47 | 16.448 | 18.134 | -83.176 | 144.06 | 46.820 |
| Inverter total − PCC total (W) | 47 | 57.021 | 60.000 | -10.000 | 140.00 | 29.849 |
| 0x04AF − (inverter−PCC) (W) | 47 | 0.2128 | 0.0000 | -60.000 | 60.000 | 25.917 |

#### Phase B (capacitors disconnected, three 40 W nominal bulbs)

UTC 2026-12-22T11:18:03.251972+00:00 to 2026-12-22T11:21:09.050792+00:00 (185.799 s); Vienna 2026-12-22T12:18:03.251972+01:00 to 2026-12-22T12:21:09.050792+01:00

| Metric | n | Mean | Median | Min | Max | Std (sample) |
|---|---:|---:|---:|---:|---:|---:|
| PV1 voltage (V) | 183 | 41.836 | 41.800 | 41.800 | 41.900 | 0.0480 |
| PV1 current (A) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV1 power (W) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 voltage (V) | 183 | 100.95 | 100.90 | 100.80 | 101.10 | 0.0838 |
| PV2 current (A) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 power (W) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV total power (W) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Battery voltage (V) | 183 | 403.72 | 403.70 | 403.50 | 404.20 | 0.1390 |
| Battery current (A) | 183 | -0.3998 | -0.4000 | -0.5500 | -0.2900 | 0.0548 |
| Battery power register (W) | 183 | -158.42 | -160.00 | -220.00 | -110.00 | 22.488 |
| Battery V×I (W) | 183 | -161.42 | -161.48 | -221.93 | -117.10 | 22.084 |
| Battery P−V×I (W) | 183 | 3.002 | 3.444 | -2.869 | 9.554 | 3.109 |
| Battery SOC (%) | 183 | 79.000 | 79.000 | 79.000 | 79.000 | 0.0000 |
| Battery temperature (°C) | 183 | 23.016 | 23.000 | 23.000 | 26.000 | 0.2218 |
| Inverter AC P L1 (W) | 183 | 53.825 | 50.000 | 30.000 | 80.000 | 8.556 |
| Inverter AC P L2 (W) | 183 | 54.098 | 50.000 | 30.000 | 90.000 | 9.897 |
| Inverter AC P L3 (W) | 183 | 59.344 | 60.000 | 40.000 | 90.000 | 8.932 |
| Inverter AC P total (W) | 183 | 177.16 | 180.00 | 120.00 | 270.00 | 24.419 |
| Inverter reactive P total reported (var) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter apparent P total reported (VA) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter current L1 (A) | 183 | 0.7043 | 0.7000 | 0.6700 | 0.7800 | 0.0186 |
| Inverter current L2 (A) | 183 | 0.7272 | 0.7200 | 0.6900 | 0.8200 | 0.0195 |
| Inverter current L3 (A) | 183 | 0.6550 | 0.6500 | 0.6200 | 0.7400 | 0.0176 |
| Inverter current mean (A) | 183 | 0.6955 | 0.6900 | 0.6700 | 0.7800 | 0.0155 |
| AC voltage L1 (V) | 183 | 230.94 | 231.00 | 230.30 | 231.40 | 0.2742 |
| AC voltage L2 (V) | 183 | 230.73 | 230.70 | 230.40 | 231.20 | 0.1967 |
| AC voltage L3 (V) | 183 | 232.86 | 232.80 | 232.20 | 233.40 | 0.2567 |
| AC frequency (Hz) | 183 | 50.006 | 50.010 | 49.980 | 50.030 | 0.0094 |
| Inverter apparent L1 V×I (VA) | 183 | 162.65 | 161.77 | 154.84 | 180.34 | 4.235 |
| Inverter apparent L2 V×I (VA) | 183 | 167.77 | 166.25 | 159.11 | 189.34 | 4.484 |
| Inverter apparent L3 V×I (VA) | 183 | 152.53 | 151.45 | 144.52 | 172.64 | 4.089 |
| Inverter apparent total sum V×I (VA) | 183 | 482.96 | 479.74 | 465.62 | 542.32 | 10.848 |
| Inverter calculated PF L1 | 183 | 0.3305 | 0.3179 | 0.1778 | 0.4806 | 0.0488 |
| Inverter calculated PF L2 | 183 | 0.3215 | 0.3051 | 0.1834 | 0.4753 | 0.0524 |
| Inverter calculated PF L3 | 183 | 0.3882 | 0.3963 | 0.2598 | 0.5213 | 0.0508 |
| Inverter calculated PF total | 183 | 0.3661 | 0.3736 | 0.2556 | 0.4979 | 0.0441 |
| Inverter nonactive est L1 (var) | 183 | 153.26 | 153.78 | 145.24 | 166.01 | 4.043 |
| Inverter nonactive est L2 (var) | 183 | 158.54 | 158.40 | 151.05 | 168.05 | 3.066 |
| Inverter nonactive est L3 (var) | 183 | 140.26 | 139.69 | 134.24 | 148.69 | 2.737 |
| Inverter nonactive est total (var) | 183 | 448.71 | 447.68 | 432.20 | 477.93 | 6.966 |
| PCC AC P L1 (W) | 183 | -0.9836 | 0.0000 | -10.000 | 10.000 | 3.334 |
| PCC AC P L2 (W) | 183 | -0.2186 | 0.0000 | -20.000 | 10.000 | 3.773 |
| PCC AC P L3 (W) | 183 | 1.639 | 0.0000 | 0.0000 | 10.000 | 3.712 |
| PCC AC P total (W) | 183 | 0.4372 | 0.0000 | -30.000 | 30.000 | 8.176 |
| PCC reactive P total reported (var) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC apparent P total reported (VA) | 183 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC current L1 (A) | 183 | 0.2975 | 0.2900 | 0.2400 | 0.3700 | 0.0233 |
| PCC current L2 (A) | 183 | 0.2814 | 0.2800 | 0.2200 | 0.3600 | 0.0193 |
| PCC current L3 (A) | 183 | 0.3391 | 0.3400 | 0.3100 | 0.4100 | 0.0238 |
| PCC current mean (A) | 183 | 0.3060 | 0.3000 | 0.2633 | 0.3800 | 0.0200 |
| PCC apparent L1 V×I (VA) | 183 | 68.715 | 66.990 | 55.296 | 85.581 | 5.402 |
| PCC apparent L2 V×I (VA) | 183 | 64.920 | 64.624 | 50.688 | 83.052 | 4.461 |
| PCC apparent L3 V×I (VA) | 183 | 78.961 | 79.050 | 72.106 | 95.653 | 5.592 |
| PCC apparent total sum V×I (VA) | 183 | 212.60 | 208.78 | 182.83 | 264.21 | 13.954 |
| PCC calculated PF L1 | 183 | -0.0133 | 0.0000 | -0.1493 | 0.1398 | 0.0454 |
| PCC calculated PF L2 | 183 | -0.0034 | 0.0000 | -0.2790 | 0.1549 | 0.0546 |
| PCC calculated PF L3 | 183 | 0.0202 | 0.0000 | 0.0000 | 0.1386 | 0.0459 |
| PCC calculated PF total | 183 | 0.0022 | 0.0000 | -0.1349 | 0.1336 | 0.0368 |
| PCC nonactive est L1 (var) | 183 | 68.633 | 66.990 | 55.296 | 85.581 | 5.332 |
| PCC nonactive est L2 (var) | 183 | 64.816 | 64.596 | 50.688 | 83.052 | 4.370 |
| PCC nonactive est L3 (var) | 183 | 78.859 | 78.449 | 71.441 | 95.653 | 5.557 |
| PCC nonactive est total (var) | 183 | 212.45 | 208.71 | 182.83 | 264.21 | 13.852 |
| LOAD/EPS P L1 (W) | 183 | 30.000 | 30.000 | 30.000 | 30.000 | 0.0000 |
| LOAD/EPS P L2 (W) | 183 | 30.000 | 30.000 | 30.000 | 30.000 | 0.0000 |
| LOAD/EPS P L3 (W) | 183 | 30.000 | 30.000 | 30.000 | 30.000 | 0.0000 |
| LOAD/EPS P total (W) | 183 | 90.000 | 90.000 | 90.000 | 90.000 | 0.0000 |
| System load 0x04AF (W) | 183 | 176.72 | 180.00 | 120.00 | 250.00 | 21.564 |
| DC-bus total voltage (V) | 33 | 688.79 | 688.70 | 686.60 | 690.80 | 1.025 |
| Inverter operating state (code) | 180 | 2.000 | 2.000 | 2.000 | 2.000 | 0.0000 |
| Residual P_bat+P_inv−P_pv (W) | 183 | 18.743 | 20.000 | -90.000 | 130.00 | 35.208 |
| Residual V×I+P_inv−P_pv (W) | 183 | 15.741 | 16.680 | -91.925 | 124.56 | 34.722 |
| Inverter total − PCC total (W) | 183 | 176.72 | 180.00 | 120.00 | 250.00 | 23.327 |
| 0x04AF − (inverter−PCC) (W) | 183 | 0.0000 | 0.0000 | -30.000 | 40.000 | 10.742 |

#### Phase C (bulbs removed, capacitors reconnected)

UTC 2026-12-22T11:21:35.825617+00:00 to 2026-12-22T11:25:44.332557+00:00 (248.507 s); Vienna 2026-12-22T12:21:35.825617+01:00 to 2026-12-22T12:25:44.332557+01:00

| Metric | n | Mean | Median | Min | Max | Std (sample) |
|---|---:|---:|---:|---:|---:|---:|
| PV1 voltage (V) | 249 | 41.746 | 41.700 | 41.700 | 41.800 | 0.0499 |
| PV1 current (A) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV1 power (W) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 voltage (V) | 249 | 101.20 | 101.20 | 100.80 | 101.30 | 0.1012 |
| PV2 current (A) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV2 power (W) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PV total power (W) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Battery voltage (V) | 249 | 405.76 | 405.70 | 402.10 | 410.80 | 0.7260 |
| Battery current (A) | 249 | 0.1980 | 0.2000 | 0.0500 | 0.2900 | 0.0426 |
| Battery power register (W) | 249 | 77.671 | 80.000 | 20.000 | 120.00 | 17.626 |
| Battery V×I (W) | 249 | 80.362 | 81.100 | 20.385 | 118.75 | 17.319 |
| Battery P−V×I (W) | 249 | -2.691 | -2.972 | -9.276 | 2.936 | 3.019 |
| Battery SOC (%) | 249 | 79.000 | 79.000 | 79.000 | 79.000 | 0.0000 |
| Battery temperature (°C) | 249 | 23.000 | 23.000 | 23.000 | 23.000 | 0.0000 |
| Inverter AC P L1 (W) | 249 | 25.060 | 20.000 | 10.000 | 40.000 | 6.164 |
| Inverter AC P L2 (W) | 249 | -74.980 | -80.000 | -90.000 | -50.000 | 6.847 |
| Inverter AC P L3 (W) | 249 | -9.518 | -10.000 | -20.000 | 0.0000 | 7.168 |
| Inverter AC P total (W) | 249 | -59.639 | -60.000 | -90.000 | -10.000 | 17.328 |
| Inverter reactive P total reported (var) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter apparent P total reported (VA) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Inverter current L1 (A) | 249 | 0.6541 | 0.6600 | 0.6300 | 0.6900 | 0.0100 |
| Inverter current L2 (A) | 249 | 0.7717 | 0.7700 | 0.7400 | 0.8000 | 0.0131 |
| Inverter current L3 (A) | 249 | 0.6061 | 0.6000 | 0.5800 | 0.6400 | 0.0120 |
| Inverter current mean (A) | 249 | 0.6773 | 0.6767 | 0.6667 | 0.6933 | 0.0055 |
| AC voltage L1 (V) | 249 | 230.70 | 230.60 | 230.20 | 231.30 | 0.2510 |
| AC voltage L2 (V) | 249 | 231.58 | 231.60 | 231.00 | 232.00 | 0.2117 |
| AC voltage L3 (V) | 249 | 232.79 | 232.80 | 232.20 | 233.20 | 0.1932 |
| AC frequency (Hz) | 249 | 50.008 | 50.010 | 49.980 | 50.020 | 0.0083 |
| Inverter apparent L1 V×I (VA) | 249 | 150.91 | 152.06 | 145.28 | 159.05 | 2.245 |
| Inverter apparent L2 V×I (VA) | 249 | 178.71 | 178.41 | 171.01 | 185.28 | 3.032 |
| Inverter apparent L3 V×I (VA) | 249 | 141.11 | 139.86 | 135.20 | 148.67 | 2.761 |
| Inverter apparent total sum V×I (VA) | 249 | 470.72 | 470.47 | 462.55 | 481.54 | 3.885 |
| Inverter calculated PF L1 | 249 | 0.1659 | 0.1356 | 0.0657 | 0.2709 | 0.0401 |
| Inverter calculated PF L2 | 249 | -0.4192 | -0.4322 | -0.4984 | -0.2924 | 0.0334 |
| Inverter calculated PF L3 | 249 | -0.0671 | -0.0715 | -0.1434 | 0.0000 | 0.0501 |
| Inverter calculated PF total | 249 | -0.1266 | -0.1276 | -0.1915 | -0.0211 | 0.0364 |
| Inverter nonactive est L1 (var) | 249 | 148.68 | 149.08 | 142.13 | 153.93 | 2.241 |
| Inverter nonactive est L2 (var) | 249 | 162.09 | 161.88 | 156.54 | 168.70 | 2.267 |
| Inverter nonactive est L3 (var) | 249 | 140.61 | 139.80 | 135.20 | 147.32 | 2.584 |
| Inverter nonactive est total (var) | 249 | 466.61 | 466.62 | 459.92 | 476.42 | 3.527 |
| PCC AC P L1 (W) | 249 | 0.4016 | 0.0000 | -10.000 | 10.000 | 2.342 |
| PCC AC P L2 (W) | 249 | -0.2410 | 0.0000 | -10.000 | 10.000 | 2.529 |
| PCC AC P L3 (W) | 249 | 0.4016 | 0.0000 | -10.000 | 10.000 | 2.811 |
| PCC AC P total (W) | 249 | 0.5622 | 0.0000 | -20.000 | 30.000 | 5.793 |
| PCC reactive P total reported (var) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC apparent P total reported (VA) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| PCC current L1 (A) | 249 | 7.497 | 7.500 | 7.460 | 7.570 | 0.0196 |
| PCC current L2 (A) | 249 | 7.554 | 7.550 | 7.510 | 7.600 | 0.0158 |
| PCC current L3 (A) | 249 | 7.287 | 7.280 | 7.230 | 7.330 | 0.0172 |
| PCC current mean (A) | 249 | 7.446 | 7.443 | 7.420 | 7.493 | 0.0128 |
| PCC apparent L1 V×I (VA) | 249 | 1729.55 | 1728.75 | 1718.04 | 1747.91 | 5.999 |
| PCC apparent L2 V×I (VA) | 249 | 1749.33 | 1749.34 | 1734.81 | 1761.68 | 4.680 |
| PCC apparent L3 V×I (VA) | 249 | 1696.27 | 1695.51 | 1680.25 | 1708.62 | 4.979 |
| PCC apparent total sum V×I (VA) | 249 | 5175.15 | 5173.61 | 5149.98 | 5207.62 | 11.814 |
| PCC calculated PF L1 | 249 | 0.0002 | 0.0000 | -0.0058 | 0.0058 | 0.0014 |
| PCC calculated PF L2 | 249 | -0.0001 | 0.0000 | -0.0057 | 0.0058 | 0.0014 |
| PCC calculated PF L3 | 249 | 0.0002 | 0.0000 | -0.0059 | 0.0059 | 0.0017 |
| PCC calculated PF total | 249 | 0.0001 | 0.0000 | -0.0039 | 0.0058 | 0.0011 |
| PCC nonactive est L1 (var) | 249 | 1729.55 | 1728.75 | 1718.04 | 1747.91 | 5.999 |
| PCC nonactive est L2 (var) | 249 | 1749.33 | 1749.34 | 1734.81 | 1761.68 | 4.680 |
| PCC nonactive est L3 (var) | 249 | 1696.27 | 1695.51 | 1680.25 | 1708.62 | 4.979 |
| PCC nonactive est total (var) | 249 | 5175.15 | 5173.61 | 5149.94 | 5207.62 | 11.815 |
| LOAD/EPS P L1 (W) | 249 | 110.00 | 110.00 | 110.00 | 110.00 | 0.0000 |
| LOAD/EPS P L2 (W) | 249 | 10.000 | 10.000 | 10.000 | 10.000 | 0.0000 |
| LOAD/EPS P L3 (W) | 249 | 41.084 | 40.000 | 40.000 | 50.000 | 3.116 |
| LOAD/EPS P total (W) | 249 | 161.08 | 160.00 | 160.00 | 170.00 | 3.116 |
| System load 0x04AF (W) | 249 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| DC-bus total voltage (V) | 42 | 692.21 | 692.30 | 686.30 | 694.00 | 1.184 |
| Inverter operating state (code) | 237 | 2.000 | 2.000 | 2.000 | 2.000 | 0.0000 |
| Residual P_bat+P_inv−P_pv (W) | 249 | 18.032 | 20.000 | -70.000 | 90.000 | 24.735 |
| Residual V×I+P_inv−P_pv (W) | 249 | 20.724 | 21.100 | -69.615 | 89.836 | 24.351 |
| Inverter total − PCC total (W) | 249 | -60.201 | -60.000 | -120.00 | -10.000 | 17.608 |
| 0x04AF − (inverter−PCC) (W) | 249 | 60.201 | 60.000 | 10.000 | 120.00 | 17.608 |


### 3.4 Sparse auxiliary diagnostics, BMS, faults and converter availability

### Sparse internal / BMS diagnostics

| Snapshot (UTC / local) | Kind / parameter | Values (raw words → decoded) | Notes |
|---|---|---|---|
| 2026-12-22T10:37:31–11:00:22 UTC (11:37–12:00 local) | diagnostics_internal (5 snapshot pairs) | pos bus 345.5–346.3 V; neg bus 345.4–346.4 V; balance current 0 A (raw 0); leakage 2 mA; LLC/buck-boost 0 | Pre-window/baseline archive, not within requested 5-min baseline; half-bus balance ≤0.1 V |
| 2026-12-22T11:21:31.422 UTC (12:21:31.422 local) | diagnostics_internal_a/b | pos 347.0 V (raw 3470); neg 346.9 V (raw 3469); balance current 0 A (raw 0); leakage 2 mA (raw 2); dc currents R/S/T −19/+33/−73 mA; dc voltages 81/97/137 mV; LLC 0 V; buck/boost 0 A | During Phase C transition guard (after caps-on detection, before stable C start); no internal snapshot inside stable A/B/C windows |
| 2026-12-22T11:00:41 UTC (12:00:41 local) | diagnostics_bms latest before experiment | capacity 835%; total voltage raw 518 → 51.8 V; total current raw 0 → 0.0 A; cell avg temp raw 23 → 2.3 °C; SOC 84%; SOH 100%; protection 0/0; alarms 0 | Baseline-context snapshot; no BMS snapshot inside 5-min baseline/A/C stable windows |
| 2026-12-22T11:20:36 UTC (12:20:36 local) | diagnostics_bms during Phase B | capacity 834%; total voltage raw 515 → 51.5 V; total current raw 65326 (signed −210) → −21.0 A; cell avg temp raw 23 → 2.3 °C; SOC 84%; SOH 100%; protection 0/0; alarms 0 | Sparse BMS block semantics unverified; values inconsistent with main battery ~403.7 V / −0.4 A; not used for energy balance |
| 11:20:29 UTC (Phase B) and all pre-window fault snapshots | diagnostics_fault_status (49 pairs / 98 blocks) | all 30 fault words = 0 raw; no nonzero words | No inverter fault indication in preserved snapshots; supported-map coverage caveat |
| all snapshots in window | diagnostics_energy_storage_mode (36) | value 0 (Self-use) every time | No mode change; passive setpoints all (0,0,0) W |



**Converter/channel visibility.** No direct converter-channel state, hidden
`F146/F14E` allocation array or DS-internal flag is exposed in Modbus
telemetry. Available availability/status evidence in this bundle is confined
to `inverter_operating_state=2` (grid-connected/on-grid code in the observed
samples), `energy_storage_mode=0` (Self-use), all-zero supported fault words,
BMS alarms/protection zero, BMS online groups 3, and the masks above. BMS
configuration/limits metadata show battery configured max charge/discharge
14.0 A, battery rated voltage 450 V, configured capacity 200 Ah, BMS version
10012, hardware V001, DSP master/slave and communication chip V112351. These
do not identify internal converter channel availability.

## 4. Answers to specific questions

### A. Apparent self-consumption without capacitors and without loads (Phase A)

In stable Phase A (`11:17:11–11:17:58 UTC`, 47 cycles), LOAD/EPS total was
exactly **0.00 W** on every cycle, PCC active total was **−0.21 ± 16.74 W**
(median 0 W), and PCC mean current was **0.33 ± 0.02 A**. The DC battery
reported **−38.30 ± 35.71 W** (V×I **−40.36 W**; current −0.100 A), while
inverter AC total reported **+56.81 ± 30.51 W** and system load `0x04AF`
reported **57.23 ± 21.54 W**. Thus the measured battery-side standby draw was
about **38–40 W DC**, with an AC-side apparent inverter reading of about
**57 W**; the +18.5 W residual between those channels prevents calling either
one an independent physical total. No capacitors and no external LOAD
consumers were connected, so the battery draw is the apparent inverter
self-consumption/standby load in this state. (Cycle-to-cycle standard
deviations are large relative to the means because the inverter reports
10 W quantised values that fluctuate cycle-to-cycle; the 47-cycle means are
the relevant condition averages.)

### B. Battery-power change when the nominal 120 W resistive load is connected

Phase B stable battery power was **−158.42 ± 22.49 W** versus Phase A
**−38.30 ± 35.71 W**: a change of **−120.12 W** in the P register and
**−121.06 W** in V×I (more discharge). Inverter AC total changed by
**+120.35 W** (+177.16 vs +56.81 W). LOAD/EPS total rose from 0 to **90 W**
only; system load `0x04AF` rose from **57.23 W** to **176.72 W** (+119.49 W).
Therefore the nominal 120 W bulb load produced a measured battery/inverter
active-power step of about **120 W**, in agreement with the nominal total
within the observed measurement uncertainty, even though the LOAD/EPS
register reported only 90 W. The actual bulbs must not be assumed exactly
120 W; the independent measured battery/inverter step is the stronger
quantity here.

### C. Does `0x04AF` correctly represent the resistive load?

**No, not as an absolute external resistive-load register.** Observed cycle
means and timing show `0x04AF` behaves as an **unsigned/clamped
inverter-minus-PCC partition** rather than `0x0504` LOAD/EPS:

* Phase A (no LOAD): `0x04AF` = **57.23 W**, equal to inverter total − PCC =
  **57.02 W**; it contains the ~57 W no-load inverter/standby AC-side term.
* Phase B (bulbs): `0x04AF` = **176.72 W**, exactly equal to inverter total −
  PCC = **176.72 W**; the *increment* from Phase A is **+119.49 W**, tracking
  the added ~120 W load, whereas `0x0504` reports **90 W** absolute.
* Phase C (capacitors, no bulbs): inverter − PCC = **−60.20 W**; `0x04AF` is
  **0.00 W in 249/249 cycles** (clamped at zero).
* Baseline pre-5min: inverter − PCC = **−10.17 W**; `0x04AF` mean **0.67 W**
  (zero in most cycles, occasional 10–30 W; within 10 W of `max(0, inv−PCC)`
  in 98.7% of cycles).

Thus `0x04AF` does not equal the external resistive load, does not subtract the
~57 W no-load contribution, and clamps negative values to zero; however its
**change** across Phase A→B (+119 W) is close to the measured ~120 W added
load and better than the 90 W absolute `0x0504` reading. This is an observed
arithmetic relation; at the time of this analysis the exact internal firmware
equation was not yet traced. **Resolved 2026-12-23:** the exact equation is
now traced in both firmwares as `max(0, inverter_total - PCC_phase_sum +
external_generation)`; see
[`register-0x04af-origin-control-relevance-20261223.md`](register-0x04af-origin-control-relevance-20261223.md).

### D. Battery-power change when capacitors are reconnected

Phase C stable battery power was **+77.67 ± 17.63 W** (V×I **+80.36 W**;
current **+0.198 ± 0.04 A**). Compared with:

* Phase A (capacitors off, no loads): **−38.30 W** → **+77.67 W**, change
  **+115.97 W** in the P register (**+120.72 W** V×I).
* Short post-bulb-removal/pre-reconnect control interval (bulbs off, caps still
  off): mean **−15.0 W** → **+77.67 W**, change **+92.67 W**.
* Baseline pre-5min (capacitors already connected, but a different pre-existing
  operating point): **+28.36 W** → **+77.67 W**, change **+49.31 W**.

Inverter AC total moved from **+56.81 W** in Phase A to **−59.64 W** in
Phase C. Reconnecting the capacitors therefore shifted the system from battery
discharge to substantial battery charging and changed the inverter from AC
output-positive to AC draw-negative.

### E. Does the inverter transition from battery discharge to charging after capacitor connection?

**Yes.** Capacitor reconnection was detected between **11:21:26.005 and
11:21:27.826 UTC** (Vienna 12:21:26.005–12:21:27.826) from the PCC-current jump
(0.32 → 6.99 A mean). Battery current was −0.06 A before the event, became
small-positive (+0.03 A, nominal +10 W) at 11:21:27.953, then jumped to
**+0.48 A / +200 W** at 11:21:30.956 before settling around +0.2 A / +78 W.
Inverter total first went clearly negative at 11:21:31.819 UTC (−140 W) and
then settled near −60 W. In stable Phase C, **100% of 249 cycles had positive
battery power**; Phase B had 0% positive and Phase A had 4.3% positive (two
cycles at +10 W, otherwise ≤0), Phase C is a persistent charging state through
the end of the preserved window. The response lag from detected capacitor
reconnection to clear charging/inverter-sign reversal is roughly 2–4 s plus
inverter control settling.

### F. Does the reported DC-bus voltage change significantly between conditions?

The total DC-bus voltage (`0x06CC`, 0.1 V quantised) remained in a narrow band:

| Phase | n | Mean (V) | Median (V) | Min (V) | Max (V) | SD (V) |
|---|---:|---:|---:|---:|---:|---:|
| Baseline pre-5min | 50 | 692.19 | 692.95 | 685.2 | 695.4 | 2.27 |
| Phase A | 8 | 690.00 | 689.55 | 687.5 | 694.3 | 2.11 |
| Phase B | 33 | 688.79 | 688.70 | 686.6 | 690.8 | 1.03 |
| Phase C | 42 | 692.21 | 692.30 | 686.3 | 694.0 | 1.18 |

The largest mean difference is Phase B vs Phase C: **−3.42 V** (Welch naive
SE 0.26 V, ~0.50% of ~690 V), while baseline vs Phase C differs by only
**+0.016 V** and Phase A vs Phase C by −2.21 V (n=8). The entire phase range is
685.2–695.4 V (~1.5%), within baseline variability. **Conclusion:** no
physically significant DC-bus voltage change between the capacitor/load
conditions; the small ~3.4 V downward shift in Phase B is not comparable to
the 100+ W AC/battery changes and is subject to sparse ~5 s sampling and
autocorrelation. The only sparse half-bus snapshot (11:21:31, during the Phase
C transition) reports **+bus 347.0 V, −bus 346.9 V** (sum 693.9 V, imbalance
0.1 V) and balance current **0 A**, consistent with a balanced bus.

### G. Does the reported PCC remain near zero throughout?

**Yes in reported active power, while reactive/current behavior changes
strongly.** Across the four stable windows, PCC active total means were
−0.64 W (baseline), −0.21 W (A), +0.44 W (B), +0.56 W (C); medians were 0 W in
all phases. Fractions within ±10 W / ±20 W were 95.6%/99.3% baseline, 63.8%/78.7%
Phase A (small n=47, noisier relative to 10 W bins), 90.7%/98.4% Phase B,
94.8%/99.2% Phase C. The mean PCC current changed dramatically:
**6.86 → 0.33 → 0.31 → 7.45 A** across baseline/A/B/C; calculated PCC
apparent power was ~4.77 kVA baseline and ~5.18 kVA Phase C, ~0.23 kVA in the
capacitor-off phases, with calculated PF near zero (~10⁻⁴–10⁻³) in all phases.
So reported PCC active power stayed near zero throughout, while the PCC
current/apparent/reactive exchange changed by orders of magnitude with
capacitor connection.

### H. Evidence of discrete converter activation thresholds or persistent internal state changes?

Observed evidence:

* **Persistent condition-dependent state:** Phase C is not a brief switching
  transient. After the 8 s guard, all 249 stable cycles (~248.5 s) show
  battery power > 0 (mean +77.67 W, current +0.198 A) and inverter total
  negative (mean −59.64 W), with LOAD/EPS 160–170 W and `0x04AF=0`. Phase A and
  B show the opposite battery/inverter regime until the next physical change.
* **Discrete values/steps:** power registers are 10 W quantised (battery,
  inverter, PCC, LOAD/EPS and `0x04AF`); the Phase B LOAD/EPS histogram is
  exactly `{90 W: 183}`, Phase C `{160 W: 222, 170 W: 27}`, Phase A `{0 W: 47}`,
  and baseline pre-5min `{190 W: 207, 200 W: 91}` (from raw histogram). Battery power and inverter total show
  discrete 10 W levels and large cycle-to-cycle swings (e.g., Phase C battery
  histogram has levels 20–120 W in 10 W bins; Phase B −220 to −110 W).
  Transition sequences include multi-cycle intermediate values
  (`190→20→10→0 W` load; `0→60→90 W`; `90→30→0 W`; `0→60→160→170 W`) and
  battery/inverter overshoot immediately after capacitor reconnect (+200 W
  battery, −140 W inverter).
* **Interpretation limitation:** these are externally visible quantised
  measurements and controller transients. The experiment has no internal
  converter/channel-state telemetry; whether a discrete internal channel
  activation threshold or hidden DS flag changed cannot be directly proven.
  The persistent Phase C regime is consistent with a controller/physical
  operating-state change, but the observed 10 W steps, sequential block timing
  and physical switching cannot be uniquely separated from hidden converter
  channel allocation. The constant ~18 W residual across all phases is not
  evidence for a capacitor-triggered internal threshold.

### I. Does the battery/inverter energy-balance residual depend on capacitor connection?

**No for the battery P-register residual within this experiment's
uncertainty.** Cycle-matched residual `R_dc = P_battery + P_inverter − P_pv`
was positive in every condition, with nearly identical means:

| Phase | Mean residual P-register (W) | SD (W) | n | Mean residual V×I (W) | SD (W) |
|---|---:|---:|---:|---:|---:|
| Baseline pre-5min | 17.55 | 21.50 | 298 | 20.32 | 21.95 |
| Phase A (caps off, no loads) | 18.51 | 45.78 | 47 | 16.45 | 46.82 |
| Phase B (caps off, bulbs) | 18.74 | 35.21 | 183 | 15.74 | 34.72 |
| Phase C (caps on, no bulbs) | 18.03 | 24.74 | 249 | 20.72 | 24.35 |

Pairwise P-register residual differences: Phase B−A **+0.23 W** (naive 95% CI
≈ [−13.8, +14.3]), Phase C−A **−0.48 W** (≈[−13.9, +13.0]), Phase C−baseline
**+0.48 W** (≈[−3.4, +4.4]). V×I residuals are 15.7–20.7 W; Phase C−A
**+4.28 W** (naive CI ≈[−9.4, +18.0]), baseline vs C +0.41 W. The V×I
residual is slightly higher when capacitors are connected, but the naive
uncertainty is large because both battery/inverter ripple and V×I current
quantisation (0.01 A ≈ 4.05 W at 405 V) are substantial; this experiment does
not resolve a capacitor-dependent residual shift. Crucially, the residual is
already present with capacitors disconnected and no external loads (Phase A),
so capacitor connection is **not necessary** for the residual. Never treat the
residual as an energy source; it is an unexplained difference among reported
channels (possible sensor/offset/boundary/measurement terms).

### J. Does the capacitor-connected condition reproduce previously observed Labor behavior?

**Yes qualitatively, but not identically in magnitude and the reconnected state
also differs from the pre-experiment capacitor-connected baseline.** Compare
the preserved earlier Labor passive window (documented in §9.17; Labor C:
battery +44.33 W, inverter −34.58 W, PCC active −12.03 W, LOAD/EPS 196.89 W,
`0x04AF`=0, DC bus 687.48 V, PCC currents 6.95/6.76/6.81 A) with new Phase C:

| Quantity | Prior Labor C (2026-12-21) | New Phase C (2026-12-22) |
|---|---:|---:|
| Battery P mean (W) | +44.33 | **+77.67** |
| Inverter AC total (W) | −34.58 | **−59.64** |
| PCC active total (W) | −12.03 | **+0.56** |
| LOAD/EPS total (W) | 196.89 | **161.08** |
| System load `0x04AF` (W) | 0.00 | **0.00** |
| DC bus (V) | 687.48 | **692.21** |
| PCC currents L1/L2/L3 (A) | 6.95 / 6.76 / 6.81 | **7.50 / 7.55 / 7.29** |
| Residual P-register (W) | +9.75 (window-specific; historical sustained mean +24–27 V×I) | **+18.03 (P); +20.72 (V×I)** |

Both regimes show the Labor signature: large PCC reactive current (~7 A) with
reported PCC active near zero, LOAD/EPS positive ~160–200 W despite no
external resistive load, `0x04AF=0`, negative inverter AC total, positive
zero-PV battery charging, and positive DC/AC residual. New Phase C has larger
battery charging and more negative inverter AC, lower LOAD/EPS, slightly higher
PCC currents and DC bus than the Dec-21 Labor C window. Also the
pre-experiment baseline in this run (capacitor-connected, LOAD/EPS 193 W,
battery +28.36 W, inverter −10.81 W, PCC currents 6.86 A) differs from Phase C
despite both nominally having capacitors connected; the nominal “capacitors
connected” state is therefore not a single unique operating point in this
dataset. Possible causes include physical reconnection/layout differences,
residual state/thermal/SOC conditions, or hidden converter/channel control
state; no claim of a unique cause is made.

## 5. Energy balance, integration and uncertainty

### Energy balance table

| Phase | Duration (s) | E_bat P-reg (Wh) | E_bat V×I (Wh) | E_inv (Wh) | E_PV (Wh) | E_res P-reg (Wh) | E_res V×I (Wh) | Mean residual P-reg (W) | Mean residual V×I (W) | Mean P−V×I (W) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline (capacitor-connected, 5 min preceding requested window) | 300.000 | 2.3623 | 2.5744 | -0.8986 | 0.0000 | 1.4637 | 1.6758 | 17.564 | 20.110 | -2.546 |
| Phase A (capacitors disconnected, no external loads) | 46.994 | -0.4986 | -0.5128 | 0.7276 | 0.0000 | 0.2290 | 0.2148 | 17.542 | 16.454 | 1.088 |
| Phase B (capacitors disconnected, three 40 W nominal bulbs) | 185.799 | -8.1122 | -8.2820 | 9.0755 | 0.0000 | 0.9634 | 0.7935 | 18.666 | 15.374 | 3.292 |
| Phase C (bulbs removed, capacitors reconnected) | 248.507 | 5.3440 | 5.5325 | -4.1036 | 0.0000 | 1.2404 | 1.4289 | 17.969 | 20.699 | -2.730 |

Note: battery P register and V×I energies are integrated separately on actual measurement timestamps; E_res = E_bat + E_inv − E_PV. Pointwise residual mean (cycle-matched) agrees: baseline 17.55 W, A 18.51 W, B 18.74 W, C 18.03 W.



**Calculation definition and checks.** Each channel was integrated by the
trapezoidal rule over actual measurement `response_received_at` timestamps
within the guarded phase window (no integration across gaps >5 s; all observed
phase gaps were ≤3.02 s; coverage is listed in private summary JSON). PV1/PV2
current and power were exactly 0 W in every phase; PV open-circuit voltages
were ~41.8 V (PV1) and ~101 V (PV2), so PV energy is 0 Wh. `R_dc` energy is
`E_battery + E_inverter − E_PV`; the pointwise cycle-matched residual mean
table agrees with the energy-derived mean within ~1 W. The energy values are
small because the stable intervals are minutes long; the mean residual power
is the meaningful comparison.

**Battery P-register versus V×I.** Mean differences `P_register − V×I` are
−2.55 W baseline, +1.09 W Phase A, +3.29 W Phase B, −2.73 W Phase C (sample SD
~3.0–3.7 W); integrated energy differences are −0.212 Wh, +0.014 Wh,
+0.170 Wh, −0.188 Wh respectively. These differences are consistent with
10 W power-register quantisation, 0.01 A battery-current quantisation
(~4.05 W per current LSB at ~405 V), 0.1 V voltage reporting and sequential
sampling; neither register is a calibrated independent energy meter.

**Uncertainty and sampling offsets.**
* Power registers are quantised in 10 W steps; a uniform half-bin uncertainty
  is ±5 W per sample before averaging, and 10 W differences of means are
  resolved only by averaging/repeated cycles.
* Battery V×I inherits ~4.05 W per 0.01 A current step; SOC/temperature are
  integer/low-resolution; DC bus is 0.1 V quantised.
* Blocks are read sequentially within each ~1 s cycle: median battery−AC
  offset +0.127 s, LOAD total−AC +0.255 s, PV−AC +0.063 s (max ~0.67–0.80 s).
  During rapid switching a cycle can mix pre/post states; guard windows exclude
  these transitions. In steady phases, sequential block timing can contribute
  to instantaneous P/inverter/PCC mismatch, but does not change the condition
  means systematically without a corresponding plant change
  (note Phase B: battery mean + inverter mean = +18.74 W residual; Phase A
  +18.51 W; Phase C +18.03 W; baseline +17.55 W).
* Cycle cadence is ~1.0 s with a few overrun/gap cycles; mean values have naive
  SEM = SD/√n (e.g., Phase B battery SEM ≈1.66 W, Phase C ≈1.12 W, baseline
  ≈1.02 W), but samples are autocorrelated and cycle-level noise is large
  (SD 17–46 W), so naive CIs understate serial-correlation uncertainty.
* Transient intervals excluded: capacitor disconnect mixed/settling cycles
  (11:16:27–11:17:11), bulb-on step (11:17:59–11:18:03), bulb-off
  (11:21:11–11:21:16), and capacitor-reconnect overshoot (11:21:27.826–11:21:35.826).
  Including or excluding one or two cycles shifts phase means by a few watts,
  not the ~120 W condition differences.

**Physical interpretation caution.** No PV energy is present. The battery's
reported +78 W charging in Phase C coincides with reported inverter AC draw
−60 W and reported PCC active ~0 W, leaving a ~+18 W reported residual; a
capacitor cannot supply real energy, and reported reactive current/apparent
power must not be converted into active energy. The residual is a measurement/
accounting question, not an energy source. Nominal bulb power (120 W) is close
to the measured battery/inverter step (~120 W) but is not substituted for
measured consumption.

## 6. Correlation with firmware findings through §9.18

**Observed behavior vs inferred internal state.**

1. **`0x04AF` system-load partition/clamping (internal equation resolved
   2026-12-23).** Observed relation across all phases: `0x04AF` equals
   `max(0, inverter total − PCC total)` in mean and within 10 W quantisation in
   98.7% baseline cycles and 100% Phase C cycles; Phase B mean is exactly
   `inverter−PCC` (176.72 W); Phase A mean is 57.23 W vs 57.02 W. When
   `inverter−PCC` is negative (baseline mean −10.17 W, Phase C −60.20 W),
   `0x04AF` reads 0 W. This directly supports the prior inference that `0x04AF`
   is a clamped/partitioned system-load variable rather than resistive
   LOAD/EPS. The later static trace in
   [`register-0x04af-origin-control-relevance-20261223.md`](register-0x04af-origin-control-relevance-20261223.md)
   confirms the exact formula `max(0, inverter_total - PCC_phase_sum +
   external_generation)` in both V120005 and V112351; it also explains why
   `0x04AF` failed to represent the 90 W `0x0504` load in Phase B and read zero
   in capacitor-connected charging Phase C.
2. **Hidden converter/channel allocation and minimum thresholds.** §9.18
   documented `bit9`/`bit7/F15E` helper override paths (upper/lower bound
   ±22,000, per-channel `F146/F14E`, F26 hysteresis), derating factor
   `8C6FE/8C3DC`, allocator `876AA/87BEB` limits `3CF/3CE@26/@28`, channel
   states 3/4 and per-channel factors/current references. None of these
   internal states is exposed in Modbus telemetry; this experiment cannot
   confirm whether a hidden flag/channel state changed at Phase C. What is
   observed is a persistent, condition-dependent transition from discharge to
   +78 W charging and −60 W inverter AC draw when capacitors are connected,
   plus ~120 W battery/inverter response to resistive bulbs. That is
   **consistent with** internal converter/control allocation or reactive/
   capacitive operating-mode behavior, but is not unique proof of a specific
   hidden channel activation or minimum threshold. The 10 W quantisation and
   multi-step transition values are consistent with discrete register output;
   no arbitrary internal threshold is inferred from them.
3. **DC-bus and active-power regulation.** Both capacitors on/off and ~120 W
   load changes leave reported total DC bus near 689–692 V (range 685–695 V),
   half-bus balanced (347.0/346.9 V) and balance current zero in the one
   transition snapshot. The persistent battery charging/discharging changes
   are therefore not explained by a significant DC-bus voltage shift in the
   reported data. This agrees with §9.12–§9.18 that DC-bus level alone does not
   identify the battery/AC residual or regulation state.
4. **Capacitive versus resistive loading.** Resistive bulbs produce positive
   LOAD/EPS (90 W register, ~120 W measured battery/inverter step), small PCC
   current (~0.31 A), negligible PCC apparent power (~0.2 kVA), positive
   inverter AC output ~177 W and battery discharge −158 W. Capacitors produce
   large PCC current (~7.45 A), huge calculated PCC apparent/nonactive power
   (~5.2 kVA), phantom LOAD/EPS ~161 W with zero `0x04AF`, negative inverter
   AC draw ~−60 W and battery charging +78 W; `0x04AF` clamps negative residual
   to zero. The residual is +18 W P-register in both cases (and all other
   phases), so the **capacitor condition changes the active-power operating
   point and residual-related V×I estimate only modestly, while it changes
   reactive/apparent current and LOAD/EPS reporting dramatically**. The
   previously observed Labor charging behavior is reproduced qualitatively in
   Phase C, consistent with capacitive-boundary/control interaction and/or
   measurement-boundary error; no energy is created by reactive power.
5. **Measurement-boundary hypotheses remain open.** The data cannot separate
   (a) capacitive current/phase-angle/CT boundary error in PCC or inverter
   active-power reporting, (b) battery-current offset/sensor derivation
   (~18 W corresponds to ~0.045 A at 405 V, larger than 0.01 A quantisation),
   (c) actual local AC-side/auxiliary power flow not covered by the reported
   channels, or (d) hidden DS/control state. Independent calibrated AC/PCC and
   DC battery metering is required; no firmware/configuration change is
   justified by these observations.

## 7. Limitations and decisive next measurement

* Raw evidence is limited to Modbus telemetry at ~1 s cadence, sequential
  blocks, 10 W power quantisation, sparse adaptive DC-bus/internal/BMS
  diagnostics, and no raw CHINT/CT phase-angle data in this bundle.
* Exact physical switching instants are unknown; detected intervals span
  ~1–2 s (up to ~1.8 s at capacitor reconnect due a missed/deferred cycle) and
  never claim sub-second switch timing.
* BMS realtime decoded values are sparse and inconsistent with main battery
  telemetry (decoded 51.5 V / −21 A at Phase B vs main ~403.7 V / −0.4 A), with
  documented-unverified semantics; they are preserved and reported but not
  used as calibrated electrical measurements. Supported fault words are all
  zero, but full fault-map coverage is not proven by zeros.
* No converter-channel or internal `F146/F14E`, `3CF/3CE`, `3B7/3BD`, `3C4/3C5`
  state was captured; causality of hidden converter allocation remains
  unproven.
* Decisive follow-up (read-only only): synchronized independent calibrated
  3-phase AC/PCC meter plus calibrated DC battery shunt/clamp during repeated
  capacitor/load states, with native CHINT raw/phase-angle capture and optional
  non-invasive capacitor-leg current clamps. Do not disconnect/reconfigure
  capacitors or issue physical commands without separate safety/owner
  authorization.

## 8. Reproducibility

```bash
# Read-only preservation (already performed; output remains outside Git)
python3 research/measurement/preserve_production_window.py \
  --db ari-sofar.sqlite --device inverter_lab \
  --start 2026-12-22T10:40:00+00:00 --end 2026-12-22T11:27:00+00:00 \
  --out-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load \
  --system-log-db ari-sofar-system-log.sqlite

# Offline reconstruction, statistics, energy balance and SVG plots
python3 research/measurement/analyze_labor_rc_experiment.py \
  --evidence-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load \
  --output-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load/analysis \
  --plots-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load/analysis/plots

# Focused research validation (includes this script's assertions when evidence exists)
bash research/verify_research.sh --all
```

Note: the analysis script is deterministic for a fixed evidence bundle and
does not contact the production database, device, gateway or network. Raw
evidence and generated private analysis JSON/CSV remain outside Git; only
this report, the reusable scripts and the sanitized SVG figures are published.

> **Follow-up (2026-12-22):** phase-active-power, P1/P2/headroom, LOAD/EPS provenance, Self-use mode-0 control tracing and matched ARI zero-PV Self-use comparison are in [Labor Self-use phase control and ARI comparison](labor-selfuse-phase-control-and-ari-comparison-20261222.md) and §9.20 of the internal-regulation report.
