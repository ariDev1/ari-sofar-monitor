# PCC sample mode, native CHINT evidence and synchronized ARI/Labor measurement plan

Status: 2026-12-19, read-only investigation and measurement design. No Modbus
write, firmware update/downgrade, inverter or battery configuration change,
gateway permission change, service interruption/restart, capacitor change or
physical CHINT tap was performed. Labor remained autonomous and read-only at
that investigation increment (the 2026-12-21 equal-access correction now
provides independent operator control configuration without changing the
autonomous Self-use baseline or transmitting writes); the delta capacitors
remain connected at both sites. Private serials, network
addresses and raw captures are excluded from this document.

**Correction (2026-12-21):** prior firmware analysis established that `V112351`
leaves the `0x1060` response word unpopulated. Raw zero on Labor does **not**
establish that the PCC meter is disabled or unselected. Statements in this
document interpreting Labor `0x1060=[0]` as `0 not used` or a confirmed
configuration difference are superseded; the raw word remains evidence of an
unpopulated response only.

This document extends the [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md),
[independent firmware semantics review](ari-labor-firmware-semantics-independent-review.md)
and [CHINT physical integration procedure](../chint-physical-integration.md). It
keeps confirmed observations, manufacturer documentation, plausible hypotheses
and unresolved questions separate.

## 1. Executive assessment

### 1.1 Confirmed observations

* `0x1060` raw response differs: ARI `[1]` (electricity meter selected) and
  Labor `[0]`, read on 2026-12-12 and 2026-12-14. `V112351` leaves the Labor
  response word unpopulated; raw zero does **not** establish that the PCC meter
  is disabled or unselected. `0x1062` CT ratio is raw `[40]` on both. Both
  answer despite `config_battery_mask = 0x0000000407FFFFFF` declaring
  `0x1060` unsupported; the mask contradiction is preserved.
* ARI latest successful `0x1029` `EPS_Control` read is stale: raw `[0]` at
  2026-12-14 17:13:01.724 UTC. The 2026-12-19 ARI LCD shows
  `EPS Mode Control: Enable`; no later digital `0x1029` read exists. This is
  not a confirmed current configuration difference and is not a decoding error.
* Other confirmed differences remain: ARI `V120005`/protocol `01.36` versus
  Labor `V112351`/protocol `01.08`; safety profile raw `0x2005=[1008]` versus
  `[608]` while country raw `0x2004=[3328]` (`0x0D00`) is identical; BMS raw
  `0x900B=[10033]` versus `[10012]`; BMS alarm `[4096,0]` bit 28 only on ARI;
  configured battery current limits 35/35 A versus 14/14 A; dynamic pack limits
  2.66/13.33 A versus 13.33/13.33 A. Cross-version BMS capacity/temperature
  scaling remains unresolved and is not merged with inverter battery telemetry.
* On 2026-12-19 14:49–15:11 UTC ARI battery charging tracked Passive `Blo`
  bounds while decoded PCC active exchange stayed near zero (raw PCC total
  phase means between `-1.91` and `+3.18 W`) because PV1 supplied about
  `177–191 W`: for `Blo=100 W` phases P4/P5 battery mean was `100.27/100.00 W`
  with PCC raw total `-0.54/-1.91 W` and PV1 `183.08/186.22 W`. This is local
  observed behavior under active DC excitation, not proof of zero grid exchange
  beyond the 10 W power quantization and unvalidated residual offset.
* In the earlier same-day zero-PV Passive transition, battery charging rose to
  about `320 W` while normalized PCC import rose to about `377 W` (raw PCC
  `-377.45 W`), and at `Blo=50/400 W` battery `50 W` accompanied normalized PCC
  import about `107 W` (`-106.81 W`). With zero DC input, the charging state was
  accompanied by additional decoded grid import (normalized analysis transform;
  sign not independently validated).
* In the same 2026-12-19 window Labor had PV1/PV2 `0 W`, battery charging
  means `41.15–50.70 W`, PCC raw total means `-1.28` to `+0.66 W` and fixed
  positive LOAD/EPS totals `190–199 W`. It had no matched active-converter
  excitation, so its phase-compensation response cannot be compared with ARI.
  Its ~6.6–6.8 A PCC currents coexist with measured inverter currents of about
  0.64 A and near-zero PCC active P; the ownership/source of those PCC currents
  remains unresolved under `0x1060=0`.
* On both devices `pcc_reactive_power_total`, phase Q, reported S and phase PF
  returned raw `[0]` in every retained cycle and are mask-declared unsupported.
  They must not be read as measured zero reactive power or unity power factor.
  ARI reported total PF `0x04BD` is mostly `-1.000` but not consistently so;
  Labor is constant `-0.999/-1.000`; PF semantics remain unresolved.
* SOFAR's total PCC active power `0x0488` equals the arithmetic sum of the
  three phase active-power words `0x0493/049E/04A9` exactly in every retained
  cycle on both devices (`max |total - phase sum| = 0 W`). This is an arithmetic
  identity of the reported block, not independent validation of phase values.

### 1.2 Plausible but unproven

* `0x1060=1` on ARI selects meter mode. On Labor `V112351`, `0x1060` leaves
  the response word unpopulated; raw zero does not establish that the PCC
  acquisition source is disabled, unselected or different. The actual Labor
  PCC source/filtering/control-loop feedback remains unresolved; no document
  shows that raw zero disables any regulation loop or what fallback source
  feeds Labor's nonzero PCC currents/P.
* Firmware `V120005` versus `V112351` and safety profile `1008` versus `608`
  are independent background axes. V120005 contains `PCC Meter Control` and
  other feature strings absent from V112351, but no local firmware-specific
  register specification proves an altered `0x1060`/`0x1029` enum decoding or a
  specific phase-control algorithm change.
* Meter/CT scaling, measurement boundary and phase-angle differences plausibly
  contribute to the historical Emonio/SOFAR discrepancy: Emonio and SOFAR ARI
  differed by about 21 % in estimated phase-sum S, with non-uniform per-phase
  current ratios, and a 1 degree phase error at −6.2 kvar is about 109 W. The
  native CHINT meter could match Emonio, match SOFAR, or differ from both; no
  physical CHINT observation exists yet.

### 1.3 Unresolved questions

* What native CHINT registers does each inverter actually poll, at what
  slave address/baud/framing/cadence, and with what wording/word order?
* Are SOFAR PCC phase/total P words direct CHINT values, filtered/scaled/phase-
  summed values, or an internal/CT/fallback estimate? What is the role of
  `0x1062=40` and the observed CHINT CT/PT ratios (`0x0006`/`0x0007`)?
* Does `0x1060=0` at Labor still poll the CHINT meter for display only, poll a
  different source, or select a fallback computation for control?
* What is the current digital ARI `0x1029` value after the operator LCD enable?
* What grid-support/reactive behavior is associated with safety profile raw
  `1008` versus `608`? The exact Labor `608` package is not present locally.

## 2. Manufacturer and firmware evidence for PCC acquisition/regulation

| Item | Inspected evidence | Assessment and limit |
|---|---|---|
| `0x1060` semantics | 2021 protocol PDF, V1.22 workbook row 560, V1.39 §5.3.3; follow-up firmware analysis | Documented as **PCC power acquisition device configuration** (configurable source selector), not an acquired measurement. Enumerations vary: 0 not used, 1 meter, 2 CT, 3 ARPC, 4 collector/logger. No firmware-specific (`01.08`/`01.36`) revision table exists locally. **Correction:** `V112351` leaves the Labor response word unpopulated, so raw zero is not a decoded `0` setting and does not establish meter disabled/unselected. ARI `[1]` is a valid meter-mode readback. |
| Functions documented to need a meter/PCC source | HYD 5–20KTL-3PH manual V13.2 §5.10.3, §5.11, §7.4.3 item 11 | Unbalanced Support (`0x1038`) explicitly requires the supplied three-phase smart meter and correct phase correlation for independent per-phase response; feed-in limitation (`0x1023`) also needs meter/CT; self-use/grid balance needs grid information. The documents do **not** state that `0x1060` is the single switch consumed by every loop, nor that mode 0 disables all per-phase functions or telemetry. |
| Local configuration interface | Manual V13.2/V8.1/V10.0/2026 menus | No local HYD 5–20KTL-3PH LCD menu for `0x1060` was found. Other model families have PCC meter/CT menus; they are not evidence for this model/firmware. The verified local method is the bounded read-only research probe with explicit mask exception. |
| `0x1069` / `0x106A/B` | V1.22 rows 569–571; manual V13.2 §7.4.3 items 12–13; 2026-12-14 bounded read and 2026-12-11 LCD photographs | Documented as total PCC deviation calibration (±300 W), purchase-limit enable and purchase-limit value. Raw `[0,0,0]` was read on both under mask-unsupported exception; LCD showed `PCC Buy Power Control 0003.0kW` on ARI. The raw zero for `0x106B` conflicts with the LCD and is **not** treated as a confirmed 0 W setting. No writes. |
| Firmware feature strings | Independent binary/string inspection of official archives | V120005 contains `Feed-in Priority`, `30 days SOC Calibration`, `E-Saving`, `Sleep` and `PCC Meter Control`; V112351 lacks these and contains other EPS/PCC/safety menu strings. This establishes feature/UI differences, not a specific `0x1060`/`0x1029` encoding change. |
| Safety/grid profile | `0x2005=[1008]` ARI, `[608]` Labor; `0x2004=[3328]` both; package headers | ARI `1008` matches embedded V120005 Austria safety headers `13,00,1008` (TOR-A cos phi and TOR-A Q-U). V112351 Austria archive carries `13,00,1051`; Labor `608` exact package is absent. Safety profile is an actual independent profile/package difference that could affect grid-support/reactive behavior; no evidence proves it altered the observed active/phase loop. Keep it separate from `0x1060` and firmware version. |
| `0x1029` EPS control | Documented enum 0 off, 1 on/no cold start, 2 on/cold start; latest stored ARI `[0]` 2026-12-14 vs LCD Enable 2026-12-19 | Stale snapshot candidate, not current mismatch; see section 5. |

**Conclusion on `0x1060` (corrected 2026-12-21):** ARI `[1]` is consistent
with meter mode selected. `V112351` leaves the Labor response word
unpopulated; raw zero does **not** establish that the PCC meter is disabled,
unselected or absent. It is not a direct measurement and does not by itself
prove a control-loop behavior; all causal statements remain conditional on
native meter/passive evidence and, if ever separately authorized, a controlled
A/B comparison. Per the current constraints, do not write `0x1060` or any
safety/battery/firmware setting.

## 3. Native CHINT registers versus SOFAR PCC registers

The CHINT DTSU666 manual documents meter-side registers in `0x0000/0x1000/0x2000`
space, FC03, IEEE-754 F32 high-word (ABCD) first, with fixed secondary-side
scales. The inverter register map is a different namespace. No documented
forwarding path exposes native CHINT registers through the inverter or logger.
All CHINT repository observations remain synthetic fixtures until an authorized
physical receive-only capture succeeds.

| CHINT native register (secondary side) | CHINT scale/unit | SOFAR register(s) | SOFAR scale/unit | Relationship and limitation |
|---|---|---|---|---|
| `0x2000/0x2002/0x2004` Uab/Ubc/Uca | ×0.1 V | No PCC line-voltage equivalent; inverter `ac_voltage_l1/l2/l3` `0x048D/0498/04A3` | ×0.1 V | SOFAR grid/PCC voltage words `0x04B0...` are zero/mask-unsupported. Inverter AC voltage is inverter-side, not proven same point. |
| `0x2006/0x2008/0x200A` Ua/Ub/Uc | ×0.1 V | None available (PCC voltage unavailable) | — | Phase voltage is unavailable from SOFAR PCC; only estimated reconstruction `U_PCC≈U_INV` exists with explicit assumption. |
| `0x200C/0x200E/0x2010` Ia/Ib/Ic | ×0.001 A | `0x0492/0x049D/0x04A8` PCC current L1/L2/L3 | U16 ×0.01 A | Both report phase RMS-ish current; SOFAR has no sign and 10 mA quantization. Historical Emonio vs SOFAR current ratios were non-uniform (about 1.15/1.15/1.32), so no 1:1 relation is assumed. |
| `0x2012` Pt total active power | ×0.1 W | `0x0488` PCC total active power | I16 ×10 W | SOFAR total equals sum of phase P words exactly in every cycle; CHINT total may or may not equal its phase sum (to be observed). Sign-to-import/export mapping is unresolved for both. |
| `0x2014/0x2016/0x2018` Pa/Pb/Pc | ×0.1 W | `0x0493/0x049E/0x04A9` PCC phase P | I16 ×10 W | Same physical quantity candidate, different scale/quantization and unresolved sign/boundary. If CHINT phase values survive unchanged, SOFAR 10 W words should be close to CHINT ×0.1 after accounting for rounding; this is a key passive-capture test. |
| `0x201A` Qt total reactive power | ×0.1 var | `0x0489` PCC total Q | I16 ×10 var | SOFAR returned raw `[0]` and mask-unsupported on all retained cycles; cannot be interpreted as measured zero. Native CHINT signed Q is the direct discriminant. |
| `0x201C/0x201E/0x2020` Qa/Qb/Qc | ×0.1 var | `0x0494/0x049F/0x04AA` PCC phase Q | I16 ×10 var | Same unresolved zero/mask status. CHINT PF sign convention is documented inductive positive/capacitive negative; SOFAR sign is provisional. |
| `0x202A` PFt total, `0x202C/2E/30` PFa/b/c | ×0.001 | `0x04BD` total PF; `0x0495/0x04A0/0x04AB` PCC phase PF | ×0.001 | SOFAR total PF is nearly constant `-1.0/-0.999` and unresolved; PCC phase PF returned zero/mask-unsupported. Do not map signs or substitute CHINT PF without qualification. |
| `0x2044` frequency | ×0.01 Hz | `0x0484` frequency | ×0.01 Hz | SOFAR `0x0484` is inverter AC frequency; physical point should be verified during capture. |
| `0x0003` wiring mode | 0 = 3P4W, 1 = 3P3W | None | — | Phase values are documented invalid in 3P3W mode; read/observe before interpreting native phases. |
| `0x0006` CT ratio IrAt, `0x0007` PT ratio UrAt | IrAt ×1; UrAt ×0.1 ratio | Inverter `0x1062` CT ratio raw `[40]` both | configured ratio only | Not inherently the same field; CHINT values are secondary-side and require observed ratios; it is unresolved whether meter firmware ratio-corrects communication values. No 1:1 or ratio assumption is made. |
| `0x0000` meter software version | raw | None | — | No device identity/model register on SOFAR; capture provides meter evidence. |
| `0x101E`/`0x1028` active energy positive/negative; `0x1032/103C/1046/1050` reactive energy quadrants | kWh / kvarh | SOFAR energy counters exist in another map | — | Positive/negative CHINT energy labels are not mapped to import/export or charge/discharge; do not compare counter deltas as equivalent without a confirmed mapping. |

**What a physical capture can decide:** (1) whether native CHINT phase P/Q/I/U
values are actually present in inverter polling; (2) whether SOFAR PCC words
match native CHINT values within their scales/quantization or show filtering,
phase aggregation or a different source; (3) whether the `0x1060=0` Labor
device polls the meter differently from the `0x1060=1` ARI device; and (4)
whether Q/S/PF availability differs between native meter and SOFAR map. It
cannot by itself prove control-loop identity unless capture is synchronized
with inverter telemetry and matched operating states.

## 4. Acquisition correlations and synchronization evidence (2026-12-19)

### 4.1 Method and data coverage

The analysis used the preserved read-only decoded exports with original register
words from the 2026-12-19 experiment snapshot, not a live device or production
database. Each cycle was grouped by `cycle_id`; values were compared within the
same cycle using the stored sequence timestamps. The decoded rows carry raw
words, cycle/block/measurement IDs, catalogue/decoder versions, semantic/sign
status and request/response timestamps. Results are descriptive associations;
sequential AC/PCC/battery/PV reads are not simultaneous, 10 W power words and
1% SOC words are quantized, and the BMS scaling caveat stands.

Retained coverage: ARI 13,513 cycles (09:09:15–15:11:28 UTC), Labor 8,135 cycles
(09:09:14–15:11:28 UTC), with a data gap of about 2.7 hours around
11:25–14:10 UTC and state changes outside the controlled window. Full-window
pooled correlations are affected by those state/time changes; the controlled
14:49–15:11 UTC stable windows P1–P7 are the primary within-state evidence.

### 4.2 ARI stable windows P1–P7 (14:49–15:11 UTC)

Reported decoded values; PCC raw negative values correspond to import in the
observed charging transitions (sign preserved, not independently validated).

| Phase | State | Cycles | Battery W mean | PV1 W mean | PCC raw total W mean ± SD | PCC L1/L2/L3 W mean | Inverter AC W mean | LOAD total W mean | DC bus V mean | SOC % / temp °C |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| P1 | Self-use baseline | 257 | 105.18 | 190.86 | +0.51 ± 27.81 | +1.91 / −2.22 / +0.82 | 74.47 | 170.82 | 671.40 | 59 / 7 |
| P2 | Passive 0/50/400 | 246 | 97.85 | 188.62 | −0.20 ± 19.20 | −0.28 / −1.91 / +1.99 | 75.12 | 168.62 | 669.66 | 59 / 7 |
| P3 | Passive 0/50/200 | 228 | 93.07 | 189.39 | −1.58 ± 19.10 | −0.48 / −0.26 / −0.83 | 73.38 | 168.86 | 670.38 | 59 / 7 |
| P4 | Passive 0/100/200 | 224 | 100.27 | 183.08 | −0.54 ± 4.80 | −0.18 / −0.09 / −0.27 | 68.88 | 167.98 | 671.37 | 59 / 7 |
| P5 | Passive 0/100/400 | 225 | 100.00 | 186.22 | −1.91 ± 5.12 | −2.00 / −0.44 / +0.53 | 68.71 | 173.42 | 671.43 | 59 / 7 |
| P6 | Passive 0/50/400 | 223 | 82.65 | 177.09 | +3.18 ± 14.34 | +0.81 / +0.49 / +1.88 | 82.56 | 174.66 | 672.68 | 59 / 7 |
| P7 | Restored Self-use | 223 | 94.71 | 178.70 | −1.21 ± 35.03 | −3.41 / +3.32 / −1.12 | 77.53 | 171.88 | 673.89 | 59 / 7 |

Key within-phase correlations (Pearson r; same-cycle association; `n/a` when a
series is constant or unavailable):

| Pair | P1 | P2 | P3 | P4 | P5 | P6 | P7 |
|---|---:|---:|---:|---:|---:|---:|---:|
| PCC total vs battery power | −0.511 | −0.364 | −0.242 | −0.964 | n/a (battery constant) | −0.457 | −0.342 |
| PCC total vs inverter total | +0.021 | +0.323 | +0.341 | +0.114 | +0.262 | +0.394 | +0.232 |
| PCC total vs LOAD total | +0.025 | −0.039 | +0.038 | −0.056 | −0.170 | +0.213 | +0.079 |
| PCC total vs PV1 power | +0.004 | −0.031 | +0.038 | +0.049 | −0.004 | −0.134 | +0.006 |
| PCC total vs DC bus voltage | +0.071 | +0.143 | +0.047 | −0.109 | +0.081 | −0.173 | −0.054 |
| PCC L1 vs L2 active P | +0.708 | +0.573 | +0.392 | +1.000 | −0.108 | +0.259 | +0.896 |
| PCC L1 vs L3 active P | +0.375 | −0.018 | +0.230 | +0.894 | +0.119 | +0.693 | +0.938 |
| PCC L2 vs L3 active P | +0.545 | +0.407 | +0.428 | +0.894 | +0.051 | +0.584 | +0.920 |
| Battery vs inverter total | +0.395 | +0.141 | +0.127 | −0.101 | n/a | −0.125 | +0.313 |
| Battery vs LOAD total | −0.065 | +0.013 | −0.151 | +0.064 | n/a | −0.136 | +0.041 |
| Battery vs DC bus voltage | +0.016 | −0.054 | +0.037 | +0.113 | n/a | +0.199 | −0.289 |
| Battery vs PV1 power | −0.076 | −0.001 | −0.071 | −0.056 | n/a | +0.212 | −0.134 |
| LOAD L1 vs L2 | −0.875 | −0.905 | −0.954 | n/a (both constant) | n/a | n/a | n/a |
| LOAD L2 vs L3 | −0.866 | −0.889 | −0.541 | n/a | n/a | n/a | n/a |

Interpretation:

* Within stable ARI states, PCC total is weakly to moderately positively
  associated with inverter total, nearly uncorrelated with LOAD/PV/DC-bus, and
  negatively associated with battery charging because higher charging slightly
  increases import. The association is not a 1:1 energy slope: PV1 (~177–191 W)
  is roughly comparable to battery charging (~83–105 W) plus inverter AC
  (~69–83 W), leaving only a few watts of net PCC exchange. Mean
  `battery + inverter - PV` residuals across P1–P7 were −6.5 to −22.9 W; this
  is an unclosed measurement/loss boundary, not proof of generation or error.
* PCC phase active powers move largely in common mode (positive correlations
  within each phase state; tightest in P4/P7). The phase values are near zero
  individually despite large PCC phase currents (~7.5–7.9 A overall), so
  near-zero total PCC active power can coexist with large reactive/capacitive
  current and quantization. Without signed Q/PF measurement, do not infer
  physical reactive compensation from active P alone.
* LOAD/EPS phase powers are anti-correlated while total stays ~160–180 W,
  confirming redistribution among reported phases at constant total. Without
  independent phase metering this cannot be attributed to physical load movement
  versus internal LOAD/EPS phase mapping.

### 4.3 Labor stable windows P1–P7 and full-window context

| Phase | Cycles | Battery W mean | PV1 W | PCC raw total W mean ± SD | PCC L1/L2/L3 W mean | Inverter AC W mean | LOAD total W mean | DC bus V mean | SOC % / temp °C |
|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| P1 | 141 | 50.64 | 0 | +0.28 ± 10.21 | −0.50 / +0.07 / +0.71 | −9.86 | 190.00 | 682.25 | 82 / 23 |
| P2 | 129 | 50.70 | 0 | −0.85 ± 9.52 | +0.78 / −0.47 / −1.16 | −9.69 | 190.00 | 681.00 | 82 / 23 |
| P3 | 130 | 41.15 | 0 | +0.08 ± 9.92 | −0.38 / −1.00 / +1.46 | −10.15 | 190.08 | 679.94 | 82 / 23 |
| P4 | 121 | 45.87 | 0 | +0.66 ± 10.63 | −1.57 / +0.17 / +2.07 | −10.91 | 190.41 | 679.45 | 82 / 23 |
| P5 | 123 | 45.69 | 0 | −0.08 ± 9.45 | +0.33 / −0.33 / −0.08 | −10.81 | 199.19 | 686.70 | 82 / 23 |
| P6 | 125 | 42.24 | 0 | +0.24 ± 11.25 | +1.76 / −0.56 / −0.96 | −8.48 | 193.12 | 688.06 | 82 / 23 |
| P7 | 125 | 45.76 | 0 | −1.28 ± 7.83 | +0.48 / −0.40 / −1.36 | −12.40 | 196.32 | 688.72 | 82 / 23 |

Across all 8,135 Labor cycles, PCC phase currents are 6.84/6.65/6.75 A while
inverter phase currents are about 0.64 A and PCC total active power is mean
−0.155 W, median 0 W, SD 14.9 W. LOAD totals are mostly 190–250 W with phase
patterns fixed around L1/L2/L3 60/70/60 W; battery charging persists at PV=0.
Unlike ARI, Labor has no active converter/PV excitation in the retained data,
so its phase-P correlations cannot test unbalanced support under load. Its
negative battery-vs-PCC correlation (about −0.2 to −0.4 in stable phases) has
very small absolute PCC variation and is not a substitute for matched tests.

Full-window ARI pooled statistics (mean PCC raw total −49.44 W, median −50 W,
SD 78.63 W, range −820…510 W) are **state-mixed**: they include earlier
zero-PV import periods and the 2.7 h gap. Pooled correlations (PCC vs inverter
+0.731, vs battery −0.464, vs LOAD −0.066, vs PV1 +0.265, vs DC bus −0.379)
therefore describe the mixture of operating states, not a within-state law.
Labor full-window pooled PCC total correlations were +0.213 with inverter,
−0.196 with battery, +0.127 with LOAD, +0.069 with DC bus and undefined with
PV1 (constant 0); its PCC total is nevertheless near zero with SD 14.9 W. The
same state-mixing caution applies to the earlier 2026-12-14 retained-window
analysis.

### 4.4 Consistency, quantization and unusual values

* PCC total equals the sum of its three phase words in every cycle on both
  devices (ARI 13,513/13,513; Labor 8,135/8,135; max difference 0 W). Inverter
  total minus phase sum is within ±20 W (ARI mean +2.09 W, SD 7.72 W; Labor
  mean −2.06 W, SD 6.83 W). LOAD total minus phase sum is within ±20 W on ARI
  (mean −0.004 W, SD 1.19 W) but reached ±260/660 W in rare Labor sequential
  transitions (SD 8.03 W), consistent with separate sequential reads.
* ARI inverter reactive power total was zero in all stable P1–P7 cycles, but
  full-window ARI had 424 nonzero cycles including large ±9000 var raw-word
  excursions around 11:20–11:25 UTC. These values are preserved raw evidence
  but have unresolved semantics; they are not used as physical reactive power.
  Labor inverter total Q was zero in every retained cycle.
* All signed power values retain `sign_status=unvalidated_preserved`; raw
  negative PCC was interpreted only as import in the observed charging
  transitions, not as a globally validated sign convention.

### 4.5 Historical Emonio overlap and cross-site pairing

* The earlier 2026-12-14 Emonio overlap (29 valid records) remains the only
  independent local reference: Emonio total P mean +102.6 W, Q −6244.5 var,
  phase P −10.2/−48.8/+161.6 W, S 6251 VA; ARI SOFAR PCC total P −14.1 W and
  inverter total P +65.5 W, estimated phase-sum S 5181 VA, PCC phase currents
  15–32 % below Emonio depending on phase. This is not simultaneous (offset
  up to ~0.75 s, Emonio 5 s recording) and physical boundaries are unknown.
* Nearest-time pairing of the 2026-12-19 ARI/Labor data within 2.5 s over the
  full overlap produced 8,053 pairs (ARI cadence median ~0.84 s, Labor median
  ~1.03 s; ARI-minus-Labor offset mean +0.27 s, median +0.23 s, p95 +0.96 s).
  Pair correlations were near zero (PCC total r≈−0.002; inverter total −0.057;
  battery −0.075; PV undefined because Labor is constant 0). In P1–P7 only
  ~120–138 pairs per 180 s window exist after one-to-one nearest pairing;
  offsets reach ~2.2 s. This confirms time overlap alone does not create a
  matched comparison: excitation, LOAD phase mapping, SOC/temperature and
  firmware all differ.

### 4.6 Relevance to the two permanent objectives

* **Battery charging without additional active grid import:** the strongest
  direct evidence is ARI P4/P5 (`Blo=100 W`) with battery charging at
  `100 W`, PV1 ~`183–186 W`, and decoded PCC total near zero (`-0.54/-1.91 W`
  raw). In contrast, the zero-PV same-day Passive transition charged ~320 W
  with ~377 W normalized PCC import. Thus PV/DC input support and the charging
  state are distinguishable in existing data; reproducing Labor-like charging
  at ARI without additional grid import still requires a matched test and
  independent meter verification, and the current data do not prove zero true
  import beyond 10 W quantization/offset.
* **Manufacturer-supported configuration/control through the Viewer:** current
  evidence confirms a real `0x1060` configuration difference and stale `0x1029`
  readback, but the controller semantics and effective phase behavior remain
  unproven. No write, firmware change or new control surface is justified.
  Read-only evidence/display is the correct next step.

### 4.7 Installation-boundary reconciliation (2026-12-21 update)

The actual ARI installation drawing dated 2026-12-19 establishes the physical
boundaries that were previously listed as unknown:

* **Emonio P3** measures upstream of both the experimental transformer-fed DC
  circuit and the CHINT DTSU666. Its current/active/reactive values are the
  vector sum of the transformer-fed branch and the inverter GRID/CHINT branch
  (plus any shared upstream wiring/metering).
* **CHINT DTSU666** measures the inverter GRID branch, downstream of Emonio.
* The **three 50 uF delta capacitors** are connected to the physical LOAD
  output of the inverter. The observed Emonio total Q (~-6.24 kvar in the
  2026-12-14 29-record recording) is consistent in scale with an ideal
  3 x 50 uF delta bank at ~387.7 V line-line (-7.08 kvar; equivalent ~44.1 uF
  per branch at the observed voltages), with tolerance/harmonics/waveform/other
  reactive paths remaining; SOFAR PCC Q/S/PF are mask-unsupported, so reactive
  comparison is not possible from SOFAR PCC registers.

Reconciliation of the historical simultaneous 2026-12-14 16:10:45 UTC Viewer
screenshot (Emonio -55.5964/-70.8406/+152.4418 W, total +26.0048 W; SOFAR PCC
+10/+20/+10 W, total +40 W):

* Per-phase differences are -65.60/-90.84/+142.44 W (6.6/9.1/14.2 LSB of the
  10 W SOFAR phase word); they cancel in the total (-14.00 W). The similar total
  is not phase agreement. At Emonio phase Q ~-2.0 to -2.25 kvar, the per-phase
  differences correspond to ~1.8-3.6 degrees of effective phase/current-path
  difference (scale check only: CT phase error, transformer branch vector,
  capacitor/LOAD coupling, phase mapping and SOFAR internal processing remain
  possible).
* Emonio/SOFAR PCC current ratios in the screenshot are 1.206/1.179/1.310
  (non-uniform); in the earlier recording overlap they are
  1.153/1.146/1.316. A single scalar CT ratio cannot reconcile all phases.
* Emonio includes the transformer-fed DC branch (PV-side input ~160-170 W in
  the screenshot), which is not in the CHINT GRID branch; exact totals are
  therefore not expected to match without separately measuring that branch.
* SOFAR PCC registers have different scaling/availability from native CHINT
  (10 mA unsigned current, 10 W active P, Q/S/PF unsupported/raw zero; native
  CHINT uses its own F32 register map/scales). No documented native-CHINT
  forwarding path exists. The leading hypothesis is that SOFAR PCC values are
  inverter-processed feedback/telemetry (possibly derived from CHINT), not an
  unmodified native CHINT image; transformed-native CHINT and
  boundary/phase-calibration explanations remain compatible until a
  synchronized passive native CHINT capture is compared with Emonio and SOFAR.

The earlier section 4.5 statement that "physical boundaries are unknown" is
superseded by this topology update; historical values, non-simultaneity
qualifications and the need for synchronized native CHINT/Emonio/SOFAR capture
remain unchanged. Full numerical analysis is in the
[energy-balance residual investigation](energy-balance-residual-and-regulation-investigation.md)
section 8.8; private reproducibility artifacts are outside Git.

## 5. Stale ARI `0x1029` read-only resolution path

* **Last digital observation:** ARI `eps_control` raw `[0]` (documented
  `emergency_power_supply_disabled`) at 2026-12-14 17:13:01.724096 UTC, from
  `targeted_regulation_research` snapshot `ad936b1f-1493-480d-93a3-c7d2f76448be`;
  `config_basic_mask` declares `0x1029` supported. The 2026-12-18/19 auxiliary
  snapshots contain no newer successful `eps_control` read.
* **Conflicting evidence:** 2026-12-19 ARI LCD shows `EPS Mode Control:
  Enable`; operator reports EPS enabled on both sites. Therefore stored `[0]`
  is stale evidence, not a confirmed current difference.
* **Pending exact read-only action (when ownership permits):** run the existing
  bounded probe with only the EPS plan after explicit operator authorization
  and only when the operational service is not the active owner:
  ```bash
  .venv/bin/python tools/regulation_probe.py \
      --config config.toml --confirm-exclusive-ownership \
      --plans eps --ledger /tmp/opencode/eps-probe.json
  ```
  For each enabled device this evaluates the stored `config_basic_mask` and
  issues one FC03 request `0x1029/1` (no retry of a Modbus exception; one
  transient retry maximum), preserves raw words and mask evidence in the
  auxiliary ledger, and never writes. Because the tool opens the configured
  operational store to persist evidence, obtain explicit operator approval for
  that write-to-evidence step as well. As last observed, the running service is
  the sole local channel owner; no request was sent, no service was paused or
  restarted, and no database row was created by this investigation.
* **Expected outcome:** raw `[1]` would corroborate the LCD enable
  (`enabled_no_cold_start`); raw `[0]` would indicate a stale physical state or
  menu/register discrepancy; an exception/communication failure remains a
  read failure, not a value. Preserve whichever occurs and keep EPS unchanged.

## 6. Synchronized ARI/Labor comparison design

**Decision on Viewer support:** the existing Viewer is sufficient for storage,
per-device display/export and snapshot comparison, but does **not** provide a
production-data synchronized ARI/Labor time-series comparison retaining raw
words and firmware-specific decoding. Do not duplicate architecture or add a
second acquisition/store path. For this investigation, use preserved per-device
exports with the read-only analysis layer; any future in-Viewer support should
be a minimal GET-only extension of existing `web/queries.py`/`web/routes.py`
read paths (reusing `ari-sofar.sqlite`, existing definitions, raw export
columns and provenance), not a new worker, transport, database or CHINT-like
path. See section 7 for the capability inventory and minimal extension sketch.

### 6.1 Data contract (must be preserved per record)

Every selected measurement or cycle record in a comparison artifact must carry:

* device identity and installation role; firmware strings (`V120005`/
  `V112351`), protocol (`01.36`/`01.08`), safety/country raw words,
  `0x1060`/`0x1062`, `0x1029` with acquisition timestamp/status;
* `cycle_id`, `block_id`, `measurement_id`, `cycle_started_at`, per-block
  `request_timestamp` and `response_timestamp` (UTC, with source clock/offset
  where known); raw register address/count and original register words;
  catalogue ID/version, decoder version, semantic/sign/validation status,
  communication/decoding/storage outcome and error fields;
* raw-derived engineering value separate from any calculated/estimated layer;
  missing values remain null with reason, never zero or interpolated;
* source label (`production_inverter`, `chint_passive`, `emonio`), capture/
  session ID, and qualification/eligibility (`not_calculation_eligible` for
  CHINT secondary values, unresolved flags for BMS cross-version fields).

### 6.2 Alignment and windowing algorithm

1. Group measurements by `cycle_id` per device; do not pair different registers
   as if simultaneous. A cycle-level reference time is `cycle_started_at` with
   the min/max response timestamps recorded; keep per-block offsets.
2. Define analysis windows in absolute UTC `[start, end)`, with explicit
   exclusions for settling and gaps. Compute per-device window statistics,
   sample counts, coverage and missingness before comparing.
3. For cross-device pairing, pair cycles one-to-one by nearest reference time
   within a declared tolerance (for the existing 1–3 s cadence, 2.5 s; record
   actual offset distribution) or use fixed UTC bins with sample counts. Never
   claim simultaneity; report paired count vs available cycles and unmatched
   counts. No interpolation across gaps (integration only when explicitly
   labelled with maximum gap and coverage).
4. Compare only quantities with matching physical quantity/unit/sign
   convention. Always report raw-word differences separately from decoded
   differences; flag `not_comparable` when catalogue/sign/scale supports differ
   (notably BMS `0x900E` capacity/temperature, `0x106B` LCD conflict, mask-
   unsupported zero Q/S/PF).
5. Compute descriptive metrics: phase/total P, phase sums and spreads,
   normalized import only as an explicitly labelled analysis transform, LOAD
   phase/total, inverter P/Q, DC bus, PV1/PV2, battery V/I/P/SOC/temp, energy
   integration (signed, with coverage), correlation/lag only as descriptive
   same-cycle/paired associations. Keep firmware/safety/state segmentation; do
   not pool different firmware or operating states without showing the subsets.

### 6.3 Required comparison segments and output

* Baseline/self-use, Passive steps, restored self-use and any separately
  authorized matched Labor excitation, each as explicit windows with stable
  periods excluding settling; record `Blo/Bup/Gdes`, mode, operating state,
  SOC/temperature and PV input per window.
* Output a sanitized summary (window means/medians/SD/min/max/counts,
  paired offsets/coverage, correlation tables, consistency checks,
  per-metric comparability status) plus private per-cycle/raw artifacts
  outside Git. Include checksums/provenance and a manifest identifying source
  files, firmware/catalogue/decoder versions and analysis script version.
* Validation checks before interpretation: raw word ↔ decoded value parity,
  phase-sum vs total, timestamp ordering/cadence, missing/gap accounting,
  duplicate/unmatched cycles, catalogue/firmware identity per device, and that
  no value was substituted or promoted.

## 7. Viewer capability decision

| Viewer/API capability | What it supports | Gap for synchronized ARI/Labor comparison |
|---|---|---|
| Selected-device measurements/history and `/api/v1/devices/{id}/history`, `/api/v1/export` | Authoritative stored measurements, raw/decoded/calculated layers, provenance, per-device CSV/JSONL | Single selected device; no built-in two-device synchronized view or combined raw+decoded export |
| Settings drawer `/api/v1/auxiliary/comparison` | Latest stored auxiliary parameter snapshot and raw-word relation | Snapshot only; no continuous electrical correlation/time windows; raw word relation is not a confirmed semantic comparison |
| Activity Log `/api/v1/activity` | Combined read-only sessions, physical commands, audit and observed events | Audit/event history, not synchronized electrical measurements |
| CHINT meter drawer and `/api/v1/meters/comparison` | Compares stored CHINT observations with associated inverter PCC values, nearest-time pairing, no simultaneity, raw words retained | Requires a configured passive meter DB; no meter interface is configured and all shipped CHINT observations are synthetic; compares meter to its installation's inverter only, not ARI vs Labor |
| `/api/v1/ems/comparison` | Backend descriptive two-device EMS research comparison with overlap/missing coverage and firmware note | Separate disabled-by-default EMS research DB; Viewer EMS workspace removed; not fed by production measurement DB; lacks raw measurement IDs/words and full firmware/catalogue provenance |

**Decision:** do not add a parallel acquisition path or duplicate measurement
store. For the current milestone, use existing read-only per-device exports and
the preserved offline analysis script; no Viewer code change is required. If
in-Viewer synchronized comparison is later requested, the minimal additive
implementation is a GET-only report over the existing read-only production
queries (same `ari-sofar.sqlite`, raw words and provenance included), reusing
the existing history/chart/table components and optional download. Do not
enable or depend on the separate EMS research database, open a meter interface
from the browser/service, or introduce new writes.

## 8. Isolated receive-only CHINT RS485 capture plan

The physical interface, wiring, isolation, serial-parameter discovery, bounded
capture and rollback rules in
[CHINT physical integration](../chint-physical-integration.md) remain
authoritative. The following adds the synchronized ARI/Labor evidence profile;
it is **not authorized or executable** without separate operator approval and
hardware.

### 8.1 Prerequisites and safety gates

1. Galvanically isolated, receive-only RS485 listener (at least 2.5 kV; no
   enabled transmit driver; hardware driver-enable tied off and verified with a
   differential probe; high impedance; short stub <0.3 m; no termination/bias
   change). No standard USB-RS485 dongle that can transmit; no second master,
   no Modbus TCP polling gateway, no meter or inverter reconfiguration.
2. Operator approval and electrical safety review for the physical tap on both
   sites; inverter remains the sole polling master. Preserve existing A/B pair
   and bus loading. If no traffic is observed, stop; never active-scan/brute
   force.
3. Meter slave address, baud, parity/data/stop bits established only from
   observed complete CRC-valid frames. Record unknown values as unknown.
4. Keep Labor autonomous Self-use during passive measurement; delta capacitors
   remain connected; do not change `0x1060`, EPS, firmware, battery settings or
   service in that measurement plan. Independent operator control configuration
   is governed separately by the 2026-12-21 equal-access contract and existing
   protections.

### 8.2 Synchronized capture profile

1. **Clock preparation:** synchronize capture workstation(s) to UTC (NTP or
   traceable reference); record clock offset/uncertainty and source timestamps.
   If one listener is moved between sites, capture sequential windows with
   recorded UTC start/end and matched electrical/converter state rather than
   claiming simultaneous ARI/Labor capture.
2. **Bounded capture:** at most 10 minutes or 500 frames per session, whichever
   comes first (existing procedure). Record original bytes and UTC observation
   timestamps before decoding in the replay format
   `{"observed_at": "...+00:00", "direction": "request|response", "hex": "..."}`.
   Capture both ARI and Labor ideally within corresponding UTC windows and with
   the same inverter polling/capacitor/converter state documentation.
3. **Concurrent inverter evidence:** use the existing monitor's persisted
   read-only exports (raw, decoded, auxiliary, timestamps) over the exact same
   UTC window; do not add a second master or alter acquisition. Record inverter
   firmware/protocol, `0x1060/0x1062`, `0x1029` status, safety profile, SOC/
   temperature and BMS words.
4. **Stop criteria:** stop immediately on inverter communication alarm, loss of
   meter polling, bus disturbance, unexpected traffic, or if any safety/
   authorization condition changes. Never transmit from the workstation.
5. **Storage/replay:** store raw captures outside Git; replay offline through
   the existing passive meter CLI into a separate meter SQLite file:
   ```bash
   ari-sofar --config config.toml meters replay \
     --registry /path/to/meters.toml --meter <meter-id> \
     --capture /path/to/capture.jsonl \
     --database /path/to/meters.sqlite \
     --mode passive_capture --source-label passive_capture
   ```
   Preserve frame/exchange/observation rows, diagnostics, raw words, secondary
   values and primary candidates only if actual ratio registers were observed.
6. **Comparison:** run the existing offline CHINT-vs-inverter comparison over
   the same UTC window with nearest-time pairing, offsets, coverage and
   sign-disagreement reporting; add ARI/Labor cross-site window summary using
   section 6's data contract. Never substitute a meter value for inverter PCC,
   never promote secondary/primary values to qualified, and never infer
   simultaneity.

### 8.3 Acceptance criteria and current blockers

Capture is acceptable only if: receive-only interface verified; no workstation
transmit/second master; inverter/meter traffic remained operational; at least
one CRC-valid request/response associated (prefer multiple polling cycles);
raw bytes persisted before decode; observed slave/function/address/word counts/
framing documented or unknown; secondary values plausible and unqualified;
CT/PT ratios observed or explicitly unresolved; missing/stale coverage retained;
no eligibility promoted; and rollback disconnect-only/no configuration change
with capture evidence preserved.

Current blockers unchanged: no isolated receive-only hardware, no operator
approval for physical tap, meter address/baud/parity/stop bits unknown, polling
cadence/register coverage unknown, installed CT/PT ratios/wiring unknown, and no
independent reference at the meter point. All repository CHINT data remain
synthetic.

## 9. Prioritized next steps

1. **Read-only, no ownership interruption:** use existing stored exports to
   generate the synchronized comparison artifacts described in section 6 for
   the preserved 2026-12-19 windows; keep raw words/firmware/safety metadata
   and document known confounds.
2. **When operator authorizes ownership:** perform the bounded FC03
   `0x1029/1` read per enabled device with ARI priority (and optionally
   `0x1060/0x1062`/`0x1069–0x106B` under their existing reviewed scope) with no
   write and no service restart unless separately approved; record raw result/
   exception. Recheck safety profile raw values only if ownership/mask
   conditions permit; keep `1008` vs `608` as a separate factor.
3. **Separate operator authorization:** install isolated receive-only taps and
   run bounded passive captures on ARI and Labor under equivalent polling and
   electrical conditions; compare native CHINT vs SOFAR PCC and, if present,
   Emonio. No second master, no active scan.
4. **Later matched electrical experiment (separate approval):** if needed to
   discriminate `0x1060`/firmware/safety/CT hypotheses, run matched converter/
   capacitor/battery steady states on both sites with synchronized read-only
   logging as in the existing comparison protocol. Do not change Labor, EPS,
   Unbalanced Support, feed-in limitation, safety profile, firmware or battery
   settings as part of this read-only plan.
