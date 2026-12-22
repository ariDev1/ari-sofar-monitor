# Labor sustained zero-PV battery charging and energy balance

Status: 2026-12-19, read-only historical analysis on branch
`research/external-energy-management`; **addendum 2026-12-21** adds the
30-minute read-only RS485 production observation in section 8. No Modbus write,
new physical request, service restart, firmware/configuration change, capacitor
change or new equipment access was performed. Labor remains autonomous and
read-only; the permanently connected delta capacitors were untouched. Source
databases/snapshots were read with SQLite read-only/query-only mode or from
already preserved exports; private raw extraction artifacts remain outside Git
and this document excludes serials, private network addresses, credentials and
raw captures.

This document answers the historical Labor questions in five parts: inventory
and sustained intervals (Phase 1), battery verification (Phase 2), AC energy
flow reconstruction (Phase 3), historical capacitor-transition evidence
(Phase 4), and conclusions/reproduction requirements (Phase 5). It extends,
without replacing,
[AC retrofit, external AC generation and Labor Self-use transition](ac-retrofit-external-generation-and-labor-transition.md),
[Unbalanced Support rejection, real-time power-control registers and signed AC
LOAD correlation](unbalanced-support-rejection-power-control-and-signed-load-analysis.md),
[PCC sample mode, native CHINT evidence and synchronized ARI/Labor measurement
plan](pcc-sample-mode-chint-synchronized-comparison-plan.md),
[ARI/Labor firmware semantics independent review](ari-labor-firmware-semantics-independent-review.md),
and the [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md).

## 1. Executive conclusions

| Question | Answer | Classification |
|---|---|---|
| Longest sustained zero-PV / positive-battery / near-zero-PCC intervals? | A canonical Labor dataset of 103,108 cycles (2026-12-11 14:40:59–2026-12-19 16:50:53 UTC, ~35.7 h in 33 activity blocks) has reported PV1 = PV2 = 0 W in **every** cycle. Using PV = 0, battery power > 0 and \|raw PCC total\| ≤ 10 W, with qualifying samples ≤ 15 s apart and window ≥ 600 s, there are **47 windows** totalling **25.93 h** (mean 33.1 min, longest **73.5 min**, 87.8 % qualifying duty). Strictly contiguous qualifying cycles without any excursion last at most **311 s** at 10 W (490 s at 20 W, 492 s at 50 W) because brief load/transient excursions interrupt the condition. | Measured/decoded; calculated window statistics |
| Is sustained battery charging independently corroborated? | Inverter-register evidence is internally consistent: battery voltage/current/power agree within the 10 W power LSB (power word is arithmetically derived from V×I), sign is validated by the EPS/off-grid discharge and AC-charging recovery events, and charge energy counters advance in the same direction and order of magnitude. However, there is **no independent calibrated AC/DC meter or validated BMS/PCU current**; BMS real-time words use unresolved scaling/scope and report SOC 3–12 points above inverter SOC. Physical charging is therefore **measured by the inverter and internally corroborated, but not independently corroborated**. | Measured; derived; independence limited |
| Source of charging energy? | **Not established.** At face value the stored AC channels do not supply the reported ~30–45 W battery charging: PV = 0 W, inverter AC is negative (small AC-side draw) and PCC raw total is ~0 W. Across the 47 windows, reported battery energy is +896.3 Wh (P word) or +970.4 Wh (V×I) while inverter AC energy is −270.3 Wh and PCC is −1.8 Wh; the unexplained DC/AC term `E_battery + E_inverter` is **+626.0 Wh (+24.1 W average; +700.1 Wh / +27.0 W using V×I)**, with top windows at ~30–45 W. Plausible explanations remain unmeasured/under-reported PCC import (the `0x1060=0` PCC source/CT/capacitor-current boundary), battery low-current offset/derivation, or an unmeasured DC/auxiliary path. None is proven. | Measured values; inferred hypotheses |
| Is net grid import established? | **No.** Stored PCC active power is near zero: −1.83 Wh over the 47 windows (≈ −0.07 W average). With 10 W per-sample quantization, an unvalidated offset and no independent Labor meter/Emonio, this neither proves zero true import nor excludes ~25–45 W import if charging is physical. The grid purchase/feed-in counters also advance nearly identically in 10 Wh steps and cannot resolve the question. | Measured ~0; true net import unproven |
| Does negative LOAD correlate with charging? | **No negative LOAD value exists** in all 103,108 canonical cycles (0 negative total/phase samples of `load_active_power_total` or phases). `0x0504` LOAD/EPS is always positive (mean 195.9 W in the 13 windows where acquired), while `0x04AF` system load is ~0–2 W during sustained charging. Periodic ~44 W system-load steps **reduce** battery charging (+38.3 W baseline → −9.0 W during steps) and increase inverter AC output (+43.2 W, mostly L2), with no persistent negative LOAD. | Measured; calculated association |
| Operator-described capacitor transition (~6.8 A/+47.6 W connected vs ~0.3 A/−56.6 W disconnected, 104.2 W difference, PCC ≈ 0)? | **Not located in retained Labor data.** The only low-PCC-current cycles are 115 cycles during the 2026-12-16 14:44–14:47 UTC state-3/fault event with PCC currents exactly 0.0 A; minimum nonzero phase currents are 6.03–6.83 A depending on source/phase. No capacitor state/current is stored, no ~0.3 A state exists, and battery power is stored in 10 W steps so +47.6/−56.6 W could only be external or averaged values. The closest recorded transitions are the EPS/off-grid event, its grid-recovery AC charging ramp, periodic load steps and a Dec 13 PCC-current level shift across a data gap (~7.9/8.0/8.2 A → ~6.9/6.7/6.8 A). | Absent from retained evidence |
| Conditions to reproduce at ARI? | Labor's measured regime is Self-use (`0x1110=0`), grid-connected operating state 2, PV reported 0, `0x1060` response unpopulated zero (not evidence of meter disabled), `0x1029=1` EPS enabled/no cold start, `0x1038=1` Unbalanced Support, safety profile 608, firmware V112351/protocol 01.08, BMS 10012, battery ~406 V, grid ~228/230/230 V 50 Hz, PCC currents ~6.8–8.2 A, inverter currents ~0.6–0.7 A on-grid, ~190–200 W reported LOAD/EPS, ~0–2 W system load, delta capacitors connected. ARI differs in firmware V120005/01.36, safety profile 1008, `0x1060=1`, BMS 10033, and has PV generation; its observed near-zero-PCC charging (~100 W with PCC ~0) was supported by PV1 ~183–186 W, while zero-PV Passive charging drew ~377 W normalized PCC import. Causal attribution and reproduction without extra grid energy remain unproven; no setting change is justified. | Measured configuration + inferred requirement |

---

## 2. Phase 1 — Historical inventory and sustained intervals

### 2.1 Source coverage, precedence and completeness

All historical Labor sources available in the workspace were extracted read-only
and unified into canonical per-cycle records keyed by `cycle_id`. Raw
measurement sources outrank EMS normalized frames; duplicate `cycle_id` rows had
**zero** value mismatches. Two preserved 2026-12-19 raw experiment snapshots
were included; the earlier pre-v0.6.4 backup and earlier snapshot were verified
as subsets of the v0.6.5 snapshot and are not double-counted.

| Source label | Source rows | Canonical cycles | Time range (UTC) | Cadence / notes |
|---|---:|---:|---|---|
| v0.6.5 operational snapshot | 51,785 | 51,785 | 2026-12-11 14:40:59–2026-12-13 15:58:49 | median 1.000 s; longest blocks 2026-12-11 18:06–20:36 and 20:42–22:50; 3.5 h gap 09:43–13:14 on Dec 13 |
| Pre-v9 backup (v8) | 4,895 | 4,895 | 2026-12-15 07:11:54–2026-12-16 08:13:48 | dense Dec 16 06:40–08:13; one stray Dec 15 cycle |
| Phase 4.1 pre-backup | 19,787 | 19,787 | 2026-12-16 14:30:47–20:34:45 | median 1.000 s, 99 % coverage ≤ 6 s; contains EPS/fault event and load episodes |
| Preserved raw experiment 1 | 5,041 | 1,897 | 2026-12-19 08:23:39–10:25:12 | raw decoded CSV snapshot; 3,144 overlapping cycles lower priority than experiment 2 |
| Preserved raw experiment 2 | 8,135 | 4,032 | 2026-12-19 09:09:14–15:11:28 | raw decoded CSV snapshot; 4,103 overlapping cycles lower priority than production live snapshot |
| Live production snapshot | 8,653 | 8,653 | 2026-12-18 15:05:30–2026-12-19 16:50:49 | live DB read inside read transaction; one stray Dec 18 cycle; dense Dec 19 10:44 onward; retention active during investigation |
| EMS normalized research DB | 27,678 frames | 12,059 | 2026-12-18 16:39:31–2026-12-19 16:50:53 | normalized frames; 15,619 frames matched raw cycles and were dropped; lacks PCC current fields; 24 h retention pruned earlier Dec 18 16:10–16:39 frames before extraction |
| **Canonical total** | **110,355** | **103,108** | **2026-12-11 14:40:59–2026-12-19 16:50:53** | 7,247 duplicate overlap rows removed; 0 value mismatches; 33 activity blocks > 60 s; ~35.7 h total span; 34.79 h covered by integration with gaps ≤ 15 s |

Field availability by source matters for interpretation:

* `pcc_current_l1/l2/l3` exist in all raw DB/CSV sources but **not** in EMS-only
  cycles (four of the top 15 windows are EMS-only Dec 18).
* `load_active_power_total` / phases (`0x0504`, signed AC LOAD/EPS) exist only in
  the preserved 2026-12-19 snapshots, live production snapshot and latest EMS
  frames (Dec 18–19); older raw sources contain only unsigned
  `active_power_load_system_reported` (`0x04AF`).
* `dc_bus_voltage` is sparse in raw DB windows (e.g. 514/4,092 cycles in the
  longest window) and complete in EMS normalized windows; absent in v0.6.5.
* BMS/auxiliary snapshots: 284 unique BMS real-time snapshots between
  2026-12-13 13:52 and 2026-12-19 16:48; energy-statistics snapshots cover
  2026-12-13 13:51–2026-12-17 08:10; lifetime counters have 65 observations
  between 2026-12-12 14:26 and 2026-12-17 08:09.

Every canonical cycle has **reported PV1 = PV2 = 0 W** (0 nonzero-PV cycles).
PV1/PV2 voltages are nonetheless present (~41.3 V and ~100.1 V in the longest
window) while PV currents are exactly 0.00 A; no measured PV power exists.

### 2.2 Definitions and integration method

* **Qualifying cycle:** reported `pv1_power = pv2_power = 0`, `battery1_power > 0`
  (charge-positive) and `|pcc_active_power_total| ≤ threshold` (10, 20 or 50 W;
  raw SOFAR PCC word preserved, export-positive/import-negative provisional).
* **Strict run:** consecutive qualifying cycles, broken by any non-qualifying
  cycle or gap > 15 s.
* **Tolerant regime window:** maximal window in which consecutive qualifying
  cycles are ≤ 15 s apart (tolerating brief excursions); start/end are first and
  last qualifying cycles. All cycles inside `[start, end]` are retained for
  statistics and energy integration, so duty and energy are honest window-wide
  values—not bridges over omitted cycles.
* **Energy integration:** trapezoidal integration of decoded power over actual
  per-measurement response timestamps, with allowed consecutive gaps ≤ 6 s and
  ≤ 15 s reported separately; no interpolation across longer gaps; coverage and
  missingness reported. 6 s vs 15 s changed aggregate battery energy by only
  4.33 Wh (0.48 %) and inverter energy by 1.14 Wh (0.42 %).
* **Sequential reads:** within-cycle median offset between battery and
  PCC/inverter timestamps is 0.22 s (p95 0.51 s, max 7.78 s on overrun cycles);
  PCC vs LOAD/EPS is 0.42 s (p95 1.02 s). Sampling cadence is median 1.00 s
  (raw sources), 1.47 s (EMS normalized). Quantities are same-cycle associations,
  not simultaneous samples.

### 2.3 Longest sustained windows (threshold 10 W, window ≥ 600 s)

Window-wide means/energies are shown; `duty` is the fraction of all cycles in
the window that satisfy the strict qualifying condition. The full 47-window
table is kept in the private analysis artifact `regimes_threshold10.csv`.

| # | Start–end (UTC, 2026) | Dur (s) | Cycles / duty | Mean bat W | Mean PCC W | Mean inv W | E bat Wh | E PCC Wh | E inv Wh | Sources |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | Dec16 14:53:23–16:06:54 | 4,412 | 4,092 / .835 | 39.24 | −0.43 | −2.68 | 48.1 | −0.51 | −3.5 | phase41 |
| 2 | Dec16 19:37:47–20:34:28 | 3,401 | 3,080 / .846 | 30.00 | −0.13 | −5.44 | 28.5 | −0.14 | −5.3 | phase41 |
| 3 | Dec19 10:13:59–11:09:49 | 3,350 | 2,040 / .881 | 43.40 | −0.32 | −8.28 | 40.3 | −0.20 | −7.7 | preserved + production |
| 4 | Dec18 20:06:51–21:02:32 | 3,342 | 2,174 / .872 | 44.47 | −0.10 | −8.14 | 41.1 | −0.02 | −7.5 | EMS normalized |
| 5 | Dec19 14:30:19–15:25:55 | 3,336 | 2,497 / .814 | 45.13 | −0.03 | −8.67 | 41.8 | +0.03 | −8.0 | production |
| 6 | Dec16 16:26:07–17:21:41 | 3,333 | 3,017 / .839 | 35.42 | −0.59 | −6.93 | 32.9 | −0.53 | −6.5 | phase41 |
| 7 | Dec18 17:56:19–18:51:28 | 3,309 | 1,969 / .867 | 46.60 | −0.19 | −8.72 | 42.2 | −0.11 | −7.8 | EMS normalized |
| 8 | Dec16 18:34:07–19:28:55 | 3,288 | 3,013 / .808 | 34.85 | −0.34 | −7.22 | 31.9 | −0.24 | −6.6 | phase41 |
| 9 | Dec11 21:07:51–22:02:38 | 3,287 | 3,019 / .911 | 29.58 | −0.32 | −14.89 | 26.9 | −0.26 | −13.6 | v0.6.5 |
| 10 | Dec11 18:58:00–19:52:25 | 3,265 | 3,008 / .895 | 26.74 | +0.06 | −15.13 | 24.3 | +0.06 | −13.8 | v0.6.5 |
| 11 | Dec12 09:05:00–09:59:21 | 3,262 | 2,990 / .916 | 26.97 | +0.30 | −16.73 | 24.5 | +0.32 | −15.2 | v0.6.5 |
| 12 | Dec18 16:52:15–17:46:26 | 3,251 | 2,008 / .892 | 47.68 | −0.49 | −8.47 | 42.7 | −0.37 | −7.5 | EMS normalized |
| 13 | Dec19 15:36:09–16:30:15 | 3,246 | 2,434 / .841 | 49.80 | 0.00 | −9.08 | 45.1 | −0.03 | −8.1 | production |
| 14 | Dec18 21:11:18–22:01:50 | 3,032 | 1,978 / .831 | 44.94 | +0.17 | −7.97 | 38.0 | +0.10 | −6.7 | EMS normalized |
| 15 | Dec13 13:56:34–14:43:16 | 2,802 | 2,586 / .830 | 18.01 | +0.28 | −8.60 | 13.9 | +0.19 | −6.7 | v0.6.5 |

Remaining 32 windows (1,640–2,700 s each) are similar; v0.6.5 Dec 11–12
charging is lower (~27–34 W) with larger negative inverter AC (~−14 to −17 W),
while Dec 16 and Dec 18–19 windows are ~30–50 W charging with inverter AC
~−5 to −9 W.

Threshold/sensitivity summary across all windows ≥ 600 s:

| Threshold / limit | 47-window total duration | E bat (P) Wh | E bat (V×I) Wh | E PCC Wh | E inv Wh | E sysload Wh | E LOAD/EPS Wh |
|---|---:|---:|---:|---:|---:|---:|---:|
| \|PCC\| ≤ 10 W, max gap 15 s | 25.93 h | +896.26 | +970.37 | −1.83 | −270.31 | +37.66 | +1,720.94 (13 windows, 8.81 h) |
| \|PCC\| ≤ 20 W, max gap 15 s | 26.36 h | +904.74 | +979.79 | −2.05 | −267.93 | +43.18 | +1,782.97 |
| \|PCC\| ≤ 50 W, max gap 15 s | 26.38 h | +904.89 | +979.94 | −2.33 | −267.13 | +44.05 | +1,785.35 |
| All retained canonical cycles (gaps ≤ 15 s) | 34.79 h covered | +915.49 | — | +1.12 | −109.36 | +242.67 | +2,262.27 (11.06 h) |

The 47 near-zero-PCC windows capture 896.3 / 915.5 Wh (98 %) of all retained
canonical integrated battery energy while covering 25.93 h. Significant gaps
remain: Dec 11 22:50–Dec 12 08:38, Dec 13 09:43–13:14, Dec 13 15:58–Dec 16
06:40 (apart from one stray cycle), Dec 16 08:13–14:30, Dec 16 20:34–Dec 18
16:39 (EMS-only from Dec 18 16:39), Dec 19 11:29–14:12. Provenance missingness:
the earlier Dec 18 16:10–16:39 EMS window was pruned by 24 h retention before
extraction; live production/EMS DBs were exported inside read transactions
because retention was active.

Strict contiguous runs are much shorter: at 10 W, longest 311.3 s (203 cycles,
2026-12-13 08:13:56–08:19:07), 231 runs ≥ 60 s, only 1 ≥ 300 s, none ≥ 600 s;
at 20 W longest 490.5 s, 338 runs ≥ 60 s, 2 ≥ 300 s; at 50 W longest 492.4 s,
366 runs ≥ 60 s, 6 ≥ 300 s. The sustained phenomenon is a high-duty regime with
brief excursions, not an uninterrupted word sequence.

---

## 3. Phase 2 — Battery verification

### 3.1 Per-window battery measurements (top windows)

`P` = reported battery power; `V×I` = calculated product of the two separate
battery-interface register words; `P−V×I` is the per-cycle mean residual.

| # | Mean V (V) | Mean I (A) | V×I (W) | P (W) | P−V×I (W) | E bat P / V×I (Wh) | SOC first→last | Temp °C | DC bus mean V (n) | BMS snapshots / raw word4 (SOC%) vs inverter |
|---:|---:|---:|---:|---:|---:|---|---|---:|---|---|
| 1 | 406.41 | 0.10 | 41.71 | 39.24 | −2.47 | 48.1 / 51.2 | 86→86 | 22.0 | 683.03 (514) | 14 / 95 vs 86 (+9) |
| 2 | 406.41 | 0.08 | 32.62 | 30.00 | −2.61 | 28.5 / 30.9 | 86→86 | 22.0 | 688.63 (345) | 10 / 95 vs 86 (+9) |
| 3 | 405.89 | 0.11 | 46.26 | 43.40 | −2.86 | 40.3 / 43.0 | 82→82 | 22.0 | 685.06 (402) | 34 / 94 vs 82 (+12) |
| 4 | 406.22 | 0.12 | 47.41 | 44.47 | −2.94 | 41.1 / 43.8 | 83→83 | 22.0 | 684.48 (2,174) | not present |
| 5 | 406.17 | 0.12 | 47.83 | 45.13 | −2.70 | 41.8 / 44.4 | 82→82 | 23.0 | 684.70 (266) | 55 / 93 vs 82 (+11) |
| 6 | 406.48 | 0.09 | 38.09 | 35.42 | −2.67 | 32.9 / 35.4 | 86→86 | 22.0 | 686.77 (308) | 11 / 95 vs 86 (+9) |
| 7 | 406.10 | 0.12 | 49.50 | 46.60 | −2.91 | 42.2 / 44.9 | 84→84 | 22.0 | 687.62 (1,969) | not present |
| 8 | 406.61 | 0.09 | 37.66 | 34.85 | −2.81 | 31.9 / 34.5 | 86→86 | 22.0 | 686.82 (293) | 11 / 95 vs 86 (+9) |
| 9 | 405.76 | 0.08 | 32.51 | 29.58 | −2.93 | 26.9 / 29.6 | 87→87 | 23.0 | not acquired | not present |
| 10 | 405.87 | 0.07 | 29.65 | 26.74 | −2.92 | 24.3 / 27.0 | 87→87 | 23.0 | not acquired | not present |
| 13 | 406.27 | 0.13 | 52.85 | 49.80 | −3.05 | 45.1 / 47.8 | 82→82 | 23.0 | 685.90 (211) | 40 / 93 vs 82 (+11) |
| 15 | 406.15 | 0.06 | 20.78 | 18.01 | −2.76 | 13.9 / 16.1 | 88→89 | 22.0 | 688.20 (235) | 8 / 91–92 vs 88–89 (+3) |

All 47 windows show `P−V×I` between about −2.4 and −3.1 W. Across all 103,068
cycles with V/I/P words: mean `P−V×I` = −2.25 W (positive-charging cycles
−2.86 W; negative cycles +2.83 W). The stored power word is arithmetically
consistent with the stored V and I words: with raw words `V_raw` (0.1 V) and
`I_raw` (signed 0.01 A), `P_raw ≈ round(V_raw × I_raw / 10000)` (10 W LSB)
within ±1 LSB in 103,066/103,068 cycles (exact in 77,595 with round-half-even;
87,727 with truncation toward zero). Thus **the battery power word is derived
from the same voltage/current interface, not an independent measurement**; the
systematic ~−2.8 W bias during charging is consistent with 10 W quantization/
rounding.

### 3.2 Sign validation, counters and independence

**Sign validation.** During the 2026-12-16 14:44–14:46 state-3 off-grid/fault
event battery power dropped to −173.8 W mean (V 404.3 V, I −0.438 A) while
inverter AC output and system load rose to +88.3 W; during the 14:48 recovery
ramp battery power rose from −10 W to +190 W while inverter AC and PCC raw went
negative (AC consumption/import). This supports battery positive = charging,
negative = discharging, and inverter positive = AC output, negative = AC-side
draw; the battery power/current sign has also been consistent with charge/
discharge counter direction. Absolute PCC sign remains `unvalidated_preserved`;
raw negative corresponds to observed import during the ramp.

**Counters.** Device counters are quantized (daily 0.01 kWh, lifetime 0.1 kWh),
their internal update cadence is not continuous, and they are believed to
integrate the same inverter battery measurement—so they corroborate persistence
and direction, not independent physical calibration. Observed tick granularity
during sustained ~40 W charging was roughly 10–17 min per 0.01 kWh daily step
(occasional 5–6 min steps) and ~1.8–2.4 h per 0.1 kWh lifetime step; the
internal update/rounding latency is not documented.

| Check | Counter observation | Integrated battery evidence | Assessment |
|---|---|---|---|
| Dec 16 14:31→20:30 (same inverter day, 5.99 h, continuous coverage) | `battery_charge_daily` +0.25 kWh; `battery_discharge_daily` +0.04 kWh | Positive power energy 199.8 Wh (V×I 215.0 Wh); negative 19.6 Wh (V×I 21.0 Wh); net 180.2 Wh (V×I 194.0 Wh) | Direction/order match; charge counter 16–25 % above P/V×I positive energy; discharge counter 2× measured negative energy; resolution and possible counter scaling/update differences limit precision |
| Dec 16 14:48→17:13 (0.99 coverage) | lifetime charge 1328.5→1328.6 kWh (+0.1 kWh) | net battery +85.9 Wh | Same order; lifetime tick resolution 0.1 kWh |
| Dec 16 17:13→19:03 (1.00 coverage) | lifetime charge 1328.6→1328.7 (+0.1 kWh); discharge unchanged | net +56.0 Wh | Counter advances faster than integrated power over this tick; cannot be treated as exact energy meter |
| Dec 16 14:48→19:03 | lifetime charge +0.2 kWh, discharge 0.0 kWh | net +142 Wh (P) | Confirms sustained net charging of ~0.1–0.2 kWh over 4.25 h; ~25–40 % discrepancy remains |
| Dec 12 14:26→Dec 17 08:09 (whole period incl. gaps) | lifetime charge 1326.2→1329.2 (+3.0 kWh); discharge 360.8→361.6 (+0.8 kWh) | all retained canonical cycles (34.79 h covered): battery +915.5 Wh net | Counters include unobserved intervals (data gaps); consistent in order of magnitude with retained charging plus gaps |
| Dec 16 06:41→20:30 | `grid_purchase_daily` +0.08 kWh and `grid_feed_in_daily` +0.08 kWh (both identical); lifetimes +0.1 each | Stored PCC ≈ 0 W over observed cycles | Both directional counters advance together in 10 Wh steps; not usable as independent net-grid validation at 25–45 W scale |

**SOC, BMS and DC bus.** Inverter SOC is 1 % quantized and remains constant
inside each sustained window (e.g. 86 % throughout 14:53–16:06 and
19:37–20:34; 82 % across Dec 19 windows; 83 % Dec 18; 88→89 % one Dec 13
window). It cannot resolve ~40 Wh changes (≤ 0.1–0.4 % of a ~10–40 kWh pack)
and drifts downward across days despite net reported charging, so SOC is not a
useful corroboration at this energy scale. BMS real-time snapshots (284 unique;
raw 8 words) show:

* word0 910–946; word1 524–526 (52.4–52.6 V, a pack-level voltage far below the
  ~406 V inverter battery bus); word2 signed −200…+170; word3 22–23; word4
  91–95; word5 100; protection words6/7 = 0.
* BMS word4 exceeds inverter SOC by +3 points (Dec 13) to +9…+12 points
  (Dec 16–19); mean +10.1 points across all 284 paired snapshots. Word0/10 is
  within ~0.5 of word4 (suggestive of 0.1 Ah remaining capacity on a ~100 Ah
  pack) but this is **not confirmed**.
* BMS word2 correlation with same-cycle inverter current varies from −0.45 to
  +0.66 by window, and its catalogue ×0.1 A scale would imply up to ±20 A,
  incompatible with inverter current ±0.2–0.3 A. Its true scale/sign/scope is
  unresolved; BMS current cannot corroborate the ~0.1 A charging current.
* No PCU-specific telemetry channel was found in the acquired catalogues/DBs;
  `internal_a`/`internal_b` are diagnostics blocks, not identified PCU
  measurements. BMS voltage/current/SOC are not merged with inverter battery
  telemetry.
* DC bus voltage (internal diagnostics) is 683.0–690.1 V mean across windows
  where acquired (ranges ~673–696 V), with sparse cycle coverage in raw DB
  snapshots; it does not establish a charging source.
* Battery temperature ~22–23 °C, SOH 100 %, operating state 2 (grid-connected
  where acquired), energy-management mode 0 (Self-use).

---

## 4. Phase 3 — AC energy-flow reconstruction, signs and boundaries

### 4.1 Boundaries and sign conventions

| Signal | Stored semantics / scale | Analysis convention | Evidence / status |
|---|---|---|---|
| Battery power `0x0606`, current `0x0605`, voltage `0x0604` | signed I16 ×10 W; I signed ×0.01 A; V ×0.1 V; `unvalidated_preserved` | Positive = charging (into battery) | EPS event discharge negative; recovery AC charging positive; counters align; signs qualitatively corroborated |
| Inverter AC total `0x0485` / phases | signed I16 ×10 W | Positive = AC output from inverter; negative = AC-side draw/rectifier | PV-supported charging at ARI has inverter positive; recovery ramp has inverter negative with PCC import; within-AC comparison with `0x04AF` matches on ARI in prior analysis |
| PCC total `0x0488` / phases | signed I16 ×10 W; total = exact phase sum (max diff 0 W in all 103,108 cycles); `sign_status=unvalidated_preserved` | Raw value preserved; explicit analysis transform `import = −raw` only where labelled | Raw negative observed during charging ramp and ARI zero-PV charging; true import/export polarity still not independently validated at Labor |
| `active_power_load_system_reported` `0x04AF` | U16 ×10 W (unsigned system load candidate) | Separate system-load signal; positive consumption | Correlates with inverter output and matches AC balance on ARI in prior analysis; mean 0–2 W in sustained Labor windows |
| `load_active_power_total` `0x0504` + phases `0x050C/14/1C` | signed I16 ×10 W; documented load-consumption-positive/feedback-negative; acquired only Dec 18–19 | Separate AC LOAD/EPS boundary; **not** whole-house load; excluded from grid balance | Always positive (0 negative of 26,638 cycles); mean 195.9 W versus system load 2.3 W; phase means 58.9/73.3/63.6 W; lifetime `load_energy` counters average ~17–21 W in earlier periods, revealing unresolved boundary/scale inconsistency |
| Reactive Q / S / PF | `pcc_reactive_power_total`, phase Q, reported S, phase PF raw zero in every retained cycle; capability masks declare unsupported; total PF ~−1.000 | Not treated as measured zero Q/S or unity PF | Cannot convert large PCC currents (~6.8 A) to reactive power; no measured angle available |

### 4.2 Window energy balances

Define, using stored signs (PV = 0 W in all cycles):

* `R_dc = E_battery + E_inverter` — unexplained energy not supplied by PV or by
  the inverter's reported AC-side draw (if battery is charging and inverter AC
  is negative, both terms make `R_dc` positive when energy appears without a
  matching measured input; conversion losses would make the required input
  larger, not smaller).
* `R_ac = −E_PCC + E_inverter − E_system_load` — AC-bus residual after explicit
  export-positive→import transform; should be ~0 plus losses.

| # | E bat P (Wh) | E bat V×I (Wh) | E PCC raw (Wh) | E inv (Wh) | E sysload (Wh) | R_dc P (Wh) | R_dc V×I (Wh) | R_ac (Wh) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 48.1 | 51.2 | −0.51 | −3.5 | 8.04 | +44.6 | +47.6 | −11.1 |
| 2 | 28.5 | 30.9 | −0.14 | −5.3 | 3.17 | +23.2 | +25.6 | −8.3 |
| 3 | 40.3 | 43.0 | −0.20 | −7.7 | 1.91 | +32.6 | +35.3 | −9.4 |
| 4 | 41.1 | 43.8 | −0.02 | −7.5 | 2.12 | +33.6 | +36.3 | −9.6 |
| 5 | 41.8 | 44.4 | +0.03 | −8.0 | 2.50 | +33.8 | +36.4 | −10.6 |
| 6 | 32.9 | 35.4 | −0.53 | −6.5 | 2.47 | +26.4 | +28.9 | −8.5 |
| 7 | 42.2 | 44.9 | −0.11 | −7.8 | 1.52 | +34.4 | +37.1 | −9.2 |
| 8 | 31.9 | 34.5 | −0.24 | −6.6 | 1.87 | +25.3 | +27.9 | −8.2 |
| 9 | 26.9 | 29.6 | −0.26 | −13.6 | 0.06 | +13.3 | +16.0 | −13.4 |
| 10 | 24.3 | 27.0 | +0.06 | −13.8 | 0.00 | +10.5 | +13.2 | −13.9 |
| 13 | 45.1 | 47.8 | −0.03 | −8.1 | 1.80 | +37.0 | +39.7 | −9.9 |
| **47 windows** | **896.3** | **970.4** | **−1.83** | **−270.3** | **37.7** | **+626.0** | **+700.1** | **−306.1** |
| Mean power | 34.6 W | 37.4 W | −0.07 W | −10.4 W | 1.45 W | **+24.1 W** | **+27.0 W** | **−11.8 W** |

Per-window `R_dc` mean power ranges +5.6 to +44.0 W (P-based; median 15.8 W)
and +8.9 to +47.3 W (V×I; median 18.6 W); all 47 windows are positive.
`R_ac` ranges −17.8 to −6.6 W (median −10.9 W), close to one 10 W LSB and
consistent with quantization/sequential sampling/system-load boundary rather
than a large AC-bus imbalance. The dominant anomaly is the DC/AC charging
residual of roughly 24 W average and 30–45 W in the strongest sustained windows.

### 4.3 Phase currents, voltage and phase redistribution

* PCC phase active powers are individually near zero: weighted means over the 47
  windows are −0.19 / −0.18 / +0.27 W (L1/L2/L3); total equals exact phase sum
  in every cycle. This is an arithmetic identity of the reported block, not
  independent validation.
* PCC phase currents are large and nearly balanced: Dec 11–12 windows
  ~7.86/8.19/8.14 A; Dec 13 13:56 onward and Dec 16–19 ~6.85–6.96 / 6.68–6.81 /
  6.75–6.81 A. Inverter phase currents are ~0.63/0.63/0.70 A; AC voltages
  ~228.5/230.1/230.5 V, 50 Hz. The ~6.8 A PCC current is ~10× the inverter
  current; it coexists with near-zero active P and no usable Q/S/PF. The
  off-grid EPS event shows inverter currents ~7.03/6.79/6.82 A while PCC
  currents are zero, consistent with a large reactive/circulating capacitor
  current shifting between measurement points when the grid disconnects, but
  the exact CT/topology/ownership remains unverified.
* During 61 sustained system-load segments (≥20 W for ≥10 cycles, Dec 16 after
  14:50, n = 2,488 cycles), system load rises 0 → 43.9 W; inverter AC output
  rises −10.9 → +43.2 W; battery power falls +38.3 → −9.0 W; PCC stays ~0
  (+0.04 W). Inverter phases are L1 −8.6 W / L2 +50.8 W / L3 +3.2 W, i.e. L2
  supplies the step while L1 shows small negative power. PCC currents shift
  mainly on L2 (6.79 → 6.34 A) with L1 6.91 → 6.92 A, L3 6.78 → 6.73 A, while
  all PCC phase active powers stay near zero. This is clear phase redistribution
  on the inverter/L2 side without measurable PCC phase exchange.
* `0x0504` LOAD/EPS is always positive and is a distinct internal inverter
  boundary from `0x04AF`; neither is an independent external meter. Its
  scale/boundary is not proven (lifetime load-energy counters over Dec 13–17
  advanced ~17–21 W average versus ~196 W on `0x0504`). It is excluded from the
  energy balance and cannot be used to infer negative/reverse load absorption.

### 4.4 Uncertainty and missing-data accounting

| Uncertainty source | Quantification | Handling |
|---|---|---|
| Power quantization | 10 W per sample for battery/inverter/PCC/LOAD | Means over thousands of samples; systematic offset unknown; single-sample classification uses ±10 W threshold bands |
| Battery V×I vs P | P−V×I mean −2.25 W overall, −2.86 W while charging; ±1 LSB agreement on raw arithmetic | Report both P-based and V×I-based energies; not summed |
| Integration gap | Changing max allowed gap 6 s → 15 s changes aggregate battery 891.9→896.3 Wh (+4.33 Wh, 0.48 %), inverter −269.2→−270.3 Wh (+1.14 Wh, 0.42 %), PCC −1.97→−1.83 Wh (+0.14 Wh) | Primary energies at ≤15 s; both reported; no interpolation across larger gaps |
| Cadence/coverage | Median 1.00–1.47 s; 33 activity blocks > 60 s; 47 windows cover 25.93 h; missing multi-hour gaps listed in §2.3 | Coverage and missingness explicit; no claim for uncovered periods |
| Sequential reads | Battery↔PCC/inverter median 0.22 s (p95 0.51 s); PCC↔LOAD/EPS median 0.42 s (p95 1.02 s) | Treated as same-cycle association, not simultaneous; phase/load step responses analyzed at cycle resolution |
| Sign/transform | PCC raw sign unvalidated; analysis import transform `−raw` only labelled | Stored values reported as raw; near-zero conclusions insensitive to sign |
| Missing fields | EMS-only cycles lack PCC currents; DC bus sparse in raw snapshots; LOAD/EPS only Dec 18–19; BMS scaling unresolved | Missingness retained as unavailable; no zero substitution |
| Counter semantics | 0.01/0.1 kWh quantization; update cadence unknown; daily reset timezone unresolved; purchase and feed-in counters advance identically in 10 Wh steps | Treated as corroboration/caution only, not primary energy balance |

---

## 5. Phase 4 — Historical capacitor-transition evidence

### 5.1 Search result

All canonical Labor cycles were searched for low PCC currents, state changes,
large adjacent-cycle power/current steps, and any stored capacitor state. There
is no capacitor connection/disconnection flag, no capacitor branch current and
no independent meter value at Labor. Results:

* **No ~0.3 A state and no ~−56.6 W battery state matching an operator-described
  disconnect were found.** Minimum nonzero PCC phase currents are 6.77 A (L1),
  6.23 A (L2), 6.57 A (L3) in v0.6.5; 6.25/6.03/6.07 A in the phase 4.1
  backup; 6.76/6.21/6.52 A in live production; 6.67/6.23/6.51 A in preserved
  snapshots. Cycles with 0.05 < L1 current < 1.0 A: **0**.
* The only low-PCC-current cycles are **115 cycles** on 2026-12-16:
  14:44:26.762–14:46:22.251 (110 cycles, PCC currents 0.0/0.0/0.0 A, state
  codes 3/4, battery mean −165.9 W, inverter +85.4 W, system load 85.4 W) and
  14:47:13.389–14:47:18.043 (5 cycles, state 4/transition, battery 0 W,
  inverter 0–10 W, PCC total −84 W transient, system load 72 W).
* Battery power is stored as a 10 W LSB signed word; exact 47.6/−56.6 W cannot
  be a decoded stored plane value (would quantize to 50/−60 W, or be a mean over
  time). No stored transition shows the described ~104.2 W step between those
  levels.
* Earlier operator description (~−100 W discharge → ~+70 W charge, ~170 W
  improvement) is likewise absent, as recorded in the Dec 17
  [AC retrofit/Labor transition](ac-retrofit-external-generation-and-labor-transition.md)
  document. The operator figures therefore likely come from an external/
  historical observation not retained in these databases or from eras before the
  retained evidence (pre-2026-12-11); they are preserved as operator context,
  not as acquired measurement.

### 5.2 Closest recorded transitions and their dynamics

| Event / window (UTC) | What changed | Timing / latency | Phase redistribution | Assessment vs operator transition |
|---|---|---|---|---|
| **EPS/off-grid + fault event** Dec 16 14:44:26.762–14:46:16.251 (104 cycles; state code 3 on 65 cycles where read, state absent on 39; 109.5 s; fault state 4/transition to 14:46:22) | PCC currents L1 6.95→6.25→0 in ~1 s; battery power +20→−10→−160→−190 W within 2 s; inverter AC 0→+90 W; system load 0→90 W; state 3 (previously interpreted off-grid/EPS); at end state 4 and battery voltage collapses 222→79.7→16.3 V | One-cycle response (~1 s cadence); no sub-second resolution | During state 3: inverter currents 7.03/6.79/6.82 A, inverter active P L1/L2/L3 = 19.4/29.2/29.6 W (total 88.3 W = system load 88.3 W); PCC currents 0; raw AC voltage words anomalous (median decoded 2.1/2.6/3.3 V, frequency 0.0 Hz, two samples up to 234 V) while current words are ~7 A; DC bus 691.9 V (2 samples) | Grid-disconnected event, not capacitor disconnect; shows ~6.8–7 A current shifting from PCC measurement to inverter measurement and only zero-current low-PCC interval in history |
| **Grid recovery / AC charge ramp** Dec 16 14:47:13–14:49:02 | State 4 returns 14:47:13 (SOC briefly 0), PCC currents 0 until 14:47:21 then 7.23 A; state 1 at 14:48:27, state 2 at 14:48:31; battery −10 W at 14:48:29 → +60 W at 14:48:31 → +190 W max at 14:48:43–44 → +50 W at 14:48:53; inverter 0→−160 W; PCC raw +70→−140 W import | State2 acquisition 14:48:31; peak charge ~14 s after state2; PCC current returns 8 s after state4; settles ~22 s | Battery voltage rises 404→416.8 V during ramp; power phases not separately meaningful in old source beyond total references | Demonstrates AC-side charging with negative inverter and negative raw PCC; at peak battery +190 W vs inverter −160 W and PCC import 140 W, leaving ~30–50 W unmatched; not the described 104 W capacitor step |
| **Periodic load episodes** Dec 16 ~15:13–15:20, 17:21–17:31, 18:25–18:34, 19:29–19:38 (61 sustained segments ≥10 cycles with system load ≥20 W; total 2,488 cycles) | System load steps ~44 W on/off; battery moves +38.3 W baseline → −9.0 W during steps; inverter −10.9 → +43.2 W; PCC ~0 unchanged | Step visible within one cycle (~1 s); periodic loading returns to baseline within one cycle after load ends | Inverter L2 +50.8 W, L1 −8.6 W, L3 +3.2 W; PCC currents L2 drops ~0.45 A while L1/L3 change ≤0.05 A; PCC phase P ~0 | Ordinary Self-use load response / phase mapping; charging decreases rather than increases; no negative LOAD |
| **PCC-current level shift across data gap** Dec 13 08:27:30–09:42:53 vs 13:14:35–14:00 | Mean PCC currents 7.89/8.01/8.16 A → 6.93/6.70/6.79 A (drop ~1 A, 12–16 %); battery means differ by regime (19.7 vs 12.1 W), voltage nearly unchanged (~229.5/230.5/231.0 V); PCC active remains ~0 | Change lies entirely in 3.53 h unobserved gap (09:43–13:14); exact instant/responsiveness unknown | Phase pattern changes from L2≈L3>L1 to L1>L3>L2; cause unknown | Not a capacitor disconnect (both sides ~7–8 A); no retained firmware/configuration change in aux snapshots around gap (firmware V112351, masks, BMS version unchanged; only capacity counter 89→88 and energy counters changed). Could reflect a physical/configuration/measurement-source change during the gap, but unproven |

### 5.3 Plausible measurement/firmware/auxiliary explanations

No single explanation is assumed or proven:

1. **PCC source/ownership under `0x1060=0` (Labor) vs `1` (ARI).** Labor's
   stored PCC currents are large (~6.8–8.2 A) while inverter currents are
   ~0.6–0.7 A on-grid and near-zero active P is reported; during the EPS state
   the ~7 A current appears on inverter current registers while PCC is zero.
   This is consistent with a large reactive/capacitive current associated with
   the delta capacitor network at the AC port, but the CT boundary, internal
   fallback source and firmware behavior of mode 0 are undocumented/unverified.
2. **CT/phase-angle/scaling error.** A ~1° phase error at ~6.8 kvar-scale
   capacitive current is ~100 W (prior ARI/Emonio analysis); a phase-angle or
   scaling error could hide 25–45 W of real active exchange while still
   reporting near-zero P. No Labor independent meter exists to test this.
3. **Battery low-current offset / quantization and internal derivation.**
   Battery charging is only ~0.07–0.13 A (7–13 LSB at 0.01 A); power is derived
   from V×I at 10 W LSB. A small current zero-offset or scaling bias could
   create a persistent ~30–45 W apparent charge, with counters integrating the
   same source. The BMS pack/stack scaling is unresolved and cannot refute or
   confirm this; BMS SOC differs by +3…+12 points.
4. **Inverter auxiliary/standby consumption and measurement boundaries.** In the
   EPS event battery discharge 173.8 W vs AC output/load 88.3 W leaves 85.5 W
   unaccounted (plausible inverter auxiliary/standby/conversion loss). On-grid
   the sign of the residual is opposite (reported battery charging exceeds AC
   input), so a single constant standby loss does not close the balance; the
   residual varies by state (+5.6…+44 W in near-zero windows, −85 W in EPS), so
   multiple boundary/measurement effects likely combine.
5. **LOAD/EPS boundary/scale.** `0x0504` is steady positive ~190–200 W in
   Dec 18–19 while `0x04AF` system load is ~0–2 W and lifetime load-energy
   counters averaged ~17–21 W in earlier periods. Using `0x0504` as house load
   would create a ~200 W false imbalance; it is kept separate and does not
   explain charging.
6. **No external PV/generation evidence.** External generation `0x04AE` is 0 in
   every retained cycle; PV1/PV2 currents are 0 and powers 0; PV voltages are
   present but no current/power. AC retrofit requires additional meter(s) and
   returns 0; no such meter evidence exists.

---

## 6. Phase 5 — Conclusions, ARI reproduction conditions and decisive missing measurement

### 6.1 Classification of findings

| Layer | Finding |
|---|---|
| **Measured/decoded** | 103,108 canonical cycles; PV1=PV2=0 W in all cycles; 47 near-zero-PCC windows totaling 25.93 h (max 73.5 min, mean 33.1 min, 87.8 % qualifying duty); inverter battery voltage ~406 V, current ~0.06–0.13 A, reported power ~18–50 W charging; inverter AC ~−2.7 to −16.7 W; PCC raw total ~0 W (window means roughly −0.6…+0.4 W); PCC currents ~6.8–8.2 A; system load 0–2 W; LOAD/EPS positive ~190–200 W where acquired; reactive Q/S/phase PF raw zero and mask-unsupported; BMS raw words as above; EPS/fault and recovery events; Dec 13 current level shift across gap |
| **Calculated** | V×I and P relation (P derived from V×I within ~1 LSB); integrated energy windows (+896 Wh P / +970 Wh V×I; PCC −1.8 Wh; inverter −270 Wh); DC/AC residual +24–27 W average and 30–45 W in strong windows; AC residual −11.8 W; phase redistribution during load steps; counter comparisons; window duty/coverage; quantization/gap/sequential-read uncertainty |
| **Inferred (conditional)** | Battery positive = charge, inverter positive = AC output, PCC raw negative = import (qualitatively observed, absolute PCC sign unvalidated); `0x1060=0` / CT boundary / capacitor-current ownership as plausible source of hidden PCC active power; battery current offset or same-sensor derivation as plausible phantom-charge cause; inverter auxiliary/standby loss partly explaining EPS residual; BMS word0/word4 scale hypotheses; Dec 13 current shift cause unknown |
| **Unavailable / unresolved** | Capacitor connection state and branch currents; independent Labor Emonio/CHINT or calibrated AC meter; calibrated independent DC battery current/shunt; validated BMS/PCU current scaling/scope; PCU-specific telemetry; true PCC reactive power/apparent power/phase angle; operator-described ~0.3 A/−56.6 W transition; exact firmware-specific `0x1060=0` fallback behavior; true net grid import |

### 6.2 Direct answers

1. **Sustained physical charging independently corroborated?** No—at the level
   of stored data, sustained reported battery charging is clear, internally
   consistent, sign-validated and counter-corroborated, but all evidence
   originates from inverter battery registers/derived counters (P is derived
   from V×I). No independent calibrated DC or AC meter and no validated BMS/PCU
   current measurement confirm physical energy into the battery.
2. **Source of charging energy?** Not established. Reportedly measured AC input
   is short by ~30–45 W in strong windows (~24–27 W average across all 47
   windows); PV is reported 0 W; grid import is reported ~0 W; no negative LOAD
   or external generation exists. If battery charging is physical, an unmeasured
   or under-reported energy path (most plausibly around the PCC/CT/capacitor
   boundary or inverter auxiliary path) is required; otherwise a battery
   current/power offset or scaling artifact must be excluded.
3. **Net grid import established?** No. Stored PCC active exchange is ~0 within
   10 W LSB and unvalidated offset; independent net import cannot be confirmed
   or excluded. The `~25–45 W` charging residual is the scale of import that
   would be needed if charging is physical and no other source exists, but this
   is an inference, not a measurement.
4. **Negative LOAD correlate with charging?** No. No negative LOAD sample exists;
   LOAD/EPS is positive throughout, and system-load steps reduce charging and
   increase inverter output (mainly L2) at unchanged near-zero PCC.
5. **Decisive missing measurement?** A synchronized, independent, calibrated
   3-phase AC power/current/voltage meter at the PCC/CHINT boundary **and** an
   independent DC battery current/voltage (shunt or calibrated clamp) with
   validated BMS current scaling, during a sustained zero-PV charging window,
   with UTC timestamps and raw register preservation. Optional capacitor branch
   current/state observation would discriminate the capacitor-current/CT
   hypothesis; changing capacitor state is not authorized and not required for
   the first measurement.

### 6.3 ARI operating conditions to reproduce or test

Observed Labor regime and known ARI differences (from retained configuration
and prior reviews; no new reads/writes were performed here):

| Condition | Labor observed | ARI observed/relevant difference | Implication |
|---|---|---|---|
| Firmware / protocol | V112351 / 01.08 | V120005 / 01.36 | Unmatched firmware axis; feature/UI differences proven, register behavior effect unproven |
| Safety profile / country | `0x2005=608`, country `0x2004=0x0D00` | `0x2005=1008`, same country | Different safety package/grid-support profile axis |
| PCC sample source `0x1060` / CT ratio `0x1062` | `[0]` unpopulated response word on `V112351` / `[40]` | `[1]` electricity meter / `[40]` | Correction: Labor raw zero does not establish meter disabled/unselected; Labor PCC source/fallback consequence unresolved |
| EPS `0x1029` | `[1]` enabled no cold start | Stored `[0]` stale (2026-12-14); LCD 2026-12-19 shows Enable; no fresh read | Unresolved stale snapshot; do not treat as current mismatch; no write |
| Unbalanced Support `0x1038` | `[1]` | `[1]` (write rejected earlier with exception 0x04) | Stored same; effective grid-tied behavior unproven |
| Mode / state | `0x1110=0` Self-use; operating state 2 grid-connected | Same mode 0 Self-use; state 2 | Matched mode; Labor autonomous |
| BMS | BMS firmware raw 10012; configured 14/14 A; dynamic 13.33/13.33 A | 10033; configured 35/35 A; dynamic 2.66/13.33 A; alarm bit 28 | Different BMS/firmware/limits; decoded capacity/temp not comparable |
| PV / external generation | PV1=PV2=0 W always; `0x04AE=0` | PV1 ~170–220 W in retained daylight data; PV2 0 W | ARI has DC PV input; zero-PV Labor condition not naturally matched |
| Battery / SOC / temp | ~406 V, +30–50 W charging, inverter SOC 82–88 %, 22–23 °C | 100 W charging at P4/P5 with PV1 ~183–186 W, SOC 59 %, ~7 °C; zero-PV Passive ~320 W charge with ~377 W normalized PCC import | ARI near-zero-PCC charging observed only with PV support; zero-PV charging imported ~377 W |
| PCC / AC currents | PCC ~6.8–8.2 A, inverter ~0.6–0.7 A on-grid; ~7 A inverter in EPS; 228/230/230 V 50 Hz | PCC currents ~7.5–7.9 A with Q~−6.2 kvar at Emonio overlap; phase currents differ | Large capacitive/reactive current present both sites; boundary/CT differs |
| LOAD/system load | LOAD/EPS positive ~190–200 W; `0x04AF` 0–2 W during charging | ARI `0x0504` ~160–180 W constant, `0x04AF` ~78 W; correlate differently | Keep 0x0504 and 0x04AF separate; neither is proven whole-house load |
| Delta capacitors | Connected (operator); never touched | Connected; never touched | Capacitor current likely part of ~6.8–8 A current, exact topology unverified |

**Smallest meaningful next acquisition (read-only, no Labor/capacitor/settings
change):** use the existing isolated receive-only capture procedure from
[pcc-sample-mode-chint-synchronized-comparison-plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
to record native CHINT/AC-side values synchronized with the existing
read-only inverter export during an already-occurring sustained Labor charging
interval, plus a temporary independent DC clamp/shunt on the battery string and
a 3-phase clamp/logger at the PCC. Log UTC offsets, raw words and missingness;
do not transmit on the meter bus, do not change `0x1060`/EPS/firmware/settings,
and do not disconnect capacitors. If the operator later authorizes a controlled
capacitor comparison, record capacitor state/current and repeat synchronized
AC/DC logging before drawing causal conclusions. At ARI, matched comparison
requires separate authorization and accounting for PV DC input; current data do
not justify any write or configuration change.

### 6.4 Follow-up quantitative analyses (2026-12-19)

The advanced EMS/phase-regulation investigation adds three read-only analyses
over the same canonical Labor history and does not change the conclusions
above; see
[advanced-ems-phase-regulation-investigation](advanced-ems-phase-regulation-investigation.md).

* **Battery-current offset using actual voltages:** across the 47 windows
  (25.9295 h; 10,528.7 V·h), explaining the 625.95 Wh P residual or 700.06 Wh
  V×I residual by constant current offset alone requires 0.0595 A / 0.0665 A;
  explaining all reported charging requires 0.0851 A / 0.0922 A (per-window
  residual-offset median 0.0388 A, range 0.0139–0.1084 A). This is ~6–12
  current LSB; no battery DC accuracy specification exists, so a phantom-charge
  hypothesis is plausible but unproven.
* **Chronological reconstruction:** 33 activity blocks cover 34.78 h; daily net
  P is positive (+105.9/+146.5/+62.0/+192.4/+203.1/+205.2 Wh) while ~158.4 h
  between blocks is uncovered and inverter SOC drifts from ~88–89 % to 81–83 %
  across days. Lifetime counters (+3.0 kWh charge, +0.8 kWh discharge over
  113.7 h), identical grid purchase/feed-in counter ticks and contradictory
  BMS/Ah fields cannot independently validate physical charging.
* **Natural ~44 W load steps:** 93 selected episodes (49 ≥60 s; 239 raw
  candidates) reduce battery charging while increasing inverter L2/AC output
  with PCC near zero. In 16 clean long episodes system load moved
  1.0→43.3→1.5 W, battery +21.0→−10.4→+42.6 W and inverter
  −10.0→+42.5→−12.3 W; reported LOAD/EPS L2 rose while L1/L3 stayed nearly
  constant. Still no negative LOAD anywhere.

## 7. References and private evidence artifacts

Repository references:

* [ac-retrofit-external-generation-and-labor-transition](ac-retrofit-external-generation-and-labor-transition.md)
* [unbalanced-support-rejection-power-control-and-signed-load-analysis](unbalanced-support-rejection-power-control-and-signed-load-analysis.md)
* [pcc-sample-mode-chint-synchronized-comparison-plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
* [ari-labor-firmware-semantics-independent-review](ari-labor-firmware-semantics-independent-review.md)
* [ari-labor-regulation-comparison](ari-labor-regulation-comparison.md)
* [load-acquisition-and-unbalanced-support-commissioning](load-acquisition-and-unbalanced-support-commissioning.md)
* [energy-counter-semantics](../energy-counter-semantics.md)
* Register definitions: `registers/sofar_hyd_g3.toml` (`0x0485`, `0x0488`,
  `0x0493/0x049E/0x04A9`, `0x04AF`, `0x0604–0x0608`),
  `registers/sofar_hyd_g3_v06.toml` (`0x0504/0x050C/0x0514/0x051C`),
  `registers/sofar_g3_aux_122_candidate6.toml` (energy-statistics counters).

Private ignored analysis artifacts (not part of Git; sanitized summary in this
document): unified extraction (`labor_cycles.jsonl.gz`, `labor_aux.jsonl.gz`,
`ems_labor_frames.jsonl.gz`, `canonical_cycles.pkl.gz`), analysis scripts
(`extract_unified.py`, `build_canonical.py`, `inventory_unified.py`,
`analyze_regimes.py`, `analyze_battery_counters.py`, `analyze_ac_balance.py`,
`analyze_transitions.py`), and structured outputs (`regimes.json`,
`regimes_threshold10.csv`, `intervals_detailed.json`, `battery_counters.json`,
`ac_balance.json`, `transitions.json`). No raw capture, serial, credential or
private network detail is reproduced here.

## 8. 2026-12-21 30-minute RS485 production observation (read-only addendum)

Scope: one continuous 30-minute observation of Labor using the already-running
production worker over the commissioned authenticated RS485 gateway/tunnel. The
observation read only existing production data; no competing acquisition
process was started, no register write or command was issued, and no
configuration, firmware, inverter parameter, capacitor, service restart or
production database modification was made. Raw rows were exported read-only
before retention expiry to a private ignored artifact directory
(`.private-evidence/labor-30min-20261221T115830Z-20261221T122830Z/`):
1,791 cycles, 16,017 raw blocks, 96,612 raw measurement rows, 218 auxiliary
snapshots and 342 auxiliary blocks/values, with per-file SHA-256 manifest and
`analysis-summary.json` / `supplementary-analysis.json`. The exported files
contain original raw words, timestamps, decoder/catalogue provenance and missing
outcomes; no serials, credentials or network details are included here.

Observation window: **2026-12-21 11:58:30–12:28:30 UTC**. All 1,791 cycles
completed successfully; 7 overruns; no communication failures; cadence median
1.000 s, p95 1.0003 s, max 2.0002 s, no gap > 6 s. Inverter/PCC/battery/LOAD
blocks were 1,791/1,791 successful; state was acquired in 1,451 cycles and
`0x06CC` DC bus in 238 cycles (adaptive/deferred acquisition; see limitations).

### 8.1 Sustained zero-PV battery charging

* PV1 and PV2 power were **0 W in all 1,791 cycles** (PV currents 0.00 A;
  PV1/PV2 voltages ~41.3 V / ~100.0 V).
* **1,110/1,791 cycles (62.0 %)** had positive battery charging power at zero PV;
  there were 116 charging runs, longest 80 cycles / **81.3 s**.
* During charging cycles: battery power **mean 33.3 W** (median 30 W, range
  10–210 W), current mean 0.089 A (range 0.02–0.53 A), voltage mean 406.5 V
  (396.9–418.7 V), SOC constant 79 %, SOH 100 %, temperature mostly 23 °C
  (one 26 °C cycle), AC frequency 50.00 Hz median (49.96–50.03 Hz).
* The window contained a natural **early higher-load regime** (11:58:30–12:07:07,
  515 cycles): battery power mean **−20.4 W** (range −260…+130 W), inverter AC
  mean +36.8 W, system load `0x04AF` mean 37.6 W, LOAD/EPS total mean 251.5 W.
* After the load transition at 12:07:07–12:07:16, the steady baseline regime
  (12:07:16–12:28:30, 1,267 cycles) had battery power mean **+28.6 W**,
  current mean **+0.077 A**, voltage mean 406.2 V, system load mean 0.18 W and
  LOAD/EPS total mean 196.4 W. This is the longest naturally sustained
  zero-PV charging segment in the observation (~21.2 min).

### 8.2 Integrated energy and independent-balance requirement

Trapezoidal integration used each measurement's actual response timestamp and
the 15 s maximum-gap rule; no gaps exceeded 6 s, so 6 s and 15 s results are
identical.

| Signal | Whole 30 min (Wh) | Whole mean (W) | Steady 12:07:16–12:28:30 (Wh) | Late mean (W) |
|---|---:|---:|---:|---:|
| Battery power `0x0606` (net) | **+7.173** | +14.35 | **+10.114** | +28.60 |
| Battery V×I derived | **+8.107** | +16.21 | **+11.112** | +31.42 |
| Battery positive-only P | **+10.329** | +20.66 | — | — |
| PCC active total `0x0488` raw | **−0.072** | −0.14 | **−0.146** | −0.41 |
| Inverter AC total `0x0485` | **+1.163** | +2.33 | **−4.135** | −11.71 |
| LOAD/EPS `0x0504` total | **+106.019** | +212.04 | **+69.482** | +196.43 |
| System load `0x04AF` reported | **+5.454** | +10.91 | **+0.064** | +0.18 |

The whole-window inverter net is positive because of the early load-supply
regime; during the steady zero-PV charging baseline inverter AC is negative
(~−11.7 W mean) and battery charging is positive (~+28.6 W mean), reproducing
the historical residual. Steady-baseline `E_battery + E_inverter` is
**+5.98 Wh** (+16.9 W average) using P (+6.98 Wh using V×I), while reported PCC
raw energy is −0.146 Wh. Strikingly, the early loaded/discharging regime
(`E_battery` −2.94 Wh + `E_inverter` +5.26 Wh = **+2.32 Wh over 515.2 s**) has
an average residual of **+16.2 W**, statistically comparable to the
steady-charging **+16.9 W**; the whole-window average is **+16.7 W**
(+8.34 Wh / 1,798.6 s). Thus an approximately **16.5 W residual persists
across both charging and discharging/load regimes** with opposite signs of
battery and inverter power, consistent with a persistent measurement/boundary
offset or unmeasured path rather than a charging-only artifact; it is not
proof of a specific source. The AC-bus residual
`−E_PCC + E_inverter − E_system_load` is −4.05 Wh (~−11.5 W average), larger
than one 10 W sample LSB; LOAD/EPS remains a separate internal boundary and is
**not** substituted for grid exchange. These numbers do **not** establish the
charging-energy source or net grid import. The independent energy-balance
requirement remains mandatory: a calibrated independent 3-phase AC/PCC meter
(native CHINT or equivalent) and independent DC battery current/voltage
measurement synchronized to a sustained zero-PV charging window are still
required.

### 8.3 Cumulative charging-energy counters vs integrated battery power

The only production counter observations around the window were
`battery_charge_total_lifetime` raw `[0, 13337]` = **1333.7 kWh** at
11:37:21, 11:47:17 and 11:53:31 UTC (and discharge lifetime 362.2 kWh at
11:37:22/11:47:18/11:53:32), all unchanged. Integrated battery net power over
11:37:21→11:47:17 was +4.05 Wh (589 cycles, 99.9 % coverage) and over
11:47:17→11:53:31 was +1.26 Wh (193 s covered, three long gaps, maximum 62.6 s),
against a **0.0 kWh counter delta**.

The lifetime counter quantum is **0.1 kWh = 100 Wh**, far above the 30-minute
net battery energy (~7–10 Wh). No counter snapshot occurred inside the 30-minute
window (metadata interval 3,600 s; the `energy_statistics` diagnostic plan did
not run), and daily counters (`0x0694`/`0x0698`) were not part of the production
diagnostics observed. Counter agreement therefore remains **order/direction
corroboration only**, not validation of short-window energy; observing a
0.1 kWh lifetime increment at ~14–30 W would require a multi-hour window (and
daily 0.01 kWh counters would still need explicit acquisition). No counter
mismatch is claimed from this observation.

### 8.4 Inverter battery current vs BMS raw current

47 successful `bms_realtime` (`0x900E/8`) snapshots were captured in the window
(median spacing 15.5 s; one scheduler gap of 673.8 s from 12:11:50 to 12:23:03).
Raw word 2 (signed) ranged **−240…+70 raw** (15 negative, 17 zero, 15 positive;
mean −16.6 raw; median 0). Under the catalogue ×0.1 A candidate that is
−24.0…+7.0 A (mean −1.66 A), while the nearest same-time inverter
`battery1_current` samples ranged **−0.21…+0.11 A** (mean +0.01 A, median
+0.02 A; pairing offset median ~0.46 s). Pearson correlation of raw BMS word 2
with inverter current was **0.56**, but the candidate scale/sign disagrees in
magnitude and sign during charging; BMS voltage was ~51.9–52.1 V vs inverter
battery ~396–419 V, BMS SOC 86 % vs inverter 79 %, SOH 100 %, protections
`[0,0]`, alarms `[0,0]`.

This confirms the previous firmware-investigation caveat: BMS real-time current
scale/sign/scope is unresolved and cannot corroborate the ~0.08 A inverter
charging current. BMS raw words are preserved separately; they are not merged
with inverter telemetry and no zero is treated as a calibrated zero.

### 8.5 Per-phase active/reactive distribution and DC-bus imbalance

| Quantity (W unless noted) | Whole window mean | Early loaded mean | Steady baseline mean |
|---|---:|---:|---:|
| Inverter AC total | +2.35 | +36.80 | −11.71 |
| Inverter L1 / L2 / L3 | −10.78 / +9.55 / +5.22 | −14.31 / +45.34 / +6.58 | −9.40 / −4.93 / +4.59 |
| PCC active total | −0.15 | +0.14 | −0.41 |
| PCC L1 / L2 / L3 | −0.23 / −0.02 / +0.11 | −1.30 / +0.54 / +0.89 | +0.14 / −0.26 / −0.28 |
| LOAD/EPS total | 212.24 | 251.52 | 196.43 |
| LOAD/EPS L1 / L2 / L3 | 59.65 / 86.44 / 66.16 | 59.79 / 127.11 / 64.72 | 59.59 / 70.02 / 66.80 |

PCC phase currents were ~6.8 / 6.5 / 6.7 A mean; inverter currents ~0.65 /
0.63 / 0.65 A; PCC active power remained near zero within 10 W quantization
despite large phase currents. All inverter and PCC reactive-power registers
returned **raw zero and are mask-declared unsupported**; they are not evidence
of zero reactive power or unity PF. Reported total PF was constant −0.999.
Phase changes during load transitions concentrated on **L2** (LOAD/EPS L2 and
inverter L2), while L1/L3 were comparatively stable; no per-phase Q/S/PF angle
is measured.

DC bus: live `0x06CC` was acquired in 238 cycles (mean **682.06 V**, range
676.6–687.3 V; early 680.3 V, baseline 683.1 V). The 30-minute production
window did **not** reach the reviewed `internal_a`/`internal_b` diagnostic
plans, so split-bus imbalance was not continuously sampled. The fresh
pre-window Phase 0 single-owner snapshot at 11:51:22 UTC recorded positive bus
342.8 V and negative bus 342.6 V (**+0.2 V half-bus difference**, sum 685.4 V,
matching nearby live 684–687 V), LLC 0.0 V, buck-boost 0.0 A, leakage 1 mA,
bus-balance 0.0 A, DC currents −15/−21/−20 mA and DC voltages 83/104/128 mV
(all `documented_unverified`). This is provisional context, not a 30-minute
imbalance time series.

### 8.6 Naturally occurring load transitions

* **Early sustained load regime** 11:58:30–12:07:07: LOAD/EPS total ~250 W
  (L2 ~127 W), system load `0x04AF` mean 37.6 W with 24 runs ≥20 W lasting
  ≥5 cycles (up to ~44 s and brief peaks up to 180 W); battery was often
  discharging (mean −20.4 W), inverter supplied +36.8 W (L2 +45.3 W), PCC
  remained near zero. Extreme one-cycle transients included battery −260 W /
  PCC +160 W at 12:00:11 and system load 180 W / inverter 190 W / PCC −150 W
  at 12:03:16–17.
* **Sustained load drop at 12:07:07–12:07:08**: LOAD/EPS total fell 240–250 →
  200→190 W; LOAD L2 120→70 W; system load 60→0 W within one cycle. Battery
  charging then established over the next ~10–12 s (0→10→80→120 W at
  12:07:16–19), inverter shifted +10→−40→−100 W, and PCC showed a brief
  −90 W transient at 12:07:18–19 before settling near zero.
* **Steady baseline** 12:07:16–12:28:30: LOAD/EPS 190–200 W (mostly 190/200
  quantization), system load ~0, battery +28.6 W mean, inverter −11.7 W mean,
  PCC ~−0.4 W. Smaller natural quantization/intermittent steps continued
  (104 LOAD/EPS total changes ≥10 W; one 190→210 W two-cycle step at 12:12:52),
  with no sustained return to the early load level.

### 8.7 Resolution, timestamp alignment and sampling limitations

* **Resolution:** power values 10 W LSB (battery/PCC/inverter/LOAD); battery
  current 0.01 A; voltage/DC bus 0.1 V; SOC 1 % (constant 79 % throughout);
  temperature 1 °C (mostly 23 °C); frequency 0.01 Hz. A single sample cannot
  resolve sub-LSB physical changes; means and integrated energies remain
  quantization-limited.
* **Cadence/timing:** 1 s nominal serialized cycle; median 1.000 s, p95
  1.0003 s, max 2.0002 s; all 1,791 cycles successful; 7 overruns. Block
  median latencies: AC 174 ms (p95 185 ms, max 1,103 ms), battery/PV/LOAD
  ~63–64 ms, state 46 ms, DC bus 60 ms. Within-cycle timestamp offsets relative
  to battery: PCC/inverter/LOAD/system-load median 0.127 s (p95 0.143 s, max
  0.351 s), state median 0.385 s (p95 0.481 s), DC bus median 0.447 s; values
  are sequential same-cycle observations, not simultaneous samples.
* **Diagnostics availability:** in-window snapshots were mainly fault status
  (51), BMS (47), battery limits (57), energy-storage mode (38), remote on/off
  (11) and passive configuration (3). The reviewed `internal`, `energy`,
  `system`, `passive_scheduling`, `bms_version`, `battery_configured_limits`
  and `pcc_source` plans did not complete in this production window (scheduler
  ordering/deferral behavior); BMS snapshots had a 673.8 s gap. Counter
  snapshots are 3,600 s cadence. These are sampling/coverage limitations, not
  device communication failures.
* **Raw evidence preservation:** exported rows retain original timestamps, raw
  words, block outcomes, decoder/catalogue identity and missingness; the
  production database was opened read-only/query-only. The 24 h retention
  policy was not changed.

### 8.8 Conclusions and recommended next steps

1. **Observed:** sustained zero-PV battery charging is clearly present in the
   steady baseline (~21 min, ~+28.6 W mean) with reported PCC active power near
   zero and LOAD/EPS ~190–200 W; early naturally occurring load caused battery
   discharge/inverter supply; a sustained load drop at 12:07 preceded charging.
2. **Not established:** charging-energy source and true net grid import remain
   unresolved. Independent calibrated AC/PCC and DC battery measurements remain
   required; do not use software/register synchronization as independent proof.
3. **BMS current remains unusable for corroboration** at current
   scale/scope/sign confidence; obtain manufacturer/PCU pinout/scale
   confirmation and independent DC clamp/shunt before interpreting BMS current.
4. **Counter comparison is resolution-limited:** 0.1 kWh lifetime counter
   cannot validate 30-minute ~7–10 Wh energy; plan a multi-hour observation and
   explicit read-only acquisition of daily/lifetime energy snapshots, preserving
   the independent-balance requirement.
5. **Continuous diagnostic coverage needs operational review:** in this window
   the production scheduler did not execute several reviewed plans (notably
   `internal`/split DC-bus, `energy`, `system`, `pcc_source`), and BMS snapshot
   coverage had an 11-minute gap. Review diagnostic plan fairness/cadence under
   a separate authorized change before relying on continuous control-readiness
   freshness; no configuration or source change was made here.
6. **Preserve measurement boundaries at that investigation:** keep Labor
   autonomous Self-use at that time (the 2026-12-21 equal-access correction now
   permits independent operator control configuration under existing full
   protections), keep
   the 0x1060 correction intact (unpopulated response on V112351 is not
   evidence of a disabled meter), keep capacitors/settings/firmware unchanged,
   and obtain independent PCC/CHINT and DC measurements during a matched
   naturally occurring zero-PV charging window.

## 9. 2026-12-21 Passive-mode experiment, evidence preservation and ARI comparison

### 9.1 Preservation bundle (private, outside Git)

Preserved before retention expiry in
`.private-evidence/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/`
(owner-only, SHA-256 manifest and per-file `SHA256SUMS`):

| Artifact | Rows / size | Contents |
|---|---:|---|
| `control-audit-snapshot.sqlite` + JSONL exports | 3 sessions, 15 physical commands, 52 control-audit events, 52 physical-audit events | Exact session/command rows, original/verified applied values, raw words/readbacks, blockers, timestamps and audit chains |
| `cycles.jsonl.gz` | 4,720 | Cycle identity, start/complete timestamps and communication outcomes for 20:10–20:46 UTC |
| `blocks.jsonl.gz` | 41,310 | Request/response raw block words, latency, outcome and decode provenance |
| `measurements.jsonl.gz` | 253,514 | Raw/decoded measurement rows with exact raw words and response timestamps |
| `auxiliary_snapshots/blocks/values` | 2,132 / 3,705 / 3,705 | Battery/BMS/config/diagnostic snapshots, raw words and decoded values |

Sessions preserved: Labor Passive `ac5fcfdc-ad78-4a74-b34c-5a522692c0c8`
(20:16:45–20:26:23 UTC), ARI Passive
`70aa7bcd-add4-4af8-989e-1bd5d4467cbf` (20:27:13–20:44:59 UTC), and the failed
Labor preflight incident `78ad54ca-9833-4e87-bb11-792147933f0a` (20:16:45
session start is the successful one; incident started 19:50:20 UTC). All
physical writes are in the control-audit snapshot; the preservation script
performed no device communication.

### 9.2 Verified Labor Passive response on 2026-12-21

Commands (all `write_acknowledged_readback_verified`, exact readback):

| UTC | Register | Original → applied | Raw words |
|---|---|---|---|
| 20:16:50.912 | `0x1110/1` | mode 0 → 3 | `[3]` |
| 20:17:27.702 | `0x1187/6` | 0/0/0 → Gdes 0, Blo 100, Bup 400 | `[0,0,0,100,0,400]` |
| 20:17:57.132 | `0x1187/6` | 0/100/400 → 0/50/400 | `[0,0,0,50,0,400]` |
| 20:21:43.755 | `0x1187/6` | 0/50/400 → 0/60/400 | `[0,0,0,60,0,400]` |
| 20:22:49.491 | `0x1187/6` | 0/60/400 → 0/50/400 | `[0,0,0,50,0,400]` |
| 20:26:22.036 | `0x1187/6` | 0/50/400 → 0/0/0 | `[0,0,0,0,0,0]` |
| 20:26:23.379 | `0x1110/1` | restore mode 0 | `[0]` |

Stable-window statistics (raw persisted rows; active-power LSB 10 W; battery
power is the inverter-derived register, not an independent shunt):

| Stable window UTC | G/Blo/Bup | n / span | Battery W mean [min,max] | Batt V / A / SOC / °C | Inverter AC W | PCC raw W | LOAD/EPS W | System load W | PV W | DC bus V |
|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|
| 20:17:57–20:21:43 | 0/50/400 | 288 / ~225 s | +44.55 [40,100] | 405.26 / 0.12 / 79% / 23 | −35.62 | −10.14 | 199.79 | 0.00 | 0.00 | 688.47 (n=73) |
| 20:22:49–20:26:22 | 0/50/400 | 270 / ~213 s | +44.33 [40,60] | 405.30 / 0.12 / 79% / 23 | −34.59 | −12.04 | 196.89 | 0.00 | 0.00 | 687.48 (n=70) |

Phase means in the two windows were stable: inverter L1/L2/L3
−21.15/−15.45/+0.90 W and −20.30/−18.78/+1.93 W; PCC L1/L2/L3
−7.60/−2.50/−0.03 W and −5.26/−6.78/0.00 W; LOAD/EPS L1/L2/L3
60/70/~70 W and 60/70/~67 W; PCC currents ~6.8/6.8/6.8 A and inverter currents
~0.66/0.61/0.66 A. The 0/100/400 ramp reached battery 100 W during its short
20:17:27–20:17:57 interval; after restoration at 20:26:23 the subsequent
Self-use window included a natural load step (~20:34, LOAD/EPS L2 rising to
~490 W) that drove battery discharge, so it is not a controlled baseline.

Integrated energy over the two 0/50/400 windows (trapezoidal, rows with gaps
<15 s):

| Window | Battery Wh | Inverter AC Wh | PCC raw Wh | PV Wh |
|---|---:|---:|---:|---:|
| 20:17:57–20:21:43 | +2.794 | −2.242 | −0.640 | 0.00 |
| 20:22:49–20:26:22 | +2.593 | −2.022 | −0.704 | 0.00 |

The reported battery charging is therefore reproduced in Passive mode at
~+44–45 W with reported PV = 0 and raw PCC near the 10 W quantization floor.
The stored channels still do not close independently: the LOAD/EPS block is
~197–200 W while `active_power_load_system_reported` is 0 W, and no
independent calibrated AC or DC meter was recorded. `E_battery + E_inverter`
is only ~+0.55/+0.57 Wh in these windows (+~9 W average), which differs from
the historical Self-use residual (+24–27 W) because the inverter AC term was
much more negative here; neither arithmetic is an independent energy source or
proof of true grid exchange.

### 9.3 Comparison with preserved ARI experiments (explicit differences)

| Experiment | Control / mode | PV W | Load context | Battery W | PCC raw W | Inverter AC W | Batt V / SOC / °C | DC bus V |
|---|---|---:|---|---:|---:|---:|---|---:|
| Labor 2026-12-21 20:22–20:26 | Passive 0/50/400 | 0 | LOAD/EPS 197 W, system load 0 | +44.33 | −12.04 | −34.59 | 405.3 / 79 / 23 | 687.5 |
| ARI 2026-12-19 08:52 S1 | Passive 0/50/400 | 0 | LOAD/EPS 172 W, system load ~62 W (corrected; see §9.6) | +10.82 | −55.16 | +7.45 | 396.5 / 59 / 7 | 674.1 |
| ARI 2026-12-19 10:14 L12 | Passive 0/50/400 after trigger | 0 | LOAD/EPS 172 W, system load 71.9 W (corrected; see §9.6) | +50.00 | −106.81 | −34.90 | 398.5 / 58 / 7 | 677.7 |
| ARI 2026-12-19 10:12 L09 | Passive 0/320/400 (trigger state) | 0 | LOAD/EPS 177 W | +320.00 | −377.45 | −306.38 | 400.0 / 58 / 7 | 678.9 |
| ARI 2026-12-21 20:29–20:44 | Passive 0/120–170/400 | 190.8 | LOAD/EPS 168 W, system load 67 W | +120.08 | −4.29 | +63.07 | 403.3 / 71 / 9 | 677.7 |

Key conclusions:

1. The 2026-12-21 ARI Passive session is **not** a comparable operating
   point: PV1 averaged ~191 W, system load ~67 W, SOC 71%, temperature 9 °C and
   DC bus ~677.7 V vs Labor's PV 0 W, system load 0 W, SOC 79%, 23 °C and
   DC bus ~687.5 V. Its +120 W charging was largely PV-supported and must not
   be used to judge the zero-PV Labor behavior.
2. ARI has not produced one static response to `0/50/400`: two preserved
   zero-PV sessions gave +10.82 W and +50.00 W charging at the identical
   setpoint, with a state/order difference (the latter followed the
   `Blo=320` trigger command 180 at 10:12:39 UTC; pre-trigger Blo ≤136 W gave
   ~8–11 W battery despite the request). Labor instead tracked Blo=50/100
   directly in the new Passive session.
3. Reported grid behavior at the same zero-PV setpoint still differs: ARI L12
   reported normalized PCC import ~106.8 W (raw −106.8 W; battery 50 W,
   inverter −34.9 W), while Labor 2026-12-21 reported raw PCC −12.0 W mean
   (normalized +12 W by prior convention) with battery +44.3 W and inverter
   −34.6 W. These are reported-register comparisons, not independent meter
   energy balances; the raw PCC sign convention remains unvalidated and the
   LOAD/EPS/system-load boundary is inconsistent.
4. The observed Labor behavior is reproduced in both Self-use and Passive,
   with two different PV=0 charging levels (~40–50 W now at SOC 79%/23 °C vs
   historical ~30–50 W at SOC 82–88%/22–23 °C). The remaining decisive unknown
   is still the physical source and magnitude of charging energy; no setting
   write or firmware change is justified by this data alone.

See
[ARI/Labor internal power regulation, DC-bus and Passive-chain trace](ari-labor-internal-power-regulation-dc-bus.md#914-passive-mode-command-path-arm-interpretation-armds-frame-and-ds-battery-regulation-divergence-2026-12-21)
for the newly traced firmware difference that makes the DS battery-regulation
path the primary firmware focus.

**DS state-machine follow-up (2026-12-21).** The static handler/regulation
replay for the preserved 2026-12-19 command sequence and the full state map
are in
[§9.14.6–§9.14.12 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#9146-complete-ds-state-map-initialreset-values-and-cross-references).
Under constant synthetic inputs/flags each model converges to a
history-independent steady state and both variants track the same schedule
targets (Gdes/U/L), though V120/V112 internal states and factor outputs still
differ because their regulation equations differ. Therefore the preserved
ARI S1 vs L12 difference at the same `0/50/400` setpoint is not explained by
slow ramp/filter memory alone and requires a differing packet/flag/feedback
input or latched branch/physical condition. The independent AC/DC energy
boundary remains the decisive missing measurement; no device or production
change was made.

### 9.4 2026-12-21 DM/DS feedback and simulation addendum

The follow-up mailbox/CHINT/`3BD` trace is in
[§9.15 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#915-dm-mailbox-modes-chint-derived-pcc-feedback-3b726-and-3bd-channel-sums-2026-12-21).
Key points for interpreting the table above without overclaiming:

* Reported DS `p45A@34/36/38` (mode-2 `0x4D03`) are 10 W-quantised values
  derived from 500-sample averages of DM `p3B7@2A/2C/2E`, which mix
  CHINT DTSU666 phase-power readings with an internal clamped `pf@06/3`
  term. The DM firmware, not ARM, is the CHINT Modbus master. Thus the
  reported PCC/phase values are a mixed, averaged feedback channel, not an
  independent calibrated grid meter and not pure internal corrected power.
* V112 `3B7@26 = 3BD@16 − H` (×1.065 if negative, `F15A` clamp, post-code
  override, sentinel/scale propagation through `0x5303` to DM `p1C@26`);
  `3BD@16` is a positive-summed subset of hidden per-channel DS
  `0xEF46` values selected by state/substate. V120 lacks this residual path
  at `3B7@26` and emits packet word `0x14 = 0`.
* The extended offline simulation (`simulate_ds_passive.py --extended`)
  shows both variants clamp `0/Blo/400` to the same bounded final command
  under zero feedback, while hidden feedback/flag/state variations move
  output and V112 residual without any schedule change. The observed
  Labor ~+44–45 W at `Blo=50` is consistent with the model's lower-bound
  behavior, but the ARI +10.8 W at the identical schedule shows the
  schedule alone does not determine the result. The independent calibrated
  AC/DC boundary measurement remains the decisive next evidence.

### 9.5 2026-12-22 corrected V112 chain and A/B/C target replay

The periodic bias and corrected V112 CHINT mapping are resolved in
[§9.16 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#916-completion-addendum-arm-0x20-protocol-routes-corrected-v112-pcc-mapping-p1c26-low-power-branches-and-preserved-target-replay-2026-12-22).
The 2026-12-21 p45A V112 field-offset generalization in §9.4 above is
superseded: V112 uses `p3B7@1E/20/22` (from `p3B6@14/16/18` of
`p17@24/26/28`), while V120 uses `p3B7@2A/2C/2E`; both feed DS
`p45A@34/36/38` through mode-2 words `0x1D..0x1F`. DM `pf@06/0C` is the
clamped `0x1069` PCC power bias, not an internal sensor. The updated offline
script replays the preserved A/B/C reported targets (ARI S1 +10.82 W,
ARI L12 +50.00 W, Labor 20:22–20:26 +44.33 W) with synthetic feedback only;
it shows zero-feedback bounds alone do not separate A from B/C and records
the residual/p1C@26 sentinel and 10 W quantisation. These remain
reported-register comparisons; the independent calibrated AC/DC boundary
measurement is still required.


### 9.6 2026-12-22 active-power feedback, 94.77 W PCC reconstruction and DS timing addendum

The follow-up signal-flow, limit-law, 94.77 W PCC, timing and external-control
analysis is in
[§9.17 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#917-active-power-feedback-provenance-limit-law-comparison-9477-w-pcc-reconstruction-ds-timing-and-external-control-feasibility-2026-12-22).

Corrections and newly verified findings relevant to this document:

* **Reported system-load correction.** In the preserved ARI L12 window
  (2026-12-19 10:14:02–10:25:13 UTC, n=841 cycles), `0x04AF`
  `active_power_load_system_reported` is **71.879 W** mean (range 60–90 W),
  not 0–2 W; the 0–2 W figure belonged to Labor. ARI S1 over 08:52–09:00 is
  ~62.5 W. The table rows above are corrected accordingly.
* **94.83 W raw-window decomposition.** Recomputing the exact preserved
  windows gives ARI L12 `+50.024 W` battery / PCC raw `−106.861 W` /
  inverter `−34.958 W` / LOAD/EPS `171.795 W` / system load `71.879 W` /
  V×I `52.52 W` and Labor C `+44.333 W` / `−12.030 W` / `−34.576 W` /
  `196.889 W` / `0 W` / `48.68 W`; the rounded 94.77 W (`−106.81 − −12.04`)
  becomes **94.831 W**. Battery differs only 5.69 W, inverter AC total
  0.383 W and LOAD/EPS changes in the opposite direction (−25.1 W). ARI
  raw PCC obeys `pcc_raw ≈ inverter_raw - 0x04AF` within 10 W quantisation
  in 94.9 % of L12 cycles; Labor's unclamped `inverter_raw - pcc_raw =
  −22.55 W` is hidden by `0x04AF = 0` on every cycle. Thus the reported PCC
  gap is concentrated in the PCC/system-load reporting partition
  (CHINT+`p45A` and `0x04AF`), not in battery or inverter AC total.
  Phase-angle estimates from reported P/(V·I) differ by ~1° (~30 W/phase on
  1.6–1.8 kVA/phase reactive-like current); CHINT raw/ratio/wiring vs
  physical phase-angle/plant cause remains unresolved without synchronized
  independent metering.
* **Active-power feedback and timing.** Mode-0 DM→DS feedback fields
  (`3B7@00/02/06/08`) are 10 W-truncated copies of DM `p17` fields; V112
  hardcodes `0x0E`/`3B7@08=0` and differs in `p17` offsets/packet scale.
  `3B7/3BD/3C4` runtime state remains unobservable in Modbus telemetry. DS
  regulation is called from one free-running background loop per variant
  with no software delay; thresholds are pass counts (not seconds). Preserved
  command-to-reported-battery steps take ~2.8–4.9 s including ~0.77 s
  telemetry cadence and plant response.
* **Updated simulation.** Sibling bundle
  `.private-evidence/offline-simulation-20261222-active-power-feedback/`
  adds `--active-feedback` (DM `p17`→packet→DS `3B7` quantisation, hidden
  `3BD` channel-state effects and separation of CHINT/`p45A` reporting from
  regulation); the original preserved simulation bundle is unchanged.
