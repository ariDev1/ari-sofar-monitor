# Energy-balance residual, ARI/Labor comparison and regulation-difference investigation

Status: 2026-12-21, read-only offline investigation using preserved raw
evidence, retained production history and previously documented static firmware
analysis. No inverter register write, command authorization, firmware change,
electrical/capacitor change, setting change, scheduler/config change or
production database modification was made for this analysis. Labor remains
autonomous in Self-use mode. This document extends without replacing
[Labor sustained zero-PV battery charging and energy balance](labor-sustained-charging-energy-balance.md),
[ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md),
[Advanced EMS, phase regulation and external implementation investigation](advanced-ems-phase-regulation-investigation.md)
and [ARI/Labor comparative inverter-regulation investigation](ari-labor-regulation-comparison.md).

Evidence classes are kept separate:

1. **Verified observation** — stored raw/decoded measurement with timestamps,
   provenance, units and scales preserved.
2. **Calculated result** — explicit arithmetic/integration over verified
   observations; no unmeasured quantity is filled or inferred.
3. **Hypothesis / candidate explanation** — conditional and not established by
   the available measurements.
4. **Static firmware finding** — read-only disassembly/string inspection; not
   operating behavior.
5. **Not experimentally established** — no controlled experiment or independent
   calibrated measurement has yet been performed.

## 1. Data sources and method

- **Labor 30-minute preserved evidence:** `.private-evidence/labor-commissioning-20261221/observation-30min/`
  (imported from the verified Labor handover archive; 1,791 cycles,
  16,017 blocks, 96,612 measurement rows, 218 auxiliary snapshots,
  342 auxiliary blocks/values; per-file SHA-256 and row counts verified;
  window 2026-12-21 11:58:30–12:28:30 UTC; all cycles successful, no gaps >6 s,
  cadence median 1.000 s).
- **ARI/Labor selected raw snapshot:** owner-only offline extraction from the
  ARI production database read-only/query-only mode
  (`.private-evidence/centralized-monitoring-20261221/analysis/ari-labor-selected-raw-20261221.jsonl.gz`,
  176,034 selected rows; ARI and Labor concurrent natural windows).
- **Exact phase/boundary definitions used below:**
  - `P_bat` = `battery1_power` (`0x0606`), signed I16 × 10 W, **positive =
    charging**.
  - `P_inv` = `inverter_active_power_total` (`0x0485`), signed I16 × 10 W,
    **positive = AC output from inverter**; negative = AC-side draw.
  - `P_pv` = `pv1_power + pv2_power`; **0 W in all 1,791 Labor cycles**.
  - `P_pcc` = `pcc_active_power_total` (`0x0488`), signed I16 × 10 W preserved
    raw (sign convention not independently validated).
  - `P_sysload` = `active_power_load_system_reported` (`0x04AF`), unsigned
    ×10 W candidate system-load signal.
  - `P_load` = `load_active_power_total` (`0x0504`), signed I16 × 10 W
    LOAD/EPS boundary (distinct from `P_sysload` and from PCC).
  - **Residual equation (sample):**
    `R_dc,i = P_bat,i + P_inv,i - P_pv,i` (W).
  - **Integrated residual:** trapezoidal integration of each measurement over
    its actual `response_received_at` timestamp with a 15 s maximum allowed
    gap: `R_dc = E_bat + E_inv - E_pv` (Wh), and average power
    `R_dc / covered_hours` (W). For Labor `P_pv = 0`, so
    `R_dc = E_bat + E_inv`.
  - **AC-side diagnostic residual:** `R_ac,i = -P_pcc,i + P_inv,i - P_sysload,i`
    (W), reported separately because it crosses different documented
    boundaries and is not interchangeable with `R_dc`.
  - No interpolation across >15 s gaps; no clamping of signed values; no
    substitution of missing values by zero.

## 2. Reproduction of the reported ~16.5 W residual

### 2.1 Integrated energy result (verified calculation)

| Window (UTC 2026-12-21) | Cycles / covered s | E_bat P (Wh) | E_inv AC (Wh) | E_pv (Wh) | R_dc P (Wh) | Mean R_dc over covered time (W) | Mean using V×I battery (W) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Early loaded/discharging `11:58:30–12:07:06` | 515 / 515.23 | −2.941 | +5.259 | 0 | **+2.318** | **+16.20** | +15.67 |
| Steady charging `12:07:16–12:28:30` | 1,267 / 1,273.40 | +10.114 | −4.135 | 0 | **+5.978** | **+16.90** | +19.72 |
| Whole 30 min `11:58:30–12:28:30` | 1,791 / 1,798.64 | +7.173 | +1.163 | 0 | **+8.336** | **+16.69** | +18.55 |

- Using full 1,800 s window duration: whole residual = **16.67 W**
  (`8.336 Wh / 0.5 h`); using request timestamps instead of response
  timestamps gives **16.69 W** (no material change).
- The previously reported **~16.5 W** is therefore reproduced as a
  **regime-integrated residual**: +16.2 W early loaded/discharging,
  +16.9 W steady charging, +16.7 W whole window. It is not a fitted parameter
  and is not a constant per-cycle value.
- PCC raw energy was −0.072 Wh whole (−0.146 Wh steady); system-load energy
  was +5.454 Wh whole (+0.064 Wh steady); LOAD/EPS energy was +106.019 Wh
  whole (+69.482 Wh steady). The LOAD/EPS boundary is much larger than the
  residual and is not interchangeable with the system-load or PCC boundary.
- `R_ac` sample means were −0.93 W early, −11.48 W steady and −8.44 W whole;
  the AC-boundary diagnostic is not equal to `R_dc`.

### 2.2 Sample-level distribution and sensitivity

- All 1,791 sample residuals are multiples of 10 W (both power words have
  10 W LSB). Whole-window sample mean = **16.69 W**, median = **20 W**,
  sd = 33.06 W, p25 = 0 W, p75 = 30 W, min = −220 W, max = +320 W.
- Early loaded: mean +16.35 W, median +10 W, sd 46.49 W. Steady charging:
  mean +16.88 W, median +20 W, sd 25.82 W.
- Large transient residuals occur at natural load steps (e.g. −220 W and
  +320 W one-cycle excursions); excluding |R| > 50 W lowers the whole mean
  to 12.77 W (90.6 % of samples retained) and steady mean to 13.68 W
  (93.9 % retained). The integrated residual is therefore sensitive to
  transient composition, not just a narrow constant.
- Sequential same-cycle reads have median timestamp offsets of ~0.13 s
  (battery↔inverter/PCC/LOAD/system-load) and ~0.45 s for DC bus; values are
  same-cycle associations, not simultaneous samples. Request-vs-response
  timestamp integration changes the whole result by <0.02 W, but individual
  one-cycle transient residuals can be affected.

## 3. Dependence on operating conditions, quantization and offsets

### 3.1 Battery current direction and operating point (verified observations)

Sample residual means by battery current sign:

| Window | I < 0 (discharge) | I = 0 | I > 0 (charge) |
|---|---:|---:|---:|
| Whole 30 min | n=276, mean **−0.76 W** (median +10) | n=201, mean **+5.22 W** | n=1,314, mean **+22.12 W** (median +20) |
| Early loaded | n=275, mean **−0.80 W** | n=84, mean **+29.52 W** | n=156, mean **+39.49 W** |
| Steady charging | n=1, mean +10 W | n=115, mean **−12.61 W** | n=1,151, mean **+19.83 W** (median +20) |

- The whole-window/regime means of ~+16.5 W are not a constant per-cycle
  offset across current direction. In the early loaded window the negative
  battery-current cycles average near zero residual, while zero/positive
  current cycles carry positive residual; the early window's net battery power
  is negative because its discharge excursions are large, while its residual
  remains positive on average. In the steady charging window, residual rises
  strongly with charging power: battery-power bins `0` → `0–20` → `20–40` →
  `40–80` → `80+ W` correspond to residual means approximately
  `−12.8` → `+6.1` → `+22.8` → `+43.2` → `+95.0 W` (slope vs `P_bat` ≈ 0.97,
  correlation ≈ 0.81 within that regime). This is partly the arithmetic of
  `R_dc = P_bat + P_inv` while reported inverter AC draw stayed around
  −12 W; the important physical result is that reported battery charging
  above ~12 W is not matched by reported AC-side draw.
- Whole-window OLS associations (descriptive, with shared-term caution):
  `R_dc` vs battery current slope 218 W/A (r=0.58); vs `P_bat` slope 0.58
  (r=0.59); vs `P_inv` slope 0.46 (r=0.42); vs `P_pv` undefined (constant 0);
  vs `P_sysload` slope 0.39 W/W (r=0.25); vs `P_load` slope −0.006 (r≈0);
  vs `P_pcc` slope −0.23 (r=−0.08). Within the early/steady regimes the
  current/power slopes are larger (~0.95–1.02 W per W battery power), showing
  that regime pooling hides a state-dependent relationship.
- **Load:** early loaded regime mean (+16.2 W) and steady low-system-load
  charging regime mean (+16.9 W) are similar despite `P_sysload` means of
  37.6 W vs 0.18 W and `P_load` means 251.5 W vs 196.4 W. Whole-window
  `P_sysload = 0` mean 16.71 W (n=1,260) vs `P_sysload ≥ 20 W` mean 18.03 W
  (n=466). There is no proportional relationship with `P_load`; therefore a
  simple LOAD/EPS-scale or system-load measurement offset is not supported as
  the sole explanation.
- **Inverter power:** early mean `P_inv = +36.8 W`, steady mean −11.7 W,
  while regime-integrated residual is similar (+16.2 vs +16.9 W). A simple
  constant offset on `P_inv` can reconcile the two regime means only in
  combination with operating-point composition; it does not describe the
  strong within-regime residual variation.

### 3.2 Quantization and derived battery power (verified calculation)

- Battery P word is arithmetically derived from battery V and I words:
  `P_raw ≈ V_raw × I_raw / 10000`, with raw word error within ±1 LSB for
  1,791/1,791 cycles (1,349/1,791 match round-half-even exactly).
- `P_bat − (V×I)` mean = −1.87 W overall, **−3.23 W while charging**,
  **+3.28 W while discharging**, −2.83 W in the steady charging baseline;
  quantile range about −9.1 to +8.8 W. This is the expected sign-changing
  rounding/derivation pattern at 10 W LSB and is not a 16.5 W constant bias.
- Replacing P_bat with continuous V×I in the residual increases the residual
  to **+18.55 W whole**, +19.72 W steady (early +15.67 W). Quantization/rounding
  therefore masks part of the positive residual rather than creating it.
- Random quantization alone has a standard error of order 0.1 W over 1,791
  samples; it cannot explain a +16.7 W integrated result. It does explain
  sample granularity (multiples of 10 W) and part of the ±few-W scatter.

### 3.3 Equivalent calibration offsets and limits of identification

- A constant +16.69 W residual is equivalent to:
  - battery power reading **+1.67 × 10 W LSB high** (~+16.7 W), or
  - inverter AC total reading **~16.7 W too positive / less negative**, or
  - battery current offset ≈ `16.69 / 406.0 V = 0.041 A` (≈4.1 × 0.01 A
    current LSB; V×I residual would require ≈0.046 A), or
  - an unmeasured ~16.7 W source/sink at the DC/AC or PCC/capacitor boundary.
- **Hypothesis assessment:** a single constant additive offset (battery or
  inverter) can reproduce the two regime means only coarsely; it cannot by
  itself reproduce the strong current-direction/charging-power structure,
  transient residuals, and the zero-current differences between early and
  steady windows. A calibration offset plus a state-dependent boundary/
  measurement term, or an unmeasured path, remains compatible with the data.
  The measurements do not identify which register/current sensor or external
  boundary is responsible. Independent calibrated measurements are required.
- **Not supported as sole explanation:** PV (zero in all Labor cycles), a pure
  system-load/Load-EPS scaling error, pure 10 W quantization, or a single
  constant offset independent of operating state.

## 4. ARI versus Labor under concurrent natural conditions

Concurrent selected-cycle windows were matched within 0.75 s between ARI and
Labor from retained production evidence. Both installations were in
grid-connected state 2 where operating state was acquired, with Self-use
configuration; where PV/battery/load differed materially the comparison is
stratified/qualified rather than assumed equal.

| Window | Device | Matched pairs | Mean P_pv (W) | Mean P_bat (W) | Mean P_inv (W) | Mean P_sysload (W) | Mean P_load (W) | Mean R_dc = P_bat+P_inv−P_pv (W) | Mean R_dc V×I (W) | Mean R_ac (W) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Historical overlap `2026-12-20 22:01:46–22:52:27 UTC` | ARI | 2,666 | +215.7 | +116.2 | +76.5 | +76.7 | +172.8 | **−23.09** | −20.19 | −0.07 |
| same | Labor | 2,666 | 0.0 | +45.1 | −7.8 | +3.8 | +203.2 | **+37.27** | +40.04 | −11.47 |
| Post-activation concurrent `2026-12-21 13:50:10–13:53:35 UTC` | ARI | 176 | +194.3 | +103.0 | +72.6 | +77.0 | +173.4 | **−18.69** | −15.92 | −3.69 |
| same | Labor | 176 | 0.0 | +24.6 | −13.5 | +0.06 | +199.9 | **+11.14** | +14.12 | −13.41 |

- **ARI** has substantial reported PV input (~194–216 W) and charging battery
  (~103–116 W), with negative `R_dc` (~−19 to −23 W) consistent in sign and
  magnitude with unmeasured DC/AC conversion/auxiliary loss (~10 % of PV).
- **Labor** has reported PV = 0 and positive `R_dc` (+11 W post-activation,
  +37 W in the earlier historical local-logger period, +16.5 W in the
  preserved 30-minute RS485 window): reported battery charging exceeds
  reported AC-side input, an opposite-sign energy-balance anomaly.
- Natural matching is limited: no ARI zero-PV interval exists in the retained
  window; ARI PV, battery power, system load and LOAD/EPS differ from Labor.
  Within matched subsets (e.g. battery power difference ≤20 W), ARI `R_dc`
  becomes more negative while Labor stays positive; the result is therefore
  **a verified sign/boundary contrast**, not a controlled causal comparison.
- Both devices exhibit positive within-regime association of residual with
  charging power/current, but ARI's balance includes a large PV term and a
  plausible negative loss residual; Labor's positive residual cannot be
  explained by passive conversion loss.

## 5. Missing diagnostic coverage and proposed improvements

### 5.1 Preserved 30-minute Labor window (candidate10)

- 218 snapshots; only 6 of 14 reviewed plans produced snapshots:
  `fault_status` 53, `battery_limits` 60, `bms` 49,
  `energy_storage_mode` 40, `remote_on_off` 12,
  `passive_configuration` 4.
- **Zero snapshots** for 8 reviewed plans: `passive_scheduling`,
  `bms_version`, `battery_configured_limits`, `internal`, `energy`,
  `system`, `battery_protocol`, `pcc_source`. All 342 auxiliary blocks that
  did run were successful; BMS snapshot start-gap max 540.5 s (median 16.5 s).
- Coverage gaps in the same window: live `0x06CC` DC bus in 238/1,791 cycles
  (13.3 %); `state` in 1,451/1,791 cycles (81 %); no internal split-bus
  (`0x06C4/0x06CD/0x06CE`) time series during the production window.

### 5.2 Post-activation production observation

- Initial observation window 92–100 s: ARI 86 cycles, Labor 82 cycles, all
  communication outcomes successful, all core blocks (`ac`, `pv`, `battery`,
  `load_mask`, `load_total`, `load_l1/l2/l3`) complete for every cycle; zero
  decode/storage failures. Continued observation (~284 s) likewise had
  251/251 ARI and 229/229 Labor successful cycles and complete core blocks.
- **Labor** auxiliary blocks had no transport/communication failures; only
  two `unsupported_by_mask` items (`inverter_rated_power`,
  `battery_string_count`). Short-interval plans ran; long-interval plans
  (`internal`, `energy`, `system`, `battery_configured_limits`, `pcc_source`,
  `bms_version`, `passive_scheduling`) again showed little/no coverage in the
  short window.
- **ARI** revealed a separate pre-existing read-allowlist gap: its gateway
  allowlist has 40 intervals while the configured ARI metadata/candidate11
  schedule contains 76 reviewed request intervals, leaving **33 intervals
  uncovered** (e.g. protocol version, several BMS/battery metadata blocks,
  system/energy/internal blocks and `0x1062`). These emit explicit
  `TransportConfigurationError` / `transport_error` records in the monitor,
  not inverter communication failures. Essential ARI acquisition remained
  100 % complete and the existing gateway command rules were unchanged.

### 5.3 Proposed improvements (not implemented; require separate approval)

1. **Scheduler fairness/aging:** prevent the existing short-interval plans
   (faults, battery limits, mode, remote on/off) from starving long-interval
   plans. Give each due plan an aging/deadline guarantee and bounded
   round-robin service; complete multi-block plans in bounded cycles; expose
   per-plan last-completion/age/expected-cadence coverage in status/Viewer so
   starvation is visible.
2. **Reserve service for long-interval diagnostics:** ensure `internal`/split
   DC-bus, `energy`, `system`, `pcc_source`, `bms_version`,
   `battery_configured_limits` and passive scheduling complete at least at
   their reviewed cadence; keep BMS gaps bounded; do not change intervals or
   plans until separately reviewed and tested.
3. **Reconcile ARI gateway allowlist separately:** if ARI extended metadata/
   BMS/internal diagnostics are intended to run, review and authorize only the
   exact missing read-only intervals (never writes); until then classify
   `transport_error` as a configuration rejection, not a device failure.
4. **Add explicit daily/lifetime counter acquisition** at a bounded cadence so
   multi-hour energy counter corroboration does not depend on an hourly
   metadata plan that can be starved.
5. **Keep read-only boundaries:** no new writes, selectors, firmware or
   electrical changes; preserve current retention/DB and existing control
   safety gates.

## 6. Firmware-level regulation differences (using existing static findings)

These are **static firmware findings**, not measured operating behavior, and
are preserved without modification:

- `V112351` (Labor) applies an `absf32` operation to per-phase `P2_i`
  measurements before scaling; `V120005` (ARI) retains signed per-phase
  `P2_i`. Both use a 0.059 one-pole low-pass on the P1 total path. Static
  headroom equations also differ (V112 uses an absolute-magnitude total
  headroom form; V120 uses the signed 0.059-filtered total without that
  absolute value, with extra V120 clamps/floor). These differences are
  algebraically present but only become material when headroom is binding,
  current limits are low, or `|P2|` approaches/exceeds the power ceiling;
  at low power with non-binding headroom they do not change output
  references. They do not directly command battery charging and do not by
  themselves explain Labor's positive residual.
- `0x1035` is a three-register ARM→DM configuration block; standalone
  (`p0=0`) is stored explicitly with `active=0` and `config-valid=1`. The
  10-node CAN receive loop runs but has no peers when standalone; the shared
  parallel correction block (`dp0x8`) is gated by parallel-active and is
  explicitly zeroed in standalone, so stale/unknown CAN corrections are not
  consumed. Static CAN-A message-object/reconstitution evidence differs between
  V120 and V112; V120 CAN terms enter the corrected-phase path directly while
  V112's corresponding path lacks the same direct terms; no direct battery
  command path was found.
- `0x1060`: V112351 leaves the response word unpopulated; raw zero does not
  establish meter disabled/unselected. V120005 implements a persisted
  `PCC Meter Control` boolean; no verified ARM consumer in meter
  communication/power feedback was found. Raw PCC source/fallback on Labor
  remains unresolved.
- Installation/firmware differences include safety profile (`1008` vs `608`),
  BMS firmware (`10033` vs `10012`), BMS real-time scaling/sign unresolved,
  and different supported feature strings. Firmware migration remains
  **NO-GO** without manufacturer confirmation and separate authorization.

**Established vs hypothetical:** the static instruction-level differences are
verified offline observations of the inspected binaries. Their causal effect
on historical ARI/Labor regulation, the positive Labor residual or capacitor/
PCC behavior is **unproven**. No register setting was found that switches the
V112 absolute-value behavior; no runtime internal `P2`/PWM/CAN capture exists
to test whether the headroom difference was active.

## 7. Conclusions and decisive next measurements

1. **Reproduced:** the ~16.5 W Labor residual is 16.69 W whole-window
   (16.20 W early loaded, 16.90 W steady charging) from
   `R_dc = E_bat + E_inv` (PV = 0), using actual response timestamps and
   trapezoidal integration over 1,798.6 s. It is a regime-integrated result,
   not a constant per-cycle 16.5 W offset.
2. **Dependence verified:** residual varies strongly with battery current
   direction and charging power/battery and inverter operating point; it is
   weakly related to system load and not proportional to LOAD/EPS or PCC.
   Quantization/derived-power rounding cannot explain it and V×I increases
   the residual; equivalent constant offsets (~1.7 power LSB or ~0.041 A
   battery-current bias) are not uniquely identifiable and do not describe
   the full operating-point structure.
3. **ARI/Labor natural comparison:** concurrent periods show opposite-sign
   balance residuals (ARI negative, plausible conversion/auxiliary loss with
   PV present; Labor positive with PV reported zero). Operating points are
   not matched (PV/load/battery differ), so this is not causal proof.
4. **Diagnostics:** long-interval plans are starved in production; ARI also
   has an existing gateway read-allowlist gap (33 reviewed intervals).
   Scheduler fairness and allowlist reconciliation are proposed for separate
   review, not changed here.
5. **Research priority remains:** the measurement/boundary issue is unresolved;
   a passive receive-only independent calibrated 3-phase AC/PCC meter
   (native CHINT/Emonio or equivalent) plus a calibrated DC battery
   current/voltage clamp/shunt during naturally occurring zero-PV charging and
   load transitions is the decisive next experiment. Optional receive-only
   CHINT RS485 capture and, only under separate authorization, internal `P2`/
   CAN telemetry observation would help distinguish firmware/control
   hypotheses. Do not change firmware, capacitors, inverter settings,
   registers, retention or scheduler to achieve this.

## 8. Phase B follow-up: longer windows, raw verification, coupling, counters and matched points

Status: 2026-12-21, read-only offline analysis of preserved raw evidence plus
selected production snapshots taken before the 6-hour retention expiry. No
inverter write, settings/control change, scheduler change in the running
service, or production database modification was made for this analysis.

### 8.1 Progressively longer observation windows

**Preserved 30-minute Labor window — cumulative mean `R_dc = E_bat + E_inv`
(P-word battery; V×I in parentheses):**

| Duration from 11:58:30 UTC | Cycles | Covered s | Mean R_dc P (W) | Mean R_dc V×I (W) |
|---:|---:|---:|---:|---:|
| 1 min | 59 | 59.24 | +16.40 | +15.43 |
| 2 min | 119 | 119.23 | +15.08 | +14.91 |
| 5 min | 299 | 299.24 | +18.00 | +17.48 |
| 10 min | 598 | 599.27 | +15.03 | +15.03 |
| 15 min | 897 | 899.45 | +14.32 | +15.23 |
| 20 min | 1,196 | 1,199.68 | +15.13 | +16.49 |
| 25 min | 1,493 | 1,499.26 | +16.23 | +17.92 |
| 30 min | 1,791 | 1,798.64 | **+16.69** | **+18.55** |

- From the steady-zero-load baseline start (`12:07:16 UTC`): 1 min +7.70 W,
  5 min +10.85 W, 10 min +13.41 W, 15 min +16.74 W, 20.25 min **+16.84 W**
  (`V×I` +19.64 W). The residual grows with baseline length because the
  steady-state charging power itself was rising during the first minutes.
- Five-minute non-overlapping blocks over the whole 30 min span +12.21 to
  +20.57 W (`V×I` +12.70 to +23.57 W), showing real short-window variability
  rather than a fixed precision constant.

**Post-activation centralized Labor acquisition (2026-12-21
13:50:10–14:02:49 UTC, 662 cycles, PV=0 in all cycles):**

| Duration | Cycles | Mean R_dc P (W) | Mean R_dc V×I (W) |
|---:|---:|---:|---:|
| 1 min | 51 | +14.27 | +17.14 |
| 2 min | 95 | +12.02 | +15.16 |
| 5 min | 241 | +13.86 | +16.84 |
| 10 min | 524 | +13.18 | +16.01 |
| 12.5 min | 656 | +13.01 | +15.90 |
| full 12.6 min | 662 | **+13.13** | **+16.02** |

- Three 5-min post-activation blocks are +13.40/+12.43/+12.77 W P
  (+16.34/+15.12/+15.94 W V×I): consistently positive with a ~1.0 W
  block-to-block range (not a single 16.5 W constant).
- Historical retained Labor Solarman period (`2026-12-20 20:00–22:52 UTC`,
  8,056 cycles) is a different period/regime with mean residual +35.95 W
  (1 h +33.97 W, 2 h +35.23 W, 3 h-cap +35.95 W); it is preserved as a
  period-specific comparison, not pooled with the 30-min RS485 result.
- Uncertainty: naive sample SEM is ~0.7–0.8 W in the 30-min/post windows,
  quantization is 10 W per power word, and systematic sensitivity across
  P-vs-V×I and window/block choice is several W (e.g. 30-min P +16.69 vs
  V×I +18.55; trimmed |R|≤50 W mean +12.77 W). The appropriate summary is a
  **~+13–20 W regime-average anomaly depending on period/window/battery
  reconstruction**, not a universal constant to better than a few W.

### 8.2 Raw register scaling, signedness, timestamps and power dependencies

- Independently re-decoded every selected raw measurement row using the
  active `sofar_hyd_g3_v06` catalogue and `decode_words`:
  - 30-minute preserved evidence: **33,927 checked rows, 0 mismatches**.
  - Post-activation selected snapshot: **25,854 checked rows, 0 mismatches**.
  - Negative signed I16 values were verified where raw words ≥0x8000
    occurred (e.g. 30-min battery current 276 negative samples; battery power
    258; inverter active total 733; PCC total 230).
- All 25,854 post-activation rows had `response_received_at >=
  request_started_at` (0 ordering violations). Within-cycle sequential read
  offsets remain ~0.127 s median battery→inverter/PCC/LOAD (p95 ~0.144 s) and
  ~0.445 s battery→DC bus; these are same-cycle associations, not simultaneous
  samples.
- Battery power dependency verified from raw words: `P_raw ≈ V_raw × I_raw /
  10000` within ±1 raw LSB for 1,791/1,791 cycles; P−V×I is sign-changing
  (−3.23 W charging, +3.28 W discharging) and using V×I increases the residual
  (30 min +18.55 W; post +16.02 W). **The residual is not a P-word rounding
  artifact.**
- Phase-sum dependency: PCC total equals the exact sum of its three phase
  words in all cycles; inverter total differs from phase sum in 746/1,791
  cycles (maximum 20 W) and LOAD/EPS total differs in 21 cycles (maximum
  10 W). Battery power is derived from battery V×I rather than independent
  measurement; this coupling matters for correlation interpretation (§8.3).
- **BMS scaling caveat:** the decoder follows the catalogue scale
  `0x9011 ×0.1 °C`, yielding raw 22–23 → 2.2–2.3 °C, whereas the preserved
  physical context and independent review note raw 22–23 is consistent with
  ~22–23 °C at ×1. The raw word is preserved; the temperature scale remains
  unresolved and is not used in the energy residual. BMS voltage (~52 V),
  current candidate (~−11 to +2 A at ×0.1), and SOC charge capacity (“855 %”)
  are on an unverified boundary/scale relative to inverter battery values.
- All 12 energy-counter fields in the Phase 0 `energy_statistics` block were
  re-checked against raw high/low words and documented scales: 12/12 match
  (daily ×0.01 kWh, lifetime ×0.1 kWh). Raw counter words are retained.

### 8.3 Accounting for algebraic coupling in residual correlations

Because `R_dc = P_bat + P_inv` (PV=0 for Labor), regressing `R_dc` on `P_bat`
or `P_inv` is algebraically coupled: the variable appears on both sides.
Descriptive whole-window variance decomposition on the preserved 30-minute
data:

| Window | Var(R) | Var(P_bat) | Var(P_inv) | Cov(P_bat,P_inv) | 2·Cov | corr(R,P_bat) | corr(R,P_inv) | slope R~P_bat | slope P_inv~P_bat |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Whole 30 min | 1,092.0 | 1,157.6 | 913.0 | −489.3 | −978.5 | 0.594 | 0.424 | 0.577 | −0.423 |
| Early loaded | 2,157.5 | 1,176.3 | 939.1 | +21.1 | +42.2 | 0.752 | 0.675 | 1.018 | +0.018 |
| Steady charging | 666.3 | 461.6 | 228.4 | −11.9 | −23.8 | 0.811 | 0.555 | 0.974 | −0.026 |

- Identities hold: `Var(R) = Var(P_bat) + Var(P_inv) + 2Cov`.
  In the steady window `P_inv` is almost constant (~−12 W) while `P_bat` varies
  over 0–50 W, so `R` naturally tracks `P_bat` with slope near 1; that slope
  is **not evidence that a calibration error grows linearly with battery
  power**. Likewise `P_inv` and `P_bat` are negatively correlated across the
  whole mixed regime.
- The interpretable statement is conditional and bounded: within the steady
  baseline, reported inverter AC draw remains ~−12 W while reported battery
  charging rises to 20–50 W, so the unexplained charging input grows with
  charging power; across the whole 30 min the mean mismatch is ~+16.7 W.
  External variables show weak association (`P_sysload` r=0.25, `P_load`
  r≈0, `P_pcc` r≈−0.08, `V_bat` r=0.30); the association is not a simple
  load-scale effect or voltage-proportional error in the observed voltage range
  (396–419 V, ~6 % span). Any correlation claim based on `P_bat`/`P_inv` must
  state this mathematical coupling and cannot be treated as independent
  calibration proof.

### 8.4 Integrated battery energy versus cumulative counters

Available preserved counter evidence (all raw words retained):

| Time (UTC) | Counter | Raw words | Decoded | Scale/LSB |
|---|---|---|---:|---|
| 11:37:21 | lifetime charge | `[0, 13337]` | 1333.7 kWh | 0.1 kWh (100 Wh) |
| 11:47:17 | lifetime charge | `[0, 13337]` | 1333.7 kWh | 0.1 kWh |
| 11:52:10 | daily charge | `[0, 54]` | 0.54 kWh | 0.01 kWh (10 Wh) |
| 11:52:10 | daily discharge | `[0, 9]` | 0.09 kWh | 0.01 kWh |
| 11:52:17 | lifetime charge | `[0, 13337]` | 1333.7 kWh | 0.1 kWh |
| 11:52:18 | lifetime discharge | `[0, 3622]` | 362.2 kWh | 0.1 kWh |
| 13:51:06 (central) | lifetime charge | `[0, 13338]` | 1333.8 kWh | 0.1 kWh (+1 LSB) |
| 13:51:07 (central) | lifetime discharge | `[0, 3622]` | 362.2 kWh | 0.1 kWh (unchanged) |

- 11:37→11:47: integrated battery net +4.05 Wh; 11:47→11:53 +1.26 Wh
  observed over 193 s with gaps; both far below 100 Wh lifetime LSB, counter
  unchanged as expected.
- 11:58–12:28 30-min preserved window: integrated battery P +7.17 Wh / V×I
  +8.11 Wh (below one daily 10 Wh LSB and far below lifetime 100 Wh LSB); no
  counter snapshot occurred inside that window, so no mismatch is claimed.
- From preserved 11:36–12:35 production evidence (.11 production DB read-only;
  3,331 cycles) integrated battery P +16.58 Wh / V×I +18.59 Wh; plus central
  post-activation 12.6 min +5.38 Wh / +5.99 Wh. The lifetime charge counter
  advanced from 1333.7 to 1333.8 kWh (+100 Wh) between 11:52 and 13:51 while
  acquisition gaps (including 12:35–13:50) cover the intervening interval;
  the observed integrated energy (~22–25 Wh) is below the 100 Wh counter
  quantum and cannot validate the exact increment. Direction/order is
  consistent; counter comparison remains resolution/gap-limited until a
  continuous multi-hour observation with explicit daily/lifetime snapshots.

### 8.5 Naturally occurring matched ARI/Labor operating points

- In the retained/selected raw snapshots, **ARI has zero cycles with
  PV≤1 W**; Labor has PV=0 in all cycles. Therefore no naturally occurring
  zero-PV ARI point exists in the available data for matched zero-PV
  comparison.
- Concurrent matching within 0.75 s (historical 51-min overlap 2,666 pairs;
  post-activation 684 pairs):
  - ARI historical mean PV +215.7 W, battery +116.2 W, inverter +76.5 W,
    system load +76.7 W, DC bus 677.0 V; `R_dc` **−23.1 W**.
  - Labor historical PV 0, battery +45.1 W, inverter −7.8 W, system load
    +3.8 W, DC bus 687.8 V; `R_dc` **+37.3 W**.
  - Post-activation: ARI PV +194.6 W, battery +101.6 W, inverter +77.4 W,
    system load +78.3 W, DC bus 676.0 V, `R_dc` **−15.7 W**; Labor PV 0,
    battery +25.4 W, inverter −12.5 W, system load +0.1 W, DC bus 690.9 V,
    `R_dc` **+12.9 W**.
- Matched subsets remain non-equivalent: both charging (2,434 historical / 602
  post pairs); battery current within 0.05 A (301 / 108 pairs); LOAD/EPS
  within 20 W (733 / 242); system-load within 5 W (92 / 22); DC-bus within
  2 V (**0 / 0 pairs**), within 5 V (**2 / 0 pairs**). Even in matched
  subsets the ARI residual is negative (loss-like with PV present) and Labor
  positive, with substantial remaining PV/load/DC-bus differences.
- State code 2 was present on both devices in only subsets (historical 311
  pairs where both state fields stored; post 96); where state was stored the
  records are grid-connected state 2 and Self-use is documented. Missing
  state samples are preserved as missing, not inferred.

### 8.6 Offsets, direction-dependent calibration, boundaries and firmware

- **Equivalent offset scale:** whole-window +16.69 W corresponds to ~1.67 ×
  10 W power LSB or δI ≈ +0.041 A at ~406 V; steady +16.90 W → δI ≈ +0.0416 A;
  early +16.20 W → δI ≈ +0.0403 A. Using V×I gives δI ≈ 0.0457 A whole and
  0.0485 A steady. The near-stability of `R/V` across regimes is compatible
  with an additive battery-current/power or inverter-AC offset, but the
  sample/regime dependence and transient structure mean a single constant
  offset is not sufficient proof or identification.
- **Direction-dependent behavior:** P−V×I flips sign with current direction
  (−3.23 W charging vs +3.28 W discharging), as expected from P-word
  derivation; the residual remains positive after replacing P with V×I
  (+18.55 W whole, +19.72 W steady). Residual means differ strongly by
  current sign and charging power; no verified single linear gain/offset
  calibration is identifiable from these two correlated power words.
- **Internal boundaries:** `P_load` (`0x0504`) and `P_sysload` (`0x04AF`) are
  distinct boundaries (means ~196–251 W vs 0–38 W) and neither tracks the
  residual; `R_ac = −P_pcc + P_inv − P_sysload` is −0.93 W early, −11.48 W
  steady, −8.44 W whole, distinct from `R_dc`. Phase 0 internal split-bus
  snapshot at 11:52:08 UTC recorded positive/negative bus 342.8/342.6 V
  (difference +0.2 V, sum 685.4 V), bus balance current 0.0 A, LLC 0.0 V,
  buck/boost 0.0 A; live DC bus in the 12.6-min post window averaged ~676 V
  (ARI) and ~691 V (Labor) with ranges ~670.6–682.1 V and 685.3–695.2 V.
  BMS raw current/voltage/SOC remain on a separate unverified boundary
  (e.g. Labor BMS raw current candidate −11…+3 A at ×0.1 vs inverter ~0.1 A;
  BMS voltage ~52 V vs inverter ~406 V). These are boundary/scale
  observations, not calibrated measurements of missing energy.
- **Firmware-dependent power calculation:** the verified static V112 `absf32`
  per-phase `P2_i` difference and V112/V120 headroom equations affect the
  internal phase-correction control path when its headroom is binding; no
  static path to reported battery/PCC telemetry or direct battery charge
  command was established. `0x1060` is unpopulated on V112351; BMS real-time
  scaling differs/unresolved. Firmware differences remain candidate regulation
  hypotheses, not an established cause of the measured residual; no firmware
  change is authorized.

### 8.7 Falsifiable hypotheses and uncertainty bounds

| Label | Hypothesis / candidate | Prediction / discriminating evidence | Current status |
|---|---|---|---|
| H-offset | Additive battery-current/power or inverter-AC calibration offset (~16–20 W / ~0.04–0.05 A equivalent) | Independent calibrated DC clamp/shunt vs inverter current/power shows constant offset across charging/discharging and load; removing it closes residual | **Compatible with scale, not identified**; P−V×I rounding alone cannot explain; single constant offset does not explain sample/operating-point structure alone |
| H-ACboundary | Unmeasured/under-reported AC/PCC/capacitor-boundary input (~+16 W in Labor zero-PV charging; negative loss-like ARI residual with PV) | Independent 3-phase PCC/CHINT meter or capacitor-branch current captures missing power during natural transitions | **Leading candidate, untested**; no independent AC meter at PCC/capacitor boundary |
| H-quantization | 10 W quantization/derived P rounding causes the ~16.5 W mean | Replacing P with continuous V×I reduces residual near zero; random quantization explains mean | **Falsified as sole cause** (V×I increases residual to +18.55 W; sign-changing rounding <1 LSB) |
| H-loadscale | LOAD/EPS or system-load scaling/boundary error produces residual | Residual scales with LOAD/EPS or system load; matched load changes residual systematically | **Not supported as sole cause** (P_load correlation ≈0; early/late regime means similar despite large load difference; system-load correlation weak) |
| H-internal | Internal DC/DC converter/bus metering or unpopulated diagnostics hide a path | Internal split bus/balance current correlates; independent DC/AC measurements show path | **Not established**; split-bus snapshot available but 30-min production plan starved; no continuous time series |
| H-firmware | V112 `absf32`/headroom or PCC `0x1060` firmware difference changes regulation/energy accounting | Effect appears at matched negative-P2/headroom-binding/low-power conditions or with runtime P2/CAN capture; disappears in independent balance or when P2 not binding | **Static difference verified; causal role unproven/untested**; no runtime P2/CAN capture; no setting/firmware change authorized |

- **Falsifiability:** the decisive experiment is a synchronized independent
  calibrated 3-phase AC/PCC meter (native CHINT/Emonio or equivalent) plus a
  calibrated DC battery clamp/shunt during a naturally occurring zero-PV
  charging and load transition, with raw timestamps preserved; optional
  receive-only CHINT RS485 capture. The predictions above are mutually
  distinguishable by comparing independent AC input, DC battery current, PCC
  phase power/current and capacitor-branch current against inverter telemetry.
- **Uncertainty bounds:** 10 W word quantization, ±1 raw LSB battery P
  derivation, ±0.01 A current LSB (~4.06 W at ~406 V), ±0.1 V voltage LSB,
  ~0.13 s sequential read offset, and counter LSBs 10 Wh daily / 100 Wh
  lifetime. Block-to-block 5-min residual means span ~+12–21 W in the 30-min
  window and ~+12–13 W post-activation (P), with V×I several W higher. No
  claim of a precision constant better than a few W is warranted; the sign,
  persistence and order of magnitude are robust across preserved and
  post-activation windows.
- **Raw evidence preserved before 6-hour retention:** selected post-activation
  raw snapshot (`cycles`, `blocks`, selected raw `measurements`,
  `auxiliary_snapshots/blocks/values`) saved owner-only with per-file SHA-256
  manifest under
  `.private-evidence/centralized-monitoring-20261221/analysis/post-activation-raw-20261221T1405Z/`;
  preserved Labor 30-minute and Phase 0 evidence under
  `.private-evidence/labor-commissioning-20261221/`;

### 8.8 Emonio P3 versus SOFAR PCC: installation-boundary reconciliation

Status: 2026-12-21 offline reconciliation using existing Emonio Viewer data
(copied read-only outside Git; no competing acquisition started), preserved
SOFAR records and the 2026-12-19 ARI installation topology. No wiring,
capacitor, meter, inverter setting, firmware or service was changed for this
analysis.

#### 8.8.1 Verified installation topology and measurement boundaries

The 2026-12-19 ARI installation drawing/operator boundary description establishes:

1. **Emonio P3** measures **upstream of both** the experimental transformer-fed
   DC circuit and the CHINT DTSU666. It therefore sees the vector sum of the
   transformer-fed DC branch and the inverter GRID/CHINT branch (plus any
   shared upstream wiring/metering), not the inverter GRID branch alone.
2. **CHINT DTSU666** measures the **inverter GRID branch**. It is downstream of
   the Emonio point and is not on the experimental transformer-fed DC branch.
3. The **three 50 uF delta capacitors** are connected to the **physical LOAD
   output** of the inverter, not directly on the transformer-fed DC branch or
   as a separate CHINT-branch meter load. Their reactive current reaches the
   inverter/LOAD path and is subject to inverter/GRID/LOAD coupling; the
   drawing does not establish a raw native-CHINT forwarding path to SOFAR PCC
   registers.

Consequences (boundary identities; phase vectors assumed aligned, not yet
independent CT-polarity verified):

- `I_Emonio,phi = I_transformer_branch,phi + I_CHINT_GRID,phi` (plus any other
  upstream branch).
- Emonio `P`/`Q` are vector sums of those branches; SOFAR PCC telemetry is an
  inverter-reported GRID/PCC quantity, not the Emonio upstream point.
- Therefore per-phase or total Emonio values are not expected to equal SOFAR PCC
  values while the transformer-fed DC branch is active (~PV1 input 160-170 W in
  the preserved 2026-12-14 Viewer screenshots). The transformer branch has no
  independent digital meter in the preserved evidence and cannot be
  algebraically subtracted.
- The capacitor bank explains the large capacitive reactive regime observed at
  Emonio: from the 29-record recording, mean phase-neutral RMS voltage
  223.864 V gives a balanced line-line estimate 387.743 V. An ideal 3 x 50 uF
  delta bank at 50 Hz would give **-7,084.8 var**; observed mean total Q is
  **-6,244.5 var** (-6,128 to -6,467 var). The implied effective branch
  capacitance at the observed voltages is **~44.1 uF** (range 43.2-45.6 uF),
  consistent with capacitor tolerance/harmonics/waveform/other reactive paths;
  this is a scale check, not a calibrated capacitance measurement.

#### 8.8.2 Common timestamps, sampling and averaging

- **Emonio recording metadata (verified from preserved session/CSV):**
  2026-12-14 16:19:33.833-16:21:58.789 UTC, 144.96 s, 5 s recording interval,
  2 s canonical acquisition interval, 29 records written (all `VALID`, 0
  invalid cycles, 0 missed record points), P3-3.0.79-verified register map,
  IEEE-754 CDAB floats, Modbus/TCP read-only, application v0.4.31; records
  span 16:19:35.7306-16:21:55.7115 UTC. Viewer recording stores the canonical
  sample at recording boundaries without smoothing, interpolation,
  resampling or gap filling.
- **Historical simultaneous Viewer screenshot:** file metadata gives
  2026-12-14 17:10:45 CET = **16:10:45 UTC**, with both Emonio and SOFAR
  Viewers visible on one desktop (Emonio sample age ~1.17 s; SOFAR sample age
  ~0.04 s). This is a common capture instant, not a wire-synchronized
  single-sample trigger. A second preserved screenshot at 17:16:36 CET =
  16:16:36 UTC corroborates the same pattern.
- **SOFAR acquisition:** approximately 1 s cycles with sequential block reads
  (within-cycle offsets are ~0.1-0.4 s; post-activation median battery to
  inverter/PCC/LOAD ~0.127 s, battery to DC bus ~0.445 s). The historical
  nearest-time pairing of the 16:19-16:22 Emonio recording (raw now beyond
  retention; summary preserved in prior docs) had offsets mean +0.047 s,
  median +0.066 s, range -0.637...+0.750 s. It is not simultaneous. The
  preserved 2026-12-14 ARI raw export starts 16:30 UTC, after the recording;
  its nearby 16:30-16:40 context (PCC currents 7.37/7.77/7.80 A, PCC total
  -1.08 W, inverter total +74.6 W, PV1 +171.5 W) shows a comparable regime but
  is not paired with the recording.
- **Averaging:** Emonio per-phase P varies with sample SD ~20-22 W and total Q
  SD ~129 var across the 29 records; the viewer does not average those
  records. The Emonio meter's internal measurement window/bandwidth and the
  SOFAR inverter's internal filtering/averaging in its PCC feedback words are
  not documented in the preserved evidence and cannot be inferred from
  non-simultaneous data.

#### 8.8.3 Historical simultaneous screenshot: per-phase reconciliation

At 16:10:45 UTC the screenshot reports:

| Quantity | Emonio A/L1 | Emonio B/L2 | Emonio C/L3 | Emonio TOTAL | SOFAR PCC L1 | SOFAR PCC L2 | SOFAR PCC L3 | SOFAR PCC TOTAL |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Active P (W) | -55.5964 | -70.8406 | +152.4418 | **+26.0048** | +10 | +20 | +10 | **+40** |
| Reactive Q (var) | -2056.1704 | -2046.3866 | -2252.5513 | **-6355.0283** | unsupported/0 | unsupported/0 | unsupported/0 | unsupported/0 |
| RMS current (A) | 9.0923 | 9.2811 | 10.0087 | 28.3821 | 7.54 | 7.87 | 7.64 | - |
| RMS voltage (V) | 226.2261 | 220.6130 | 225.5745 | 224.1379 | 225.8 | 220.0 | 225.8 | - |
| Power factor | -0.0270 | -0.0346 | +0.0675 | +0.0041 | +0.006 | +0.012 | +0.006 | - |

SOFAR Viewer's displayed `Estimated |Q|` values in the same screenshot
(1725/1731/1725 var) are calculated from inverter-side voltage, PCC current
and active P and are not native measured reactive-power registers; SOFAR PCC
Q, S and phase PF registers are mask-declared unsupported/raw zero. They are
therefore not substituted for Emonio's signed Q measurement.

Calculated phase differences (Emonio minus SOFAR PCC, assuming A/B/C ->
L1/L2/L3):

| Phase | Delta P (W) | Delta P / 10 W LSB | Emonio I / SOFAR I | Equivalent angle if all delta P were phase angle at Emonio Q |
|---|---:|---:|---:|---:|
| A/L1 | **-65.5964** | -6.6 | 1.206 | -1.83 deg |
| B/L2 | **-90.8406** | -9.1 | 1.179 | -2.54 deg |
| C/L3 | **+142.4418** | +14.2 | 1.310 | +3.62 deg |
| Total | **-13.9952** | -1.4 | - | -0.126 deg (at total Q) |

- The per-phase discrepancies are large (66-142 W, 6.6-14.2 LSB of the 10 W
  SOFAR phase word) and cancel almost completely in the total (14 W, 0.13 deg).
  The relatively similar total (`+26 W` vs `+40 W`) is therefore **not**
  evidence of phase-level agreement. At ~2.0-2.25 kvar capacitive Q per phase,
  only ~1.8-3.6 degrees of effective phase/current-path difference produces the
  observed per-phase active-power shifts; the screenshot values alone cannot
  distinguish CT phase error, transformer branch current, capacitor/LOAD
  coupling, phase mapping or internal SOFAR processing.
- A corroborating screenshot at 16:16:36 UTC shows the same structure:
  Emonio P -26.0056/-52.0111/+153.3431 W (total +75.3264 W, Q total
  -6442.2031 var) versus SOFAR PCC +10/0/+10 W (total +20 W); per-phase
  differences -36.0/-52.0/+143.3 W, total difference +55.3 W. The total
  mismatch changes between the two captures while the strongly unbalanced
  per-phase pattern persists, consistent with small active residuals on top of
  large capacitive quadrature currents and changing branch/excitation state.
- 10 W power quantization cannot explain the per-phase differences; no sign
  correction, phase permutation or scaling factor has been applied. A cyclic
  phase permutation cannot reconcile +10/+20/+10 W with
  -55.6/-70.8/+152.4 W because the Emonio phases have mixed signs and a much
  larger spread. Phase assignment A/B/C -> L1/L2/L3 is supported by the close
  phase-voltage ordering in the aligned sample (223.768/222.447/225.376 V vs
  SOFAR inverter-side 223.345/222.141/225.641 V, differences 0.12-0.19%), but
  CT polarity/pole labels are not independently verified.

#### 8.8.4 Recording regime (29 VALID records, 16:19-16:22 UTC)

| Quantity (mean) | Phase A/L1 | Phase B/L2 | Phase C/L3 | TOTAL |
|---|---:|---:|---:|---:|
| Voltage RMS (V) | 223.768 | 222.447 | 225.376 | 223.864 |
| Current RMS (A) | 8.662 | 8.983 | 10.270 | 27.915 |
| Active P (W) | -10.207 | -48.783 | +161.589 | +102.598 |
| Reactive Q (var) | -1938.096 | -1997.515 | -2308.884 | -6244.495 |
| Apparent S (VA) | 1938.227 | 1998.229 | 2314.641 | 6251.096 |
| Power factor | -0.005 | -0.024 | +0.070 | +0.016 |

- Emonio meter TOTAL P/Q/S equal the arithmetic sums of its phase values to
  floating-point rounding (max |difference| <0.001 W/var/VA); that is the
  meter's phase-arithmetic equality, not an independently calculated RMS total.
- The earlier nearest-time SOFAR ARI aligned means (prior pairing, not
  re-paired because raw expired) were PCC current 7.513/7.841/7.804 A
  (Emonio/SOFAR ratios 1.153/1.146/1.316, non-uniform) and estimated phase-sum
  S 5180.9 VA vs Emonio reported 6251.1 VA (~1.207x). This reinforces that a
  single scalar CT ratio/scaling factor is insufficient to map the two
  measurement points; different boundary currents, CT/phase calibration,
  filtering or processing remain candidates.

#### 8.8.5 Do SOFAR PCC values represent native CHINT measurements or processed feedback?

**Verified observations:**

- SOFAR's PCC registers use a different namespace, scaling and availability
  from native CHINT DTSU666 registers: SOFAR PCC current L1/L2/L3 is unsigned
  U16 x0.01 A (10 mA); phase/total active P is signed I16 x10 W (10 W LSB);
  PCC Q, phase Q, reported S and phase PF are mask-declared unsupported and
  returned raw zero in all retained cycles. Native CHINT DTSU666 is F32
  ABCD/CDAB-style meter data with x0.001 A current, x0.1 W active power,
  x0.1 var reactive power and its own meter-side register map; no documented
  forwarding path exposes native CHINT registers through the inverter.
- SOFAR PCC total `0x0488` equals the exact arithmetic sum of the three phase
  active-power words in every retained cycle on both devices; this is an
  internal reported-block identity, not proof of native meter pass-through.
- ARI `0x1062` CT ratio is raw `[40]`; `0x1060` is raw `[1]` (meter selected)
  on ARI, while `V112351` leaves Labor's `0x1060` response word unpopulated, so
  Labor raw zero is not a decoded "meter disabled" setting. Both are known on
  ARI; no local evidence proves a native CHINT word-for-word path.
- The 16:10:45 screenshot's SOFAR PCC phase P values are 6.6-14.2 LSB away from
  Emonio phase P, while currents differ non-uniformly (ratios 1.18-1.31);
  SOFAR PCC Q/S/PF are unavailable even though Emonio/native CHINT-type
  reactive quantities are large (~-6.3 kvar). These facts are inconsistent
  with a simple raw, unprocessed, same-boundary CHINT pass-through.

**Leading hypothesis (not yet proven):** the SOFAR PCC values are
**inverter-processed feedback/telemetry values** (possibly derived from the
CHINT meter, but scaled, filtered, averaged, phase-recombined or otherwise
processed internally), not an unmodified native CHINT register image. This is
compatible with the observed quantization/availability differences, near-zero
PCC active-power totals despite large capacitor reactive current, and
phase-wise P residuals; it is not established until a passive native CHINT
capture is compared against SOFAR PCC and Emonio at the same timestamps.

**Alternative hypotheses still compatible with current evidence:**

- **H-boundary:** Emonio includes the active transformer-fed DC branch
  (~160-170 W PV-side input in screenshots) plus any shared wiring, while
  CHINT/SOFAR PCC covers the inverter GRID branch; the transformer branch and
  capacitor/LOAD coupling can shift per-phase currents/P without any meter
  processing defect. The topology makes this a necessary accounting term; its
  exact phase vector is not independently measured.
- **H-CT/phase-calibration:** small per-phase CT ratio/phase-angle/CT
  orientation or RMS algorithm differences at the upstream point, amplified by
  the ~-2 kvar/phase capacitive Q, produce the 66-142 W per-phase active shifts
  and non-uniform 1.18-1.31 current ratios. The two screenshots' changing total
  difference (14 W vs 55 W) and non-uniform ratios argue against a single
  fixed gain error, but do not exclude phase-angle or boundary terms.
- **H-native-transformed:** CHINT readings could be transformed by the
  inverter (CT ratio, phase rotation, averaging) before appearing at SOFAR PCC
  registers; this would look like processed feedback in the SOFAR registers
  while still originating at CHINT. It is not distinguishable from other
  processed-feedback mechanisms without native CHINT capture.

**Decisive read-only test (not performed; no wiring or new competing poller):**
a synchronized, receive-only capture of native CHINT `0x200C/.../0x2018` and
Emonio canonical samples alongside SOFAR ARI cycles during a natural
capacitor-only/transformer-active operating interval. Predictions: raw
pass-through -> SOFAR phase P matches CHINT x0.1 within its 10 W quantization
and phase currents match after ratio; processed feedback -> systematic lag,
filter-attenuated fast variation, phase redistribution or Q/S unavailable;
boundary-only -> subtracting an independently measured transformer branch and
capacitor/LOAD branch reconciles the circuits. No second RS485 master or
competing acquisition process is authorized for this step.

#### 8.8.6 Reconciliation with previous documents

The earlier statement in the 2026-12-19 PCC plan and ARI/Labor regulation
comparison that the physical Emonio/CHINT/capacitor boundaries were "unknown"
is superseded for the **boundary description** by the 2026-12-19 installation
drawing topology above: Emonio is upstream of the transformer-fed DC branch and
CHINT; CHINT is on the inverter GRID branch; the 3 x 50 uF delta bank is on the
physical LOAD output. Historical numbers and uncertainty qualifications remain
valid as data; they are now interpreted at those different measurement points.

Private reproducibility artifacts:
`.private-evidence/centralized-monitoring-20261221/analysis/research_analysis.py`,
`phase_b_analysis.py`, `emonio_pcc_analysis.py`, `research-results.json`,
`phase-b-results.json`, `emonio-pcc-results.json`, copied Emonio recording
under `analysis/emonio-2026-12-14T161933Z/` and selected raw snapshots; raw
evidence under `.private-evidence/labor-commissioning-20261221/` with
provenance/checksums.


## 9. Phase A 30-minute post-deployment observation (2026-12-21 14:46-15:17 UTC)

After the Phase A observability deployment (`f205c2d`), a 30-minute read-only
production observation collected the newly permitted diagnostic blocks and
reproduced the energy-balance residual over a longer, independent window
(`analysis/phase-a-post-deployment-results.json`,
`phase-a-production-observation-20261221T144634Z/final-observation-report.md`).

| Quantity (30-min means, ARI / Labor) | ARI | Labor |
|---|---:|---:|
| Cycles / core-complete | 1,842 / 1,840 | 1,641 / 1,640 |
| Battery power `P_batt` | +103.1 W | +18.3 W |
| Inverter AC active power | +75.7 W | -1.57 W |
| PV power | +190.9 W | 0 W |
| PCC active power | -0.20 W | +0.40 W |
| Residual `P_batt + P_inv - P_pv` | -12.37 W | +17.29 W |
| Residual using `V_batt x I_batt` | -9.43 W | +19.43 W |
| Battery integration (P / VxI) | 53.3 / 54.8 Wh | 8.70 / 9.81 Wh |
| Energy-counter delta (battery) | 0.06 kWh daily / 0.10 kWh lifetime | 0.01 kWh daily / 0.0 total |
| Coverage interval (integrated) | 1,864 s (~1,539 s counter window) | 1,863 s (~1,151 s counter window) |

- The ARI and Labor residuals remain opposite-sign and similar in magnitude
  to Phase B (-12.4 W ARI vs +17.3 W Labor in P form; -9.4 W vs +19.4 W in
  VxI form), now confirmed with full 30-minute coverage and all core cycles.
  This strengthens the conclusion that the residual is not a universal sign,
  timing or quantization artifact, while leaving its physical/control-loop
  cause unresolved.
- Energy counters remain resolution-limited (0.01-0.10 kWh increment) and
  cannot validate 44-45 Wh integration in a 25-minute window; both are
  consistent within counter quantization and do not independently prove a
  residual.
- Split DC-bus readbacks now acquired: ARI 26 pairs, Labor 3 pairs;
  `dc_voltage_positive + dc_voltage_negative` matched the live DC-bus voltage
  within +0.21 V mean (ARI, range -3.7..+3.6 V) and -1.90 V (Labor, range
  -5.0..0.0 V) at nearest samples; `bus_balance_current`, `bus_voltage_llc`
  and `buck_boost_current` read raw 0 in all samples, consistent with the
  firmware semantics findings (unpopulated placeholders/copied telemetry) and
  not proof of physical zero quantities.
- BMS version/protocol coverage is no longer missing: ARI reports BMS
  `1.33.86`, protocol 11; Labor `1.12.86`, protocol 11. Diagnostic plans
  completed for battery limits/configured limits, BMS realtime/alarms, energy,
  passive configuration/scheduling, internal, fault status, system, remote
  on/off and (ARI) TOU/timed/Peak Shaving; `0x1060` pcc source mode remains an
  explicit mask-exception skip and `ct_ratio`=40 read on both.
- Residual operational findings: Labor `device_metadata` discovery remains
  deferred/incomplete on the slow remote link (initial slow mask read raised
  metadata reserve to 0.6 s; snapshot later interrupted by the 15:10:35
  reconnect), and Labor cycles overrun to 2 s frequently (median 1.0 s, p95
  2.0 s, max 7.5 s at the isolated network timeout) though every successful
  cycle is core-complete with zero decode/storage errors. ARI held 1.0 s
  cadence with 2 isolated single-block timeout partial cycles and zero
  decode/storage errors. These are recorded as follow-ups; no production
  changes were made during observation.

## 10. Addendum (2026-12-21) — finalized Passive comparison and preserved bundle

The 2026-12-21 Labor Passive experiment (session
`ac5fcfdc-ad78-4a74-b34c-5a522692c0c8`) and ARI PV-supported Passive session
(`70aa7bcd-add4-4af8-989e-1bd5d4467cbf`) are preserved with raw words,
timestamps, control audit and SHA-256 manifest under
`.private-evidence/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/`.
It must not be compared directly with the earlier zero-PV ARI runs without
accounting for the ~190.8 W ARI PV input, ~67 W system load, SOC 71%/9 °C and
DC bus ~677.7 V versus Labor PV 0 W, system load 0 W, SOC 79%/23 °C and
DC bus ~687.5 V. Full stable-window statistics and the ARI 2026-12-19
zero-PV comparison are in
[§9 of the Labor sustained-charging report](labor-sustained-charging-energy-balance.md#9-2026-12-21-passive-mode-experiment-evidence-preservation-and-ari-comparison).

For the independent balance, the two Labor 0/50/400 windows integrate to
battery +2.79/+2.59 Wh, inverter AC −2.24/−2.02 Wh and raw PCC
−0.64/−0.70 Wh with PV = 0. Thus `E_battery + E_inverter` is only ~+0.55/
+0.57 Wh in these Passive windows, while the boundary inconsistency remains
large (LOAD/EPS ~197–200 W vs system load 0 W). The result confirms reported
charging at ~+44–45 W and near-zero-reported PCC, not independent grid-energy
closure; the same independent calibrated AC/DC measurement remains decisive.

The accompanying firmware trace also revises the regulation priority: the
Passive schedule enters the DS battery controller directly, and the V120005/
V112351 DS regulation functions differ (see
[§9.14 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#914-passive-mode-command-path-arm-interpretation-armds-frame-and-ds-battery-regulation-divergence-2026-12-21)).
The earlier DM `P2` `absf32`/headroom difference remains verified static but
is not on the direct Passive setpoint path and is unlikely to bind near
40–50 W.

**2026-12-21 follow-up.** The DS state-machine cross-reference/equations and
offline December 19 command replay are detailed in
[§9.14.6–§9.14.12 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#9146-complete-ds-state-map-initialreset-values-and-cross-references).
The replay shows each model converges to a history-independent steady state
under constant synthetic inputs/flags (with V120/V112 still differing
internally), so the observed ARI setpoint non-repeatability still requires a
differing internal packet/flag/feedback or physical state (or a latched
branch); the independent AC/DC energy-balance requirement remains unchanged.

**2026-12-21 DM/CHINT/`3BD` addendum.** The latest static trace is in
[§9.15 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#915-dm-mailbox-modes-chint-derived-pcc-feedback-3b726-and-3bd-channel-sums-2026-12-21).
It verifies that reported DS `p45A` phase feedback comes from averaged DM
`p3B7` values that mix CHINT DTSU666 phase-power measurements with internal
DM `pf@06/3`, then quantises to 10 W in the `0x4D03` mode-2 packet. It also
verifies V112 `3B7@26 = 3BD@16 − H` and the hidden per-channel state/substate
dependence of `3BD@16`; V120's `3B7@26` and word `0x14` path differ. The
extended offline simulation confirms that schedule/`Blo` alone produces the
same final bounded command in both variants, so the historical ARI/Labor
difference requires internal flag/feedback/plant differences. None of this
closes the independent energy balance: the mixed/inverter-derived PCC values
and near-10 W resolution cannot replace a calibrated AC/DC boundary meter.

**2026-12-22 completion addendum.** The corrected V112 CHINT offset chain,
periodic `0x1069→pf@06/0C` bias route and V112-specific `3B7@26→0x5303→DM
p1C@26` sentinel path are documented in
[§9.16 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#916-completion-addendum-arm-0x20-protocol-routes-corrected-v112-pcc-mapping-p1c26-low-power-branches-and-preserved-target-replay-2026-12-22).
DS `p45A@34/36/38` is a reporting/threshold path and does not enter DS
`88507`/`87BA5`; `0x1069` bias (clamped ±300.224 W, raw zero observed on both)
feeds reported PCC and DM phase-limit arithmetic, not the DS battery command
directly. The updated simulation now includes the corrected V112 mapping and
preserved A/B/C targets; it does not fit feedback constants and does not
replace the independent AC/DC energy balance, which remains the decisive
constraint.

**2026-12-22 active-power feedback / 94.77 W PCC reconstruction.** The
signal-flow provenance, DM limit comparison, preserved-window decomposition,
DS timing and external-control feasibility are in
[§9.17 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#917-active-power-feedback-provenance-limit-law-comparison-9477-w-pcc-reconstruction-ds-timing-and-external-control-feasibility-2026-12-22).
The preserved ARI L12 vs Labor C raw windows give a **94.831 W** reported-PCC
difference (rounded 94.77 W) that is not explained by battery (+5.69 W
reported), inverter AC total (−0.38 W) or LOAD/EPS (opposite sign −25.1 W).
In ARI L12 the reported channels satisfy
`pcc_raw ≈ inverter_raw − 0x04AF` within 10 W quantisation (94.9 % cycles;
`0x04AF` system load **71.9 W**, correcting the earlier 0–2 W entry), while
Labor's unclamped equivalent (−22.55 W) is hidden by `0x04AF = 0` on every
cycle. The gap therefore sits in the PCC/system-load reporting partition and
phase-angle/CHINT boundary; independent synchronized metering remains
required to separate them.
