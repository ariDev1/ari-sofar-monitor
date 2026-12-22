# ARI physical execution of the supervised 100 W charging preset — 2026-12-22

> **Status note (2026-12-22 / §9.27):** This is a preserved historical
> physical-execution research report. Both experimental charging presets were
> removed from the runtime/UI/API in §9.27; the manual Inverter Control
> workflow, readback/restoration, audit history and this offline analysis/report
> remain. Raw evidence stays outside Git.

**Device:** `inverter_home` (ARI, SOFAR HYD 10KTL-3PH, V120005 / protocol
01.36)
**Preset:** `activate_100w_charging` — **Activate 100 W charging** (backend
preset contract `control_charging_preset_v1`, deployed in commit `5c27368`)
**Execution:** supervised operator session `aa28b882-726b-46e9-96d9-94e112ffef35`,
2026-12-22 15:31:08.443–15:34:06.072 UTC
**Scope:** read-only offline reconstruction of preserved evidence. No physical
write, automatic experiment, configuration change, service restart or preset
modification was performed by this investigation. All times are UTC unless
marked Vienna local (CET, UTC+1).

> **Evidence boundary.** Raw telemetry, audit rows, recovery snapshots and API
> state remain private under `.private-evidence/` (SHA-256 manifests verified;
> no credentials, serials or production configuration copied). Operator-
> supplied independent Emonio observations are external evidence with explicit
> timing and boundary limitations; they were not acquired or integrated by
> SOFAR Monitor and no raw Emonio recording exists in this repository for this
> execution.

## 1. Evidence preservation

Three private, read-only, SHA-256-verified bundles preserve the execution and
the comparison windows:

| Bundle | Window / content | Preserved evidence |
|---|---|---|
| `.private-evidence/ari-preset-physical-execution-20261222T153458Z/` | 2026-12-22 15:15:00–15:34:58 UTC (**16 min 21.6 s preceding activation**, complete execution, and 52 s after restoration) | 1,234 cycles, 66,406 measurements, 11,038 raw blocks, 2,448 auxiliary snapshots, 4,331 auxiliary blocks, 4,313 auxiliary values, 13 System Log DB rows, 77 manifest files; read-only `control-audit.sqlite` and `system-log.sqlite` snapshots, recovery snapshots, API control/presets/readiness/latest/events/application/status state; root and telemetry SHA-256SUMS verified |
| `.private-evidence/ari-supplemental-window-20261222T150000Z-151600Z-20261222T153631Z/` | 15:00:00–15:16:00 UTC | 1,078 cycles, 57,422 measurements, 9,203 raw blocks, 1,764 auxiliary snapshots and audit/System Log snapshots preserving supplemental sessions `054ff3bb…` and `6bc55b5a…`; SHA-256SUMS verified |
| `.private-evidence/ari-preset-physical-execution-20261222T153458Z-activity-system-log/` | preset window 15:31:20–15:34:10 UTC | Read-only Activity Log (37 events, `interactive_activity_log_v1`) and System Log (47 events, `system_log_v1`) exports including all 10 mapped `control_preset_*` events; SHA-256SUMS verified |

The main bundle starts 16.4 min before the first preset stage command
(15:31:22.071 UTC) and ends at 15:34:57.9 UTC, after the preset session ended
with verified restoration (15:34:06.072 UTC). It includes raw Modbus words,
decoded/calculated measurements, BMS/diagnostics/passive readbacks, command
audit/readback records and preset execution events. No service, acquisition
worker, operator session or configuration was touched. A later unrelated
operator session started after this sealed window (15:37:01 UTC) was not
touched and is not part of this analysis.

## 2. Actual preset execution reconstruction

### 2.1 Initial configuration and final restoration

The session's verified original snapshot (15:31:08.443 UTC; fresh diagnostic
readbacks at 15:30:09–15:30:15 UTC) matched the historical §9.23 initial
configuration: mode 0, `Gdes/Blo/Bup = 0/0/0 W` (`0x1110=[0]`,
`0x1187=[0,0,0,0,0,0]`), remote power block flags 0/Q 0/PF raw 100/export
1000/import 1000, feed-in mode/limit 0/0, allowed feed-in/import 0/0,
timeout/action 0/0, remote on/off 1, unbalanced support 1. Battery SOC 83 %,
temperature 8 °C, battery current limits 1.33 A charge / 13.33 A discharge,
BMS alarms `[4096,0]`, supported fault words all zero, PV1/PV2 power 0 W.

All 4 automated stage commands and all 4 later follow-up commands were FC16
writes acknowledged and immediately FC03-readback verified (`match=true`):

| Command audit ID | Time UTC | Register / raw words | Change | Readback / verification |
|---:|---|---|---|---|
| 362 | 15:31:22.071874 | `0x1110` `[3]` | mode 0→3 | `[3]`, match |
| 363 | 15:31:23.702822 | `0x1187` `[65535,65436,0,350,0,400]` | Gdes −100, Blo 350, Bup 400 W | identical, match |
| 364 | 15:31:30.069486 | `0x1187` `[65535,65436,0,150,0,400]` | Blo 350→150 W | identical, match |
| 365 | 15:31:35.235102 | `0x1187` `[65535,65436,0,100,0,400]` | Blo 150→100 W | identical, match |
| 366 | 15:33:41.664223 | `0x1110` `[0]` | **operator manual** mode 3→0 | `[0]`, match |
| 367 | 15:34:02.299171 | `0x1110` `[3]` | restoration step 1: mode 0→3 | `[3]`, match |
| 368 | 15:34:03.690920 | `0x1187` `[0,0,0,0,0,0]` | restoration step 2: schedule −100/100/400→0/0/0 | identical, match |
| 369 | 15:34:05.956892 | `0x1110` `[0]` | restoration step 3: mode 3→0 | `[0]`, match |

The preset itself performed **no automatic restoration or session end**. The
operator manually switched to mode 0 at 15:33:41.664 (119.65 s after preset
completion), leaving the stored schedule −100/100/400 active in Passive until
the existing **Restore & finish** action ran. Restoration entered Passive
temporarily (0→3), zeroed the schedule, then restored mode 0; restoration was
verified at 15:34:05.978 UTC and the session ended `ended_after_physical_restoration`
at 15:34:06.067 UTC. State at the post-restoration snapshot (15:34:58 UTC) was
mode 0, schedule 0/0/0, other settings unchanged, **no restoration obligation**.
Post-restoration mode-0 tail (15:34:06–15:34:58, n=50 cycles): battery
−59.4 W (V×I −60.8 W), inverter +69.8 W (+35.4/−28.2/+59.6 W), PCC raw total
+1.2 W, LOAD/EPS 180 W, PV 0 W, residual +10.4 W—the same opposite-sign
oscillatory Self-use pattern as the historical post-session state.

### 2.2 Preset stages, timestamps, response verification and dwell

Preset started 15:31:21.587572 UTC and completed `succeeded` at
15:31:42.016135 UTC (**20.429 s total**). In the **Preset window**:
`charging_activation_successful=true`,
`battery_charging_stabilized_near_100w=true`,
`grid_power_optimization_achieved=null` with the explicit not-evaluated note.
All four stages ran in order; **no stage was skipped** and **no stage was
already at target** (each write changed the verified state).

| Stage | Stage event window UTC | Duration event / command→complete / command→next | Write→first battery target / all-metric settled | Response criteria & samples | Settled tail |
|---|---|---:|---:|---|---|
| 1 `passive_mode` | 15:31:21.594–15:31:22.130 | 0.536 / 0.058 / 1.631 s | — | mode readback `[3]`; no response block | — |
| 2 `activate_350w` | 15:31:22.135–15:31:29.590 | 7.456 / 5.888 / 6.367 s | 4.443 / 5.798 s | battery/PV only: target ≥200 W, 3 fresh stable cycles (6 fresh cycles total); samples 350 W at 15:31:27.814–29.140 | 3 cycles, 1.83 s (battery n=2; one paused cycle missing battery); 350 W, inverter −323.3 W, PCC −400 W |
| 3 `intermediate_150w` | 15:31:29.596–15:31:34.720 | 5.124 / 4.651 / 5.166 s | 3.037 / 4.433 s | battery/PV only: 100–250 W band, 3 fresh stable cycles (4 total); samples 150 W at 15:31:32.766–34.190 | 3 cycles, 1.98 s; 150 W, inverter −133.3 W, PCC −210 W; advanced **0.732 s** after all-metric settling and **0.515 s** after stage verification |
| 4 `final_100w` | 15:31:34.725–15:31:42.011 | 7.286 / 6.776 / 126.429 s* | 3.815 / 3.815 s | battery/PV only: 100 W ±20 W, 5 fresh consecutive cycles (7 total); samples 100 W at 15:31:38.586–41.412 | 166 cycles, 122.12 s; 100 W, inverter −83.9 W, PCC −155.8 W; held until operator mode-0 command at 15:33:41.664 |

\* Stage 4 command-to-next-command includes 122.6 s of sustained operator-held
100 W operation after preset completion.

**Settling and intermediate stabilization.** Command-to-all-metric settling
matched the historical §9.23 timings closely: 350 W 5.80 s vs historical
5.14 s; 150 W 4.43 s vs 4.44 s; 100 W 3.82 s vs 3.81 s (20 W tolerance against
published settled references). However, the preset's response check inspects
only fresh **battery power and PV** samples—not inverter AC/PCC settling—and
the intermediate 150 W command dwell was only **5.17 s** command-to-command
(vs **434.3 s** historical). It reached the historical 150 W battery,
inverter and PCC values, but the full settled point was present for only
~0.73 s before the final write; its short tail also carried a transitional
system-load indicator (`0x04AF` mean 116.7 W vs 72.8 W historical). The
intermediate charging therefore **briefly passed through and matched the
historical 150 W point but did not genuinely stabilize** as a sustained
operating state. The final 100 W state was sustained for 122.6 s (116.6 s
after preset completion), long enough for a matched steady-state comparison
but shorter than the historical 433.7 s.

## 3. Reconstructed electrical operating points and historical comparison

Values below are means over the stated settled intervals; signs are preserved
SOFAR telemetry signs (battery positive = charging; inverter positive = AC
output, negative = AC-side draw; PCC raw negative = import under the preserved
normalizer, normalized import = −raw; LOAD/EPS is consumption-positive).
Active power has 10 W register quantisation. Missing paused samples were not
filled. "Calculated S/PF/nonactive" use per-phase V×I from inverter AC
voltages and PCC currents; reported PCC Q/S/PF registers are raw zero /
mask-unsupported and are not treated as physical zeros.

### 3.1 Matched 350 W operating point

| Source / state | n / settled duration | Battery P / V×I / I / V | Inverter AC total (L1/L2/L3) W | PCC raw total (L1/L2/L3) W | PCC mean I A | Calc. S / PF | LOAD total W | `0x04AF` W | PV W | DC bus V | Residual P W |
|---|---|---:|---|---|---:|---|---:|---:|---:|---:|---:|
| **New preset 350 W tail** | 3 cycles / 1.83 s (battery n=2) | +350.0 / +351.65 / 0.88 A / 399.6 V | −323.3 (−100.0/−160.0/−53.3) | −400.0 (−140.0/−130.0/−130.0) | 7.798 | 5268.5 VA / −0.0759 | 160.0 | 70.0 | 0 | 674.6 | +25.0 |
| Original §9.23 350 W settled after 5 s | 16 cycles / 11.06 s | +350.0 / +354.18 / 0.88 A / 402.5 V | −327.5 (−90.0/−170.0/−60.0) | −399.4 (−130.0/−138.1/−131.3) | 7.913 | 5370.7 VA / −0.0744 | 180.0 | 63.1 | 0 | 678.1 | +22.7 |
| Dec19 zero-PV Blo=320/Bup=400/Gdes=0 settled | 47 cycles / 36.6 s | +320.0 / +323.34 / 0.81 A / 400.0 V | −306.4 (−91.5/−160.2/−43.0) | −377.4 (−130.9/−126.0/−120.6) | 7.799 | 5293.0 VA / −0.0713 | 177.2 | 70.2 | 0 | 678.9 | +13.6 |
| Dec19 zero-PV Blo=330/Bup=400/Gdes=0 settled | 17 cycles / 14.4 s | +330.0 / +332.27 / 0.83 A / 400.3 V | −305.3 (−70.0/−164.1/−60.0) | −380.0 (−120.0/−131.2/−128.8) | 7.754 | 5254.9 VA / −0.0723 | 180.0 | 75.3 | 0 | 679.9 | +24.7 |
| Dec19 PV-supported Blo=350 (PV ~186 W; **not zero-PV**) | 40 cycles / 32.4 s | +350.0 / +352.69 / 0.88 A / 400.8 V | −161.8 (−33.8/−113.8/−5.8) | −235.3 (−83.3/−77.8/−74.3) | 7.739 | 5258.0 VA / −0.0447 | 178.3 | 75.5 | 185.8 | 682.9 | +2.5 |

At 350 W the new preset's battery, inverter total/phases and PCC total/phases
match the historical zero-PV state within ~1 register step per phase
(new−original total diffs: battery 0, inverter +4.17 W, PCC −0.63 W; max phase
difference 10.0 W; DC bus −3.5 V; residual +2.3 W; LOAD/EPS −20 W). Dec19
high-Blo references used Gdes=0 and thus are supporting activation evidence
rather than an exact Gdes match; the preset and original manual experiment
both used Gdes=−100 W. The Dec19
PV-supported Blo=350 state is a different electrical regime: PV supplies
~186 W, inverter AC becomes negative only ~−162 W instead of −328 W, PCC
import falls to 235 W, and residual is ~+2.5 W.

### 3.2 Matched 150 W operating point

| Source / state | n / settled duration | Battery P / V×I / I / V | Inverter total (L1/L2/L3) W | PCC raw total (L1/L2/L3) W | PCC mean I A | Calc. S / PF | LOAD W | `0x04AF` W | DC bus V | Residual P W |
|---|---|---:|---|---|---:|---|---:|---:|---:|---:|
| **New preset 150 W tail** | 3 cycles / 1.98 s (only 0.73 s before next write) | +150.0 / +151.58 / 0.38 A / 398.9 V | −133.3 (−30.0/−93.3/0.0) | −210.0 (−70.0/−70.0/−70.0) | 7.750 | 5239.2 VA / −0.0401 | 160.0 | 116.7 (transitional) | 673.4 | +16.7 |
| Original §9.23 150 W settled after 5 s | 559 cycles / 429.3 s | +150.0 / +152.66 / 0.38 A / 401.7 V | −129.2 (−28.5/−102.5/+1.1) | −201.8 (−68.6/−68.6/−64.6) | 7.853 | 5325.8 VA / −0.0379 | 180.4 | 72.8 | 678.5 | +20.8 |
| Labor Phase C Self-use capacitor reference (**not 150 W**) | 249 cycles / 248.5 s | +77.7 / +80.36 / 0.20 A / 405.8 V | −59.6 (+25.1/−75.0/−9.5) | +0.56 (+0.40/−0.24/+0.40) | 7.446 | 5175.2 VA / +0.0001 | 161.1 | 0 | 692.2 | +18.0 |

No zero-PV 150 W plateau exists in the preserved Dec19 or Labor datasets; the
nearest zero-PV Dec19 post-trigger states were Blo 66 W (+69.3 W) and Blo 50 W
(+50.0 W). The new 150 W tail matches historical totals within ~8.2 W (PCC)
and ~4.1 W (inverter), phases within ~9.2 W (one LSB), but rests on only 3
telemetry cycles; its 0x04AF/system-load value had not settled (116.7 vs
72.8 W), and it was not held long enough for an independent steady-state
measurement. This is the most important **procedural/path difference** from
the historical experiment.

### 3.3 Matched 100 W operating point and supporting 100 W states

| Source / state | n / settled duration | Battery P / V×I / I / V | Inverter total (L1/L2/L3) W | PCC raw total (L1/L2/L3) W | PCC mean I A | Calc. S / PF | LOAD W | `0x04AF` W | PV W | DC bus V | Residual P W |
|---|---|---:|---|---|---:|---|---:|---:|---:|---:|---:|
| **New preset 100 W settled tail** | 166 cycles / 122.1 s | +100.0 / +104.09 / 0.26 A / 400.3 V | −83.9 (−7.2/−80.5/+3.7) | −155.8 (−48.5/−51.0/−56.3) | 7.764 | 5249.7 VA / −0.0297 | 171.7 | 72.0 | 0 | 675.4 | +16.1 |
| Original §9.23 100 W settled after 5 s | 569 cycles / 428.7 s | +100.0 / +104.53 / 0.26 A / 402.5 V | −82.6 (−13.8/−77.9/+10.3) | −153.2 (−53.0/−50.6/−49.7) | 7.826 | 5311.4 VA / −0.0289 | 175.7 | 70.8 | 0 | 678.3 | +17.4 |
| Supplemental `054ff3bb` Blo=100/Gdes=0 after 338 W trigger | 43 cycles / 31.6 s | +100.0 / +104.43 / 0.26 A / 401.7 V | −80.0 (−10.0/−78.1/+1.9) | −153.0 (−50.0/−50.0/−53.0) | 7.748 | 5245.7 VA / −0.0292 | 170.0 | 72.8 | 0 | 675.8 | +20.0 |
| Supplemental `054ff3bb` Blo=100/Gdes=−100 after trigger | 46 cycles / 33.6 s | +100.0 / +104.57 / 0.26 A / 402.2 V | −89.1 (−2.0/−90.4/+3.7) | −155.2 (−43.9/−60.7/−50.7) | 7.769 | 5266.4 VA / −0.0295 | 170.0 | 71.3 | 0 | 676.6 | +10.9 |
| Dec19 zero-PV post-trigger Blo=66 (**nearest below 100 W**) | 28 cycles / 22.7 s | +69.3 / +67.87 / 0.17 A / 399.2 V | −56.4 (−3.6/−75.4/+23.6) | −131.8 (−48.9/−41.4/−41.4) | 7.774 | 5281.6 VA / −0.0250 | 180.0 | 74.6 | 0 | 681.1 | +13.0 |
| Dec19 zero-PV post-trigger Blo=50 | 836 cycles / 666.2 s | +50.0 / +52.50 / 0.13 A / 398.5 V | −34.9 (−1.0/−64.7/+28.2) | −106.8 (−38.3/−33.0/−35.5) | 7.731 | 5243.4 VA / −0.0204 | 171.8 | 71.8 | 0 | 677.7 | +15.1 |
| Dec19 PV-supported Blo=100 (**PV ~186 W**) | 228 cycles / 178.5 s | +100.0 / +103.29 / 0.26 A / 402.6 V | +68.8 (+23.5/−32.8/+77.9) | −1.93 (−1.97/−0.44/+0.48) | 7.692 | 5169.4 VA / −0.0004 | 173.4 | 70.7 | 186.1 | 671.4 | −17.4 |
| Labor Phase C Self-use capacitor reference (**77.7 W**) | 249 cycles / 248.5 s | +77.7 / +80.36 / 0.20 A / 405.8 V | −59.6 (+25.1/−75.0/−9.5) | +0.56 (+0.40/−0.24/+0.40) | 7.446 | 5175.2 VA / +0.0001 | 161.1 | 0 | 0 | 692.2 | +18.0 |

At 100 W the new preset matches the historical §9.23 SOFAR-reported point
very closely: new−original differences are battery 0 W, inverter total
−1.29 W (phases +6.61/−2.56/−6.56 W), PCC total −2.55 W (phases
+4.48/−0.38/−6.64 W), PCC mean current −0.063 A, calculated apparent power
−61.7 VA (~1.2 %), calculated PF −0.001, LOAD/EPS −4.0 W, `0x04AF` +1.28 W,
DC bus −2.86 V, residual P −1.29 W. Differences are within one 10 W register
step per phase (plus small current/voltage shifts); battery voltage is ~2 V
lower at 100–350 W and DC bus ~2.9–5.1 V lower. Per-phase distribution
and currents remain the same sign pattern: inverter L2 dominant negative,
L1/L3 near zero to slightly positive/negative; PCC active evenly spread
negative across phases; large calculated PCC reactive/apparent current
(~5.25 kVA) with reported Q/S/PF fields still mask-unsupported/raw zero.

### 3.4 Supplemental and Dec19 supporting observations

* **Supplemental session `054ff3bb…` (15:07:47–15:10:48):** started from
  restored mode 0. Blo=100/Gdes=0 before any trigger stayed in the low branch
  (+9.0 W battery, inverter +10.0 W, PCC −51.4 W, residual +19.0 W). A
  high-Blo=338/Gdes=0 command triggered +340 W battery / −313.6 W inverter /
  −373.6 W PCC; Blo=100 after it settled to +100 W / −80.0 W / −153.0 W
  (residual +20.0 W); Blo=304 settled to +300 W / −287.1 W / −361.3 W; and
  Blo=100/Gdes=−100 settled to +100 W / −89.1 W / −155.2 W (residual
  +10.9 W). It was restored to mode 0/0/0 before the next session.
* **Supplemental session `6bc55b5a…` (15:12:16–15:14:36):** new session after
  restoration, mode 3 with Blo=50/Bup=400/Gdes=0. It stayed in the low branch:
  +4.6 W battery, inverter +9.9 W, PCC −56.4 W, residual +14.5 W—no persistent
  high-Blo trigger state carried across the restoration/mode-0 boundary.
* **Dec19 high-Blo activation evidence:** zero-PV Blo=320 (10:12:39 UTC) and
  Blo=330 (10:59:38 UTC) triggered 1:1 tracking (+320/+330 W battery,
  −306/−305 W inverter, −377/−380 W PCC, residual +13.6/+24.7 W, PV 0 W,
  SOC 58 %, temp 7 °C). Subsequent Blo=66 and Blo=50 tracked +69.3 and
  +50.0 W with PPV 0 W. The later PV-supported Blo=350 and Blo=100 states
  (PV ~186 W) had **positive** inverter AC output (+69 W at Blo100) and
  near-zero PCC (−1.9 W) only because PV supplied the charging energy; they
  are not zero-PV matches and have a negative PV-inclusive residual
  (−17.4 W at Blo100).

## 4. Energy balance, residual, BMS/diagnostics and system logs

* **SOFAR-reported AC partition:** in the new 100 W settled state,
  PCC raw −155.78 W ≈ inverter raw (−83.86 W) − `0x04AF` (+72.05 W), with
  residual identity error ~0.12 W (original 100 W: −153.23 vs −82.57 −70.77
  = −153.34, error ~0.11 W). `0x04AF` behaves as the unsigned/clamped
  reporting partition `max(0, inverter_raw − pcc_raw)`, not an independent
  load meter (cf. Labor Phase C where this expression is negative and
  `0x04AF=0`). The reported stream is internally coherent at that reporting
  layer; it does not validate the absolute PCC boundary.
* **DC residual:** new 100 W `P_bat + P_inv − P_PV` = **+16.14 W**
  (V×I residual +20.23 W), original 100 W +17.43 W (+21.96 W), Dec19
  zero-PV states +13.6 to +24.7 W, Labor Phase C +18.03 W (+20.72 W). The
  same positive ~16–22 W reported battery-minus-AC residual persists across
  all zero-PV charging states and sites; it is not resolved by this preset.
* **BMS/faults/DC-bus diagnostics:** throughout the preset window
  `battery_current_limits` was 39/39 reads `[133,1333]` = 1.33 A charge /
  13.33 A discharge (actual charge current ≤0.88 A), `bms_alarms` 26/26 reads
  `[4096,0]` (bit 28 unchanged), all supported fault words zero, BMS realtime
  raw semantics documented-unverified (capacity 98 %, raw pack voltage
  531–532→53.1–53.2 V catalogue scale inconsistent with ~400 V battery,
  current 0.0 A, cell temperature 8.0 °C, SOC 99, SOH 100, protection 0/0).
  No `diagnostics_internal` snapshot fell inside the execution window; nearest
  before (15:29:35 UTC) had positive/negative half-bus 336.7/336.6 V and
  balance current 0 A, nearest after (15:34:54 UTC) 336.5/336.5 V and 0 A
  (leakage 2 mA both). Main telemetry DC bus during the 100 W settled tail
  was 675.45 V (range ~673.0–677.5 V). The original manual window had the
  same current limits/alarms/zero faults; no internal snapshot fell inside
  its 14:45–15:03 window either (nearest 14:44:58 337.8/337.9 V; 15:04:47
  337.1/337.1 V).
* **System Log / Activity Log / audit:** the control audit chain recorded
  session events 1305–1334 including 10 `interactive_control_preset_*`
  events and all physical commands 362–369. The read-only System Log export
  mapped 10 `control_preset_*` events (started, 4 stage started, 4 stage
  verified, completed) plus schedule/mode transitions, verified commands,
  restoration and session-end events; Activity Log returned 37 events in the
  window. No missing/failed/refused preset stage occurred.

### 4.1 Operator-supplied independent Emonio observations and limits

The operator reports independent Emonio P3 active **grid import ≈100 W while
the battery was charging ≈100 W** during this execution, and an earlier
favorable independent observation of **≈37.69 W grid import during ≈150 W
battery charging**. These are retained as **operator-supplied external
evidence**, with explicit limitations:

* No raw Emonio record, sample timestamps, sampling interval, clock offset,
  CT orientation/ratio, phase values or uncertainty were supplied/preserved
  for these two observations; they are not integrated into SOFAR or treated
  as validated Modbus measurements.
* The current 100 W final stage persisted ~122 s, so a steady-window Emonio
  comparison is plausible; the preset's 150 W intermediate stage lasted only
  ~5.2 s total (~0.73 s after full settling), so an independent 5 s Emonio
  observation cannot reliably characterize the new 150 W stage. The earlier
  ≈37.69 W observation likely refers to the historical long 150 W state, but
  its exact timing/window is not supplied.
* Installation drawing topology (2026-12-19): Emonio is upstream of both the
  experimental transformer-fed DC branch and the CHINT DTSU666 on the
  inverter GRID branch; the delta capacitors are on the LOAD output. Even
  with the experimental DC input reported disconnected, no native CHINT
  capture exists for this execution, and SOFAR PCC is a processed/mixed
  reporting chain (mask-unsupported Q; historical Emonio/SOFAR phase
  discrepancies at ~−6.2 kvar show ~1.8–3.6° phase error can shift 66–142 W
  per phase while totals nearly cancel). A SOFAR-reported 155.8 W import vs
  Emonio ~100 W (≈56 W difference) therefore spans real boundary/processing
  and phase-angle uncertainty.
* **Physical consistency constraint:** with PV reported 0 W, capacitors are
  reactive elements and cannot supply sustained real energy. If the battery
  is physically charging at ~100 W, the grid/other source must supply at
  least ~100 W plus losses; the operator's ~100 W Emonio import is consistent
  with grid-sourced battery charging (indeed close to the 82–84 W inverter AC
  draw plus ~16 W reported residual). Conversely, the earlier ~37.69 W import
  during 150 W charging cannot alone supply 150 W battery charging at reported
  inverter AC draw ~129 W plus residual with zero PV; it requires either an
  unmeasured/unaccounted path, timing/boundary/phase-angle error in the
  Emonio observation, or a battery-charging measurement artifact. It cannot
  be accepted as proof of near-zero-grid charging. Both the historical and
  new observations agree on the essential research conclusion: **nonzero
  public-grid import remains, and zero-grid / negative-phase-transfer
  charging is not demonstrated.**

## 5. Path dependence, omitted commands and firmware-model interpretation

**Measured comparisons:**

* **Omitted preceding commands:** the historical §9.23 session wrote
  `0/166/400`, `+103/166/400`, `−63/166/400`, `−100/166/400`,
  `−100/200/400` before the `−100/350/400` trigger. The preset omitted all
  five and went mode 0→3→`−100/350/400`. It still reproduced the 350 W
  trigger and subsequent 150→100 W tracking. The omitted low-branch/Gdes
  pre-history was therefore **not required for activation in this run**.
  The high-Blo=350 trigger itself was **retained**, so this does not show
  that the high-Blo transition is unnecessary.
* **Initial DS regulation state / starting configuration:** both sessions
  started from the same verified mode 0, schedule 0/0/0, remote
  power/feed-in/timeout/unbalanced configuration, zero reported PV, SOC
  83–84 %, 8 °C, same 1.33 A charge limit, BMS alarm `[4096,0]`, zero faults.
  The supplemental session before the preset also restored exactly to
  0/0/0/mode 0; the new session was not started from a corrupted config.
  Starting SOC/battery voltage differed slightly (new 100 W V 400.3 V vs
  402.5 V; new stage SOC 83 vs 84 %), consistent with small active-power
  offsets (~1–3 W), not the PCC discrepancy.
* **Gdes history:** historical pre-trigger Gdes changes had no detectable
  response in the low branch; both historical post-trigger and the preset
  used fixed Gdes=−100 W after the high-Blo trigger. No post-trigger Gdes
  step was performed in either; **zero-PV post-trigger Gdes sensitivity
  remains unresolved**. Verified §9.22 DS equations and the existing offline
  model (`research/models/simulate_ds_passive.py`) show negative Gdes is
  pinned at an active Blo lower bound, and direct vs via-Blo320 replay
  converges to the same steady state under tested constant synthetic
  feedback; measured 350→150→100 battery tracking is consistent with the
  Blo-bound/helper-clamp explanation. Hidden internal flags/channel states
  (`3C5@22`, `F15E`, `F146/F14E`, `3C2@38/2A`, channel states) remain
  unobserved.
* **Intermediate holding duration:** new 150 W dwell 5.17 s vs historical
  434.3 s did not prevent the final 100 W reported operating point from
  matching historical telemetry within quantisation, and Dec19 short steps
  (Blo 240/66/50) also tracked 1:1. Thus a long 150 W dwell was **not
  required for the final state** in this run. However the intermediate stage
  was not genuinely sustained (and 0x04AF/inverter/PCC settling had only
  ~0.7 s margin before the next write); a path effect on any long-duration
  150 W independent energy balance cannot be excluded from this execution.
* **Phase/current/voltage distribution:** 100 W inverter/PCC phase active
  patterns and total currents match historical within ≤6.6 W per inverter
  phase and ≤6.6 W per PCC phase (≤10 W quantisation); calculated
  apparent/nonactive ~5.25 kVA and PF ~−0.030 match within ~1.2 %/0.001;
  reported Q/S/PF are zero/mask-unsupported in both. The new run therefore
  reproduces the historical **reported** phase distribution; it supplies no
  independent phase-meter validation and no evidence that omitted commands
  caused a phase-path change.

**Firmware/evidence conclusion:** measured evidence **does not support**
omitted low-branch commands, Gdes history, or long intermediate dwell as the
cause of the new run's independent grid-import discrepancy. It shows the
shortened preset reproduces the historical SOFAR-reported register/electrical
state, including the grid-importing PCC relationship, while the independent
Emonio ~100 W import at 100 W charging is a genuine residual **grid-supply**
observation compatible with AC-side charging. Hidden DS state is
unobservable, so path dependence cannot be universally excluded, but no
measured difference in this execution requires it.

## 6. Classification A–F

| Question | Classification | Basis / limits |
|---|---|---|
| **A. Historical register settings** | **Yes — reproduced exactly** | All four stages expected raw words, FC16 acknowledged, immediate FC03 readback matched; no skipped stage; mode/schedule restored exactly. |
| **B. Historical battery charging response** | **Yes at SOFAR-reported telemetry; caveats** | 350/150/100 W plateaus, currents 0.88/0.38/0.26 A, voltages ~400 V; final 100 W sustained 122 s; 150 W only ~5 s / ~0.73 s settled (not sustained); 350 W tail only ~1.8 s; no independent DC battery shunt. |
| **C. Historical inverter AC operating point** | **Yes at SOFAR-reported totals/phases within quantisation** | 100 W total −83.9 vs −82.6 W (phases within 6.6 W); 150 W −133.3 vs −129.2 W (short n=3 tail); 350 W −323.3 vs −327.5 W; minor voltage/DC-bus offsets; no independent AC terminal meter. |
| **D. Historical PCC operating point** | **Reported registers yes; independent physical point not reproduced/verified; favorable point not reproduced** | SOFAR PCC raw −155.8 vs −153.2 W at 100 W; −210 vs −201.8 W at 150 W; independent Emonio ~100 W import at 100 W (not zero-grid) vs earlier favorable ~37.69 W at 150 W; operator-supplied timing/boundary uncertainty; no synchronized native CHINT/Emonio capture. |
| **E. Historical phase-specific electrical distribution** | **Yes at SOFAR-reported phase/current/PF estimates; not independently metered** | 100 W active phase differences ≤6.6 W; currents ~7.6/7.9/7.8 A; calculated S/PF/nonactive close; reported phase Q mask-unsupported/zero in both; no independent phase meter. |
| **F. Desired independent physical energy balance** | **No — not achieved / not demonstrated** | Independent Emonio reports ~100 W grid import during ~100 W battery charging; earlier ~37.69 W at 150 W is itself nonzero and physically insufficient without another source/timing/boundary/artifact; SOFAR positive residual +16.1 W persists; no synchronized independent AC/DC balance. |

## 7. Most significant measured differences and smallest justified next step

1. **The independent-meter discrepancy is the dominant difference:** SOFAR
   reported PCC import 155.8 W at the 100 W charging state and 201.8 W at
   150 W; operator Emonio reports ~100 W import at 100 W charging (still
   substantial public-grid import) and an earlier favorable ~37.69 W at
   150 W. The new preset reproduced the **historical SOFAR-reported**
   operating point almost exactly, not the earlier favorable independent
   observation. The difference between new and historical reported telemetry
   is small (≤4 W totals, ≤10 W phase, 1–3 W residual changes); the problem
   is not a failure to reproduce the historical register/telemetry response.
2. **The intermediate 150 W stage was shortened from 434 s to 5.17 s**
   (settled ~0.73 s before advancing), and response verification checks
   battery/PV only, not inverter AC/PCC/system-load settling. It matched the
   historical 150 W register values while passing through, but cannot be
   called genuinely stabilized; its short 0x04AF/inverter tail was
   transitional.
3. **Small reported differences:** battery voltage ~2 V lower and DC bus
   ~2.9–5.1 V lower at the same target powers; LOAD/EPS −4 W at 100 W and
   −20 W at 350/150 W; PCC calculated apparent −1.2 %; all within/near 10 W
   register quantisation except DC/voltage shifts; BMS/fault state unchanged.
   The positive DC residual remains ~+16–22 W as in historical/Labor states.

**Recommended smallest scientifically justified next investigation (read-only
instrumentation during the existing supervised workflow; no control/firmware/
configuration/capacitor change):**

* Repeat the already-authorized supervised preset once and, after its
  reported success, **leave the final 100 W state in place for at least 5 min**
  (the preset already persists until Restore & finish—no code or setting
  change needed). If a 150 W independent comparison is required, hold the
  existing manual 150 W state ≥60 s separately rather than relying on the
  preset's ~5 s intermediate stage.
* During that window capture **synchronized, clock-offset-recorded independent
  measurements**: Emonio P3 per-phase active/reactive/current/voltage with raw
  timestamps, a native CHINT DTSU666 **receive-only** capture on the inverter
  GRID branch (no second master/transmit), and an independent calibrated DC
  battery clamp/shunt; preserve raw SOFAR words/audit alongside. Compare
  matched ~60–180 s steady windows, not single samples, and explicitly
  reconcile the Emonio upstream point, CHINT GRID branch, transformer-fed DC
  branch and LOAD/capacitor branch.
* This directly decides whether the ~100 W Emonio import at 100 W battery
  charging is real grid supply (test of physical energy balance), whether
  SOFAR PCC/`0x04AF` has a ~56 W boundary/phase/processing offset, and
  whether the earlier ~37.69 W observation was a timing/boundary artifact or
  a genuine source/configuration difference. No preset modification,
  firmware migration, capacitor/DC wiring change or automatic experiment is
  justified before those synchronized measurements.

## 8. Evidence classification

* **Verified measured/audit:** three sealed SHA-256-verified bundles; 4/4
  preset stage FC16 writes acknowledged and immediate FC03 readbacks matched;
  no skipped/already-at-target stage; complete event timestamps, response
  samples and dwell durations; exact restoration to mode 0/schedule 0/0/0 and
  session end; all matched operating-point statistics, phase/current/PF/
  residual tables, BMS/fault/DC-bus diagnostics, Activity/System Log event
  mappings above.
* **Verified calculated:** per-phase V×I apparent/PF/nonactive estimates,
  residual `P_bat+P_inv−P_PV` and `V×I+P_inv−P_PV`, AC reporting partition
  `inverter_raw − PCC_raw ≈ 0x04AF`, new−original differences and settling
  timings.
* **Operator-supplied external evidence:** Emonio ~100 W import during
  ~100 W charging and earlier ~37.69 W during 150 W charging; timing/window,
  sampling/clock, phase/CT and boundary details unavailable; not integrated
  into SOFAR and not treated as raw local measurements.
* **Verified static/offline (from prior §9.14–§9.22 and existing model):**
  DS clamp/helper-bound equations, negative-Gdes pinned behavior, direct vs
  via-320 replay convergence under tested synthetic feedback, reporting-chain
  processed/mixed PCC provenance.
* **Unproven/unavailable:** raw synchronized Emonio/CHINT data for this
  execution; independent DC battery shunt/calibrated AC boundary energy
  balance; true physical phase powers/phase-angle errors; hidden DS
  internal flags/channel states; post-trigger zero-PV Gdes/Bup/Q sensitivity;
  causal uniqueness of path history; exact reason the earlier favorable
  ~37.69 W observation disagreed with the ~150 W energy requirement.

## 9. Reproducibility

* Reusable analyzer: `research/measurement/analyze_ari_charging_preset.py`
  (read-only over the private bundles; writes sanitized `summary.json`,
  `operating_points.csv`, `stage_timeline.csv` to the private analysis output
  directory).
* Synthetic tests: `research/measurement/test_ari_charging_preset.py`
  (included in `research/verify_research.sh`; no device/network/private data).
* Private evidence paths are listed in §1; raw evidence stays ignored by Git.
