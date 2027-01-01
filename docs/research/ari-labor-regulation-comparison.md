# ARI / Labor comparative inverter-regulation investigation

Research date: 2026-12-14 (read-only investigation; baseline v0.8.3.1, schema v8,
retention 6 h). No device was contacted, no register was written, no selector
was changed, no acquisition worker was started or stopped, and no operational
configuration or database content was modified. The operational service was
left running throughout.

This document separates six evidence classes explicitly:

1. **Confirmed acquired evidence** — original words or decoded values stored in
   the private operational database, with their acquisition timestamps.
2. **Manufacturer documentation** — inspected official SOFAR/CHINT documents;
   documented semantics are not automatically validated on these firmware builds.
3. **Operator observations** — topologies, physical configuration, screenshots
   and reported experiments supplied by the operator.
4. **Calculated quantities** — values derived by the monitor from stored
   evidence (e.g. estimated `|Q|`, phase sums, descriptive statistics).
5. **Hypotheses** — candidate explanations with explicit supporting, contradicting
   and missing evidence.
6. **Unresolved interpretations** — questions the available evidence cannot decide.

Private serial numbers, network settings, credentials, raw Emonio recordings and
unsanitized private measurement exports are deliberately excluded.

### Evidence corrections — 2026-12-19

* **ARI EPS is physically confirmed enabled by operator-supplied LCD
  photographs dated 2026-12-19.** The stored digital `0x1029=[0]` value below
  is a **2026-12-14 acquisition only** and must not be presented as current
  configuration. The exact current enum (`1` vs `2`) requires a fresh digital
  read. Labor's `0x1029=[1]` is likewise a 2026-12-14 observation pending fresh
  confirmation. See
  [PCC feedback-path commissioning plan](pcc-feedback-path-commissioning-plan.md).
* **Operator-provided ARI topology (schematic supplied by the operator):** Emonio is
  upstream of the experimental DC circuit supply and the CHINT inverter branch.
  This is recorded as operator-provided topology, **not** independently verified
  wiring; exact CT/meter points and phase orientation remain unverified.
* Historical 2026-12-14 observations of `0x1060` (ARI `1`, Labor `0`) remain
  attributed to that date; fresh read-only revalidation is prepared in the
  commissioning plan.

---

## 1. Research objective

Determine why the SOFAR HYD 10KTL-3PH at ARI and the SOFAR HYD 8KTL-3PH at
Labor exhibit different active-power compensation and regulation behaviour under
experimental capacitive/converter conditions. The investigation tests whether
the difference is attributable to:

* per-phase (Unbalanced Support) configuration or effective implementation;
* feed-in limitation mode / total-versus-per-phase regulation;
* PCC sample-source mode (`0x1060`);
* PCC power bias or purchase-control target settings;
* meter/CT scaling, wiring, phase mapping or phase-angle error;
* firmware/protocol-dependent control behaviour;
* battery/BMS operating limits or state;
* reactive-power/apparent-power priority;
* country/grid-profile configuration; or
* actual differences in electrical topology and operating conditions.

No single cause is assumed. A register value difference alone is not treated as
proof of a causal control difference.

---

## 2. Installation comparison

| Item | ARI (`inverter_home`) | Labor (`inverter_lab`) | Evidence class |
|---|---|---|---|
| Model | SOFAR HYD 10KTL-3PH | SOFAR HYD 8KTL-3PH | Operator/model reference; no model identity register exposed |
| Rated AC power (datasheet) | 10 kW / 11 kVA max apparent | 8 kW / 8.8 kVA max apparent | Manufacturer datasheet |
| Rated power register `0x06ED` | Mask-declared unsupported; not requested | Mask-declared unsupported; not requested | Confirmed acquired mask |
| Inverter firmware strings `0x044F/0453/0457` | `V120005` (all three fields identical) | `V112351` (all three fields identical) | Confirmed acquired evidence |
| Modbus protocol `0x0044` | raw `[310]` → `01.36` | raw `[264]` → `01.08` | Confirmed acquired evidence |
| Hardware version `0x044D` | raw `[22064, 12337]` → `V001` | raw `[22064, 12337]` → `V001` | Confirmed acquired evidence |
| External meter | CHINT DTSU666, operator-confirmed; `0x1060=1` (meter selected) | CHINT DTSU666, operator-confirmed; `0x1060=0` (not used) | Operator + confirmed acquired snapshot |
| PCC CT ratio `0x1062` | raw `[40]` → 40 | raw `[40]` → 40 | Confirmed acquired snapshot |
| Battery module / layout | BTS 5K, layout `0x0201` | BTS 5K, layout `0x0201` | Confirmed acquired evidence |
| Battery BMS version | raw `10033`; components stage/major/custom/minor `86.1.0.33` | raw `10012`; components `86.1.0.12` | Confirmed acquired evidence; encoding unresolved |
| BMS pack cycles `0x060A` / `0x9074` | `0` / `0` | `64` / `64` | Confirmed acquired evidence |
| BMS alarm words `0x9016-0x9017` | raw `[4096, 0]` (bit 28 set) | raw `[0, 0]` | Confirmed acquired evidence; bit meanings unresolved |
| Battery SOC over stored window | 32–33 % inverter, 38–39 % BMS | 87–88 % inverter, 92–93 % BMS | Confirmed live / diagnostics |
| Battery temperature over stored window | 4 °C (inverter and BMS) | 22 °C inverter; BMS raw 22 (2.2 °C under catalogue scale — inconsistent) | Confirmed live / diagnostics; BMS unit unresolved |
| Converter / PV input state over retained window | PV1 130–190 W, 260–392 V, PV2 0 W | PV1 0 W (41.0–41.7 V), PV2 0 W (~100 V) | Confirmed live evidence |
| Operating state `0x0404` | code `2` (grid-connected) in every stored state observation | code `2` in every stored state observation | Confirmed acquired evidence |
| Unbalanced Support `0x1038` | raw `[1]` → enabled (documented enum) | raw `[1]` → enabled | Confirmed snapshot 2026-12-11; effective behaviour unproven |
| Feed-in limitation `0x1023` | raw `[0]` → disabled | raw `[0]` → disabled | Confirmed snapshot 2026-12-11 |
| EPS control `0x1029` | **Physically confirmed enabled by operator LCD photographs dated 2026-12-19; exact enum pending fresh read** (2026-12-14 digital `[0]` is historical only, not current) | 2026-12-14 digital `[1]` enabled/no cold start; fresh read pending | Operator-supplied physical observation + historical acquired evidence |
| Energy storage mode `0x1110` | raw `[0]` → self-use/self-consumption | raw `[0]` → self-use/self-consumption | Confirmed snapshot 2026-12-11 |

The two devices therefore share the same product family, meter model and core
regulation settings, but differ in **model/rating**, **firmware/protocol**,
**PCC sample-source mode**, **AC/basic/battery capability masks**, **battery
configuration and BMS identity**, **battery operating state**, and **current
converter excitation**.

---

## 3. Existing electrical observations

### 3.1 Operator-supplied observations (reference context, not local Modbus truth)

The operator reports that the experimental system consists of a three-phase
grid with neutral, a SOFAR hybrid inverter, CHINT DTSU666 PCC meter, independent
Emonio P3 measurement, battery, single-phase 1:1 transformer, capacitor/diode
converter feeding the inverter PV input, and a three-phase delta-connected
capacitor network described by the operator as 3 × 50 µF. The PV input is not
supplied by ordinary solar panels. Measurement boundaries between Emonio, CHINT
and inverter terminals have not been conclusively established from digital
evidence; they remain explicit unresolved variables. Operator-supplied schematic
(provided by the operator) places Emonio upstream of the experimental DC circuit supply and the
CHINT inverter branch; this is recorded as **operator-provided topology, not
independently verified wiring**.

Operator-supplied ARI observations include:

* capacitive reactive power approximately −6.2 to −6.4 kvar at the Emonio point;
* very low total power factor;
* negative active power on individual phases and positive active power on others;
* relatively low net grid active power;
* PV input approximately 160–170 W in observed screenshots;
* battery charging during some observed conditions;
* persistent negative active power on L2, attributed by the operator to the
  converter and inverter not compensating that phase to zero.

One operator screenshot reported simultaneously: Emonio total P `+75.3264 W`,
total Q `−6442.2031 var`, total S `6447.9702 VA`; SOFAR inverter AC P `+110 W`,
PCC P `+20 W`, PV input P `+160 W`, battery charging P `+30 W`. These exact
screenshot values are retained as operator reference context; they are not
independently verified in the retained database window and are not used as
substitutes for stored measurements.

An earlier operator report gave Emonio averages L1 `−9.94 W`, L2 `−48.64 W`,
L3 `+161.96 W`, total `+103.38 W`, total Q `−6239.15 var`.

### 3.2 Locally stored Emonio recording (independent instrument evidence)

A locally stored, read-only ARI Emonio Viewer recording is available outside the
repository (not committed because it is private operational data). Session
metadata: 2026-12-14 16:19:33–16:21:58 UTC, 144.96 s duration, 5 s recording
interval, 29 records written, all `VALID`, acquisition interval 2 s, transport
Modbus/TCP read-only, register map P3-3.0.79-verified. The 29 records span
16:19:35.7306–16:21:55.7115 UTC.

Descriptive statistics (arithmetic mean / median / range / sample standard
deviation; 29 samples):

| Quantity | A | B | C | Total |
|---|---:|---:|---:|---:|
| U rms (V) | 223.768 / 223.667 (222.798–224.623, sd 0.481) | 222.447 / 222.610 (221.353–223.101, sd 0.500) | 225.376 / 225.324 (224.411–226.222, sd 0.439) | 223.864 / 223.916 (223.129–224.215, sd 0.241) |
| I rms (A) | 8.662 / 8.534 (8.489–8.976, sd 0.198) | 8.983 / 8.865 (8.822–9.257, sd 0.189) | 10.270 / 10.202 (9.966–10.763, sd 0.213) | 27.915 / 27.561 (27.386–28.901, sd 0.573) |
| P (W) | −10.207 / −5.391 (−81.604–17.971, sd 20.682) | −48.783 / −46.618 (−133.616–−16.174, sd 22.409) | +161.589 / +162.625 (82.501–199.273, sd 22.382) | +102.598 / +104.020 (−132.719–195.889, sd 63.271) |
| Q (var) | −1938.096 / −1909.455 (−2014.362–−1894.035, sd 45.900) | −1997.515 / −1973.170 (−2061.005–−1951.504, sd 41.076) | −2308.884 / −2291.300 (−2420.563–−2248.174, sd 47.830) | −6244.495 / −6164.046 (−6467.118–−6128.178, sd 128.882) |
| S (VA) | 1938.227 | 1998.229 | 2314.641 | 6251.096 |
| PF | −0.005 | −0.024 | +0.070 | +0.016 |

Total S equals the arithmetic sum of phase S to within floating-point rounding
(maximum absolute difference `3.66e-4 VA`); this is explicitly the meter's
phase-arithmetic equality, not an independently calculated RMS apparent power.
Quadrants observed: A predominantly Q3, B Q3, C Q4, total Q3/Q4. The recording's
means match the operator's earlier reported averages within rounding
(L1 −10.21 vs −9.94 W; L2 −48.78 vs −48.64 W; L3 +161.59 vs +161.96 W; total
+102.60 vs +103.38 W; Q −6244.50 vs −6239.15 var), so it is consistent with the
same operating regime. The exact screenshot values above were not matched to a
retained record and remain operator reference context.

### 3.3 Confirmed SOFAR live electrical evidence over the retained window

Operational SQLite was opened read-only (`mode=ro`, `PRAGMA query_only=ON`) and
queried only by device/name/time using existing indexes. At extraction time the
retained database contained cycles beginning 2026-12-14 14:28:28 UTC; no earlier
electrical cycles were present despite the 6 h retention setting (the reason for
the missing older cycles was not investigated and is not inferred). The fixed
analysis window used below is **2026-12-14 14:28:28–16:33:59 UTC**:

* ARI: 7,330 completed cycles, all successful; 141 overrun flags.
* Labor: 6,915 completed cycles; 6,914 successful AC blocks and one partial
  failure; 291 overrun flags.
* State observations in the window: ARI 5,355, Labor 3,241; every stored value
  was code `2` (documented grid-connected). State is acquired adaptively and
  not in every cycle; no state transition or EPS/off-grid state was captured.
* Latest fault snapshots: 30 fault words all `0` on both devices (115 ARI / 77
  Labor snapshots in the window). Zero words are not a health claim; the V1.22
  fault map applicability to 01.08/01.36 is unverified.

Key descriptive statistics over the full retained window (mean / median / range /
sample standard deviation; n is shown in the text; see section 9 for full
interpretation):

| Quantity | ARI | Labor |
|---|---|---|
| Inverter total active P (W) | 77.56 / 80.0 / [−250, 330] / 50.53 | −0.85 / 0.0 / [−160, 910] / 27.89 |
| Inverter L1 active P (W) | +28.14 / +30 / [−80, 110] / 17.02 | −8.44 / −10 / [−170, 50] / 7.99 |
| Inverter L2 active P (W) | −13.31 / −10 / [−130, 70] / 18.87 | +2.58 / 0 / [−50, 730] / 23.90 |
| Inverter L3 active P (W) | +60.77 / +60 / [−40, 160] / 20.23 | +6.66 / +10 / [−90, 110] / 7.12 |
| PCC total active P (W) | −0.196 / 0 / [−250, 180] / 38.68 | −0.380 / 0 / [−530, 110] / 12.44 |
| PCC phase currents L1/L2/L3 (A mean) | 7.560 / 7.959 / 7.713 | 6.866 / 6.643 / 6.783 |
| Inverter phase currents L1/L2/L3 (A mean) | 1.092 / 1.195 / 1.420 | 0.641 / 0.638 / 0.638 |
| Inverter AC voltage L1/L2/L3 (V mean) | 225.26 / 222.02 / 224.66 | 227.46 / 228.31 / 229.08 |
| PV1 power (W) | 161.49 / 160 / [130, 190] / 8.36 | 0.0 constant (all 6,914) |
| PV1 voltage (V) | 330.88 / 330.6 / [259.9, 391.8] | 41.30 constant (41.0–41.7) |
| PV2 power (W) | 0 constant | 0 constant |
| Battery power, charge positive (W) | 77.54 / 60 / [−270, 540] / 70.98 | 12.42 / 20 / [−880, 140] / 28.00 |
| Battery voltage (V) | 400.75 / 397.8 / [385.0, 431.6] | 405.97 / 405.6 / [391.7, 420.5] |
| Battery current (A) | 0.200 mean (range −0.71…1.33) | 0.036 mean (range −2.23…0.36) |
| Battery SOC (%) | 32.82 / 33 / [32, 33] | 87.44 / 87 / [87, 88] |
| Battery temperature (°C) | 4 constant | 22.00 / 22 / [22, 26] |
| Internal DC bus `0x06CC` (V) | 671.52 / 671.4 / [657.7, 686.7], n=1248 | 680.73 / 680.8 / [669.4, 692.2], n=626 |
| Inverter total Q `0x0486` (var) | −0.019 / 0 / [−10, 10]; mask supported | −0.006 / 0 / [−20, 0]; mask-unsupported words still observed |
| PCC Q total / phase Q | 0 in every sample; mask unsupported | 0 in every sample; mask unsupported |
| Reported inverter/PCC S total | 0; mask unsupported | 0; mask unsupported |
| Reported total PF `0x04BD` | constant −1.000; unresolved | constant −0.999; unresolved |

The confirmed live evidence therefore shows **materially different operating
conditions** during the retained window: ARI had an active converter/PV1 input
(~161 W at ~331 V) and its battery was charging (~78 W) while the inverter
delivered ~78 W AC; Labor had zero PV/converter input power (PV1 ~41 V, PV2
~100 V, zero current) and only small battery/inverter exchange around 88 % SOC.
Any direct ARI-versus-Labor difference in the retained window is therefore
confounded by excitation, SOC, temperature and battery-state differences.

---

## 4. Measurement boundaries and topology

The following boundaries must remain explicit in every comparison:

| Instrument / register | Documented or observed location | Local evidence status |
|---|---|---|
| SOFAR inverter AC registers `0x0485/048F/049A/04A5` | Inverter AC output per documentation/measurement-source architecture | Read-verified; Labor per-phase P is mask-declared unsupported but words vary |
| SOFAR PCC registers `0x0488/0493/049E/04A9/0492/049D/04A8` | Inverter's PCC register block; source depends on `0x1060` | Read-verified; source provenance not proven |
| SOFAR PCC phase voltage `0x04B0/04B5` etc. | Documented grid/CT block | Mask-unsupported and `0x0000` in every stored sample on both; unavailable |
| CHINT DTSU666 external meter | Dedicated inverter meter RS485 bus; operator-confirmed on both | No local raw meter read exists; passive path only synthetic fixtures |
| Emonio P3 recording | Independent instrument; exact CT point relative to CHINT/inverter/capacitor/converter not established | Locally stored summary evidence; publication-private |
| Capacitor network | Operator-described three-phase delta network; electrical point relative to CTs/inverter/converter not digitally verified | Operator reference only; private local configuration text differs from the operator brief on the capacitor value and is not treated as acquired evidence |
| Converter PV input | SOFAR PV1 registers on ARI; Labor PV registers zero over retained window | Confirmed live ARI, zero Labor |

The v0.8.3 experimental PCC reconstruction explicitly assumes `U_PCC ≈ U_INV`
under documented grid-connected state and same-block evidence; its per-phase S,
PF, N and `|Q|` are unsigned estimates with assumptions, not direct PCC Q or
signed reactive direction. All numbers labelled `|Q|_est` or "estimated PCC S"
in this report are such calculated estimates.

---

## 5. Firmware and protocol comparison

### 5.1 Confirmed digitally acquired firmware inventory

| Field | Register / source | ARI | Labor | Qualification |
|---|---|---|---|---|
| Communication-chip firmware | `0x044F` ×4, `VERSION4` | raw `[12374, 12594, 12336, 12341]` = `V120005` | raw `[12374, 12593, 12851, 13617]` = `V112351` | Read-verified; identical string to master/slave on each device; not proven to be independent ARM identity |
| DSP/master firmware | `0x0453` ×4 | `V120005` | `V112351` | Read-verified |
| DSP/slave firmware | `0x0457` ×4 | `V120005` | `V112351` | Read-verified |
| Hardware version | `0x044D` ×2 ASCII | `V001` | `V001` | Read-verified; semantics limited |
| Modbus protocol version | `0x0044` BCD16 | raw `[310]` = `01.36` | raw `[264]` = `01.08` | Read-verified BCD; compatibility to inspected documents not proven |
| ARM/controller firmware | — | Not separately identifiable; same string anomaly | Same | Unresolved |
| Safety firmware/version | — | Not readable/acquired | Not readable/acquired | Unavailable |
| BMS firmware | `0x900B`; components `0x9018–0x901B` | raw `10033`; `86.1.0.33` | raw `10012`; `86.1.0.12` | Read-verified; encoding/format unresolved |
| Rated power | `0x06ED` | Mask-declared unsupported; not requested | Mask-declared unsupported; not requested | Unavailable digitally; datasheet 10 kW vs 8 kW |
| Model/family | No local identity register proven | HYD 10KTL-3PH | HYD 8KTL-3PH | Operator/model reference |
| Logger/communication board firmware | Not exposed by inverter registers | Locally configured reference only | Locally configured reference only | Not local Modbus evidence |

All three version fields (`0x044F`, `0x0453`, `0x0457`) return the same string
on each device. This is a known anomaly in the stored evidence (also documented
in earlier releases); it does not prove that the three processing domains share
one firmware identity, nor does it identify ARM/safety firmware.

### 5.2 Capability-mask differences (confirmed)

| Mask | Register | ARI raw words / 64-bit value | Labor raw words / 64-bit value | Differing supported addresses |
|---|---|---|---|---|
| Basic configuration | `0x1000` ×4 | `[16895,25598,30,65535]` = `0x41FF63FE001EFFFF` | `[16895,25598,26,65535]` = `0x41FF63FE001AFFFF` | bit 18 → `0x1012` (`InputType_Channel1_Config`) ARI only |
| AC block | `0x0480` ×4 | `0x0000C338670CE17F` (latest stored) | `0x0000C318630C613F` (latest stored) | bits 6,15,26,37 → `0x0486` (inverter Q total), `0x048F/0x049A/0x04A5` (inverter phase active P) ARI only; Labor still returns varying phase P words despite clear bits |
| Battery block | `0x0600` ×4 | `[0,0,3,65535]` = `0x000000000003FFFF` | `[0,0,0,2047]` = `0x00000000000007FF` | bits 11–17 → `0x060B–0x0611` (Battery2 voltage/current/power/temp/SOC/SOH/cycles) ARI only; not acquired |
| Battery configuration | `0x1040` ×4 | `0x0000000407FFFFFF` | `0x0000000407FFFFFF` | None; `0x1060`, `0x1069–0x106B` clear on both; `0x1062` set on both |
| General / system info / remote / energy / internal / BMS / totals | `0x0040`, `0x0440`, `0x1100`, `0x0680`, `0x06C0`, `0x9000`, `0x0640`, `0x9040` | Identical between devices as documented in earlier evidence | Identical | None observed |

The `0x1012` mask difference is a genuinely new configuration-capability
difference found in the stored evidence. V1.22/2021 documents `0x1011–0x1020`
as `InputType_Channel0..15_Config`: `0` unused, `1–127` PV input, `128–255`
battery input, equal nonzero values indicate parallel inputs. Both masks also
declare `0x1011`, `0x1013`, `0x1014` and `0x1029` (`EPS_Control`) supported;
none of these configuration values has been acquired yet. The battery-block
mask difference means ARI declares second-battery fields supported while Labor
does not; this is not proof of an installed second battery.

### 5.3 Manufacturer firmware documentation

* The official **HYD 5-20KTL-3PH Changelog V120005**, dated 2025-04-16
  (5 pages), lists for V120005: battery status/SOC display on LCD; **Feed-in
  priority mode** (PV excess prioritised to grid); SOC automatic calibration
  once every 30 days on by default; battery over-temperature and low-temperature
  protection prompts (IDs 186/187/188/190); Time-of-use and Timing mode
  optimizations; battery upgrade/BTS fixes. It names Chint meter (Only) under
  related compatibility and lists LSW-3 logger 1.10 or above. It does **not**
  mention a change to Unbalanced Support, per-phase compensation or PCC sample
  mode specifically.
* No official release notes for Labor's reported `V112351` / protocol `01.08`
  build were located in the inspected sources. The inspected 2021 G3 PDF and
  V1.22 workbook are protocol documents, not firmware release notes; their
  applicability to 1.08/1.36 and the Austrian profile is unproven.
* Community evidence (secondary only) reports V120005 added a storage mode
  "Feed-in Priority" (ha-solarman issue #673), consistent with the official
  changelog; community reports are not manufacturer validation of control
  algorithms.

Therefore a firmware-dependent control-algorithm difference is **possible and
plausible**, but no inspected document establishes that V120005 versus V112351
changes phase balancing, zero-export regulation, meter interpretation or active
compensation in the observed way.

---

## 6. Digitally acquired configuration comparison (narrative)

### 6.1 Phase regulation and feed-in limitation

* **Unbalanced Support `0x1038`** is read-verified as raw `[1]` on **both**
  devices in the stored 2026-12-11 16:57 UTC snapshot. Both capability masks
  declare `0x1038` supported. The documented 0/1 enum (0 disabled, 1 enabled)
  therefore says enabled on both. No difference exists in the stored register
  value. The operator-reported application FAIL when attempting to enable it at
  ARI remains unexplained and is not proof that it is disabled; equally, raw 1
  does not prove effective per-phase control on either firmware/profile.
  Unequal measured phase powers are not proof of the setting being enabled
  (and are observed on both devices).
* **Parallel Control `0x1035`** raw `[0]` on both, satisfying the newer manual's
  prerequisite "setting only allowed if parallel is disabled". No difference.
* **Feed-in limitation mode `0x1023`** raw `[0]` on both → disabled under both
  the 2021 and V1.22 documents. No anti-backflow/zero-export/feed-in limitation
  mode is enabled on either installation. The 2021/V1.22 mode enum differs
  (2021: 0 off, 1 default anti-backflow, 2 average-power anti-backflow;
  V1.22 row 506 adds 3 "phase power mode" while stating range 0–2); the exact
  mapping of app labels "Three phase limit"/"Feed-in Limit" to register values
  1/2/3 is not established by the documents. Because both raw values are 0,
  this ambiguity cannot explain a difference between the two installations.
* **Anti-reflex/export power limit `0x1024`** raw `[0]` → decoded `0 W`
  (V1.22 scale ×100 W) on both. **Remote power-control flags `0x1105`** raw
  `[0]` on both → active enable bit0 = 0, reactive enable bit1 = 0, reactive
  mode bit2 = 0, SVG bits3–4 = 0 under V1.22; remote active/reactive control is
  not enabled. **Active export/import limits `0x1106/0x1107`** raw `[1000]` →
  `100.0 %` on both, but inactive while bit0 = 0. **Reactive setpoint
  `0x1108`** raw `[0]` → `0.0 %`; **PF setpoint `0x1109`** raw `[100]` →
  `1.00 p.u.` on both, inactive while bit1 = 0.
* **PCC power bias / purchase control**: `0x1069` (`PCCPowerDeviation`, I16
  ×1 W, range −300…300, RW), `0x106A` (`PCCInputPowerControl`, U16 0/1 total
  purchase-limit enable) and `0x106B` (`PCCInputLimitPower`, U16 ×100 W, total
  purchase limit) are documented in V1.22 rows 569–571. Both devices declare
  these bits **unsupported** in the identical battery-configuration mask
  `0x0000000407FFFFFF`; they have **never been read**, so their values are
  `—` (not 0). No PCC correction is applied by this project.

### 6.2 PCC sample mode and CT ratio

* `0x1060` **PCCSampleMode**: ARI raw `[1]` → power meter selected; Labor raw
  `[0]` → not used, confirmed in the 2026-12-12 16:50:41 UTC snapshot with
  operator authorization. The battery-configuration mask declares bit 32
  (`0x1060`) clear on both; the read is a preserved reviewed exception, not a
  mask-supported register. V1.22 row 560 documents `0` not used, `1` power
  meter, `2` CT, `3` ARPC, `4` collector (2021 PDF lists 0–3; its written range
  0–2 is inconsistent and treated cautiously).
* `0x1062` **CT ratio**: raw `[40]` → `40` on both; mask-supported and
  identical. This is an inverter configuration value, not proof of the physical
  CT ratio, phase assignment, wiring or communication health.
* Both installations physically have an operator-confirmed CHINT DTSU666. Mode
  0 at Labor must not be interpreted as "no meter" or as a communication-health
  fault. Conversely, mode 1 at ARI does not prove the meter is communicating or
  that PCC registers are direct meter pass-through values. Laboratory's
  non-zero PCC currents/P values while mode is 0 leave the provenance of its PCC
  registers unresolved.
* No inverter register exposes meter manufacturer, model, address, firmware or
  positive communication status in the inspected protocols. Fault IDs 45
  (`CTDisconnect`) and 105 (`MeterCommFault`) exist in the V1.22 fault map; all
  30 stored fault words are zero in the current window, which is not proof of
  meter health or fault-map applicability.

### 6.3 Energy storage, battery and BMS settings

* Both `0x1110` **Energy Storage Mode** raw `[0]` → documented self-use/self-
  consumption. The mode is identical; Time-of-use/Timed enable `0x1112` and
  schedule selector `0x1111` were not acquired (selector read/write excluded).
* Inverter-held battery configuration (read-verified snapshot):
  * `0x1046` BMS protocol raw `[11]` = BTS 5K on both.
  * `0x1048` charging voltage raw `[0]` = 0.0 V (unset) both.
  * `0x1049` undervoltage protection raw `[0]` = 0.0 V (unset) both.
  * `0x104A` minimum discharge voltage raw `[420]` = 42.0 V both (low-voltage
    profile inconsistent with the ~400 V measured battery DC link; unresolved).
  * `0x104B` max charge current raw `[3500]` = 35.0 A ARI vs raw `[1400]` =
    14.0 A Labor.
  * `0x104C` max discharge current raw `[3500]` = 35.0 A ARI vs `[1400]` =
    14.0 A Labor.
  * `0x104D` Depth of Discharge (on-grid) raw `[80]` = 80 % ARI vs `[90]` =
    90 % Labor; `0x104E` End of Discharge (off-grid) raw `[80]` = 80 % ARI vs
    `[90]` = 90 % Labor.
  * `0x104F` configured capacity raw `[200]` = 200 Ah both; `0x1050` rated
    voltage raw `[4500]` = 450.0 V both; `0x1051` cell type raw `[0]` = 0
    (V1.22 enumerates 0 as lead-acid/custom, which conflicts with the
    operator-confirmed BTS 5K LiFePO4 modules); `0x1052` off-grid recovery
    buffer raw `[5]` = 5 % both. This inverter-held profile is unresolved and
    not used as battery capacity or BMS truth.
* Live BMS-origin diagnostics (2026-12-14 snapshots):
  * `0x0644` battery charge current limit: raw `[266]` = 2.66 A ARI vs raw
    `[1333]` = 13.33 A Labor; `0x0645` discharge limit raw `[1333]` = 13.33 A
    both. Dynamic BMS authority is unverified; these are single-interval
    snapshots, not continuously logged.
  * `0x060A` / `0x9074` cycle count 0 ARI vs 64 Labor. `0x0668` device metadata
    total capacity 33 % vs 87 % at the 15:54 snapshot; live inverter SOC
    32–33 % vs 87–88 %; BMS SOC `0x9012` 38–39 % vs 92–93 % (persistent offset
    differs; not used to decide which is correct).
  * BMS alarm `0x9016` raw `[4096,0]` (bit 28) ARI vs `[0,0]` Labor;
    `0x9014/0x9015` protection words both 0; meanings unresolved.
  * `0x0640` totals mask identical `0x0000038000000FFF`; `0x0667` raw `[0]`
    both; `0x0669` SOH 100 % both; served-pack remaining/full Ah ARI 51.5 /
    103.8 Ah (consistent), Labor 253.3 / 107.9 Ah (remaining > full, unresolved).
  * `EPS_Control 0x1029` is documented (0 off, 1 EPS on no cold start, 2 EPS on
    with cold start) and mask-supported on both. Historical note: it was not
    acquired in that earlier window; the operator reported ARI EPS disabled
    during an earlier isolation experiment. A later 2026-12-14 digital read was
    `[0]`/`[1]`, and **operator LCD photographs dated 2026-12-19 physically
    confirm ARI EPS enabled**; the older disabled reading is historical only
    and fresh digital enum read is pending.
* Datasheet/manual context: HYD 10KTL has two battery inputs (25 A + 25 A max
  per manual V13.2 §4.10) and HYD 5…8KTL has one battery input (25 A max);
  configured current limits 35 A vs 14 A are far above actual observed currents
  (~0.2 A mean ARI, ~0.04 A mean Labor) and do not currently limit the ~80 W
  battery exchange. ARI at 33 % SOC/4 °C was charging ~78 W during the window
  (positive battery power 92.8 % of samples), despite low-temperature protection
  features in V120005 and the 2.66 A charge-limit snapshot; no active fault or
  protection bits were stored.

### 6.4 Reactive-power / grid-profile settings

* Remote reactive/active control flags `0x1105=0` on both; setpoints
  `0x1108=0.0 %`, `0x1109=1.00 p.u.` default and inactive; active export/import
  limits `100 %` default and inactive. `0x110A` active limit speed and `0x110B`
  reactive response time are documented but not acquired.
* No acquired register identifies Q(V), cosφ(P), fixed cosφ/Q grid-support
  curves, reactive-priority or apparent-power-limit settings on these devices.
  The V13.2 menu (`System Information` Inverter Info (5)) documents PF time
  setting and QV time setting, but no applicable Modbus mapping was acquired;
  these cannot be compared from stored evidence.
* Country/grid profile: V1.22 rows 726–727 document `0x2004` `Country_Code`
  (U16 RW) and `0x2005` `Safety_Version` (U16 RW) in the `0x2000–0x2003` core
  mask region; neither mask nor value was acquired. The V13.2 manual §7.4.2
  says the safety parameter sets country and grid code and that country code
  affects grid monitoring; no mapping of code values or TOR Erzeuger profile is
  present in the inspected documents. Country/profile difference is therefore
  **unavailable**, not equal and not ruled out.
* Inverter total Q `0x0486`: ARI mask-supported, stored values −10…+10 var
  (mean −0.019 var); Labor mask-unsupported, stored words include occasional
  −10/−20 var despite the clear mask bit (preserved unresolved exception). PCC
  total Q `0x0489` and all phase Q/PF registers are mask-unsupported zero on
  both; reported total PF `0x04BD` is constant −1.000/−0.999 and unresolved.
  No signed PCC or phase Q is available; the reactive power of the external
  capacitor network (Emonio −6244 var in the local recording) is not visible in
  SOFAR signed-Q registers.

---

## 7. Manufacturer documentation findings

### 7.1 Documents inspected

| Document | Version / date | Relevant locations | Use / caveat |
|---|---|---|---|
| SOFAR G3 Modbus Protocol 2021-10-14_INTERNAL PDF | 2021-10-14 | Basic Configuration (`0x1023/1024`, `0x1035/1038`, `0x1060`), Remote Control (`0x1100–0x1112`), internal/battery areas | Documented candidate; firmware applicability to 01.08/1.36 unproven |
| SOFAR G3 Modbus Protocol English V1.22 only 3PH workbook | V1.22 (published in firmware package 2024) | Sheet 3 Address Description rows cited below; sheet 11 read example; sheet Fault Bit Field Description | Manufacturer workbook; no version-specific validation for both installed builds |
| SOFAR HYD 5–20KTL-3PH User Manual | Issue 13 01/07/2025, English, 129 pages, published 2025-11-13 | §3.5.7 Unbalanced load; §5.4 Smart Meter/CT; §5.10.8 CT interface; §5.11 Feed-in limit function (p. 80/129); §7.3.1–7.3.8 Energy storage modes (pp. 90–95/129); §7.4.2–7.4.5 menus (pp. 96–105/129) | Authoritative family manual; exact app-to-register mapping not always stated |
| SOFAR HYD 5–20KTL-3PH datasheet | V5.1 2023-07-31 and later public datasheets | Electrical specifications | Model ratings/PF range; not control-algorithm proof |
| SOFAR HYD 5–20KTL-3PH Changelog V120005 | 2025-04-16, 5 pages | §2 Version V120005 features/resolved issues/compatibility | Applicable to ARI firmware family; no V112351 release note located |
| CHINT DTSU666/DSSU666 user manuals | ZTY0.464.1002 (2019/2020) and ZTW0.464.0104 V1 (2024-07-05) | §3 accuracy tables 2–4; §4.3 register table | Meter-side accuracy/ratio/scaling; no local physical meter capture |
| Secondary open-source mappings (ha-solarman, sofar-modbus, community YAML) | Public repositories | Cross-checks only | Not manufacturer confirmation; no code copied |

### 7.2 Key documented semantics

**Unbalanced Support (manual V13.2 §7.4.3 item 11, p. 103/129; §3.5.7;
V1.22 row 527; 2021 PDF §Basic Configuration):**

* Register `0x1038` `UnbalancedSupport_Control`, U16, RW, 0 = disable
  (default), 1 = enable; "3-phase 4-wire mode grid unbalanced support control".
* Manual: default disabled. In situations where the customer only wants to
  support local loads or has a zero-export limit across all three phases, when
  used with the supplied three-phase smart meter and enabled, **the per-phase
  output current of the inverter responds independently**.
* Important condition: the phase on the smart meter must correlate with the
  corresponding phase wired to the inverter.
* Newer manual: "(Setting is only allowed if parallel is disabled.)" Older
  manual adds "(After version V120002 it is possible to use this function in
  parallel.)"; EPS mode interaction is also documented. Both stored devices
  have `Parallel_Control 0x1035=0`.
* The documentation describes per-phase output **current** response, not a
  signed active-power target formula; it does not specify whether regulation
  uses the sum of phases, most-exporting phase, or another target, nor a
  readable internal algorithm/mode register beyond `0x1038`.

**Feed-in limitation (manual V13.2 §5.11 p. 80/129 and §7.4.3 item 3 p.
100/129; V1.22 rows 506–507; 2021 PDF):**

* Requires a power measurement device (CT or smart meter, System A/B/C).
* Mode "Disable": function not used.
* Mode "Feed-in Limit": the sum of the feeding-in phases must not exceed the
  set power limitation; phases drawing power from the grid are disregarded.
* Mode "Three phase limit": the sum of feed-in power of all three phases must
  not exceed the set limit; suitable for balancing metering as in Germany;
  current sensors must be correctly assigned to L1/L2/L3.
* If communication with the smart meter is interrupted, the inverter limits
  output power to the set power limit.
* `0x1023` `AntiReflux_Control` U16 RW: 2021 PDF 0 disabled, 1 default
  anti-backflow, 2 average-power anti-backflow; V1.22 row 506 likewise plus 3
  "phase power mode", while stating range 0–2. `0x1024` `AntiReflux_Power`
  U16 ×100 W. The exact correspondence between the three manual/app modes and
  register enum values is not completely specified in the inspected documents.
* `0x1106/1107` active export/import limits are remote-control percentages
  (×0.1 %, 0–1000) and are inactive when `Power_Control 0x1105` bit0 is clear;
  they are not the same setting as `0x1023/0x1024`.
* No documented Modbus register for export-control deadband, meter averaging/
  filtering or inverter regulation delay was found in the inspected sources.
  The self-use battery deadband "ΔP < 100 W" in §7.3.1 is a battery charge/
  discharge rule, not an export-control deadband.

**PCC purchase control and PCC power bias (manual V13.2 §7.4.3 items 12–13 p.
103/129; V1.22 rows 569–571):**

* `0x1069` `PCCPowerDeviation` I16 ×1 W, range −300…300, RW: "PCC acquisition
  power deviation calibration (total power)". Manual example: if target is 0 W
  but the customer's meter shows 100 W feed-in, setting bias −100 W makes PCC
  power reach 0 W.
* `0x106A` `PCCInputPowerControl` U16 0/1: purchase-power-limit enable (total
  power); `0x106B` `PCCInputLimitPower` U16 ×100 W: purchase power limit
  (total power). Manual item 12 describes PCC Buy Control and maximum purchase
  power.
* These are total-power settings, not per-phase registers; values unavailable
  on both devices because masks declare them unsupported and they are not read.

**Self-use energy storage (manual V13.2 §7.3.1 p. 90/129):**

* Self-use charges battery from PV (unless forced charge is triggered); if PV
  ≈ load (ΔP < 100 W) the inverter does not charge/discharge the battery; if PV
  exceeds load, surplus goes to battery, then export if battery full/max charge;
  if PV is insufficient, battery discharges, then grid imports. Priority:
  supply PV → Battery → Grid; consumption Loads → Battery → Grid.
* If export is not allowed, smart meter/CT and "feed-in limit" must be enabled.
* Time-of-use, Timing, Passive, Peak Shaving, Off-grid and Feed-in Priority
  modes are documented in §7.3.2–7.3.8. Passive mode is externally controlled
  via Modbus; feed-in priority is a V120005 change per changelog.
* Battery settings (manual §7.4.3 items 1.1.5–1.1.9): max charge/discharge
  current, on-grid DOD (standard 80 %, BTS 5K/RBS5000 max 90 %), off-grid EOD,
  EPS safety buffer (standard 5 %, ≤ EOD), forced charge. The manual's battery
  parameter profile is for the inverter-held configuration; BMS-origin data are
  separate.

**Meter/CT installation (manual V13.2 §5.4 pp. 64–67/129 and §5.10.8 pp.
69–71/129):**

* Three measurement systems: A direct CTs (3000:1 standard CT kit, secondary
  <100 mA); B smart meter + CTs (200 A/5 A default, CT accuracy class 1, load
  rating 1, arrows point to grid); C directly connected smart meter (default).
* The supplied smart meter is preconfigured Modbus address 1, baud 9600,
  **current ratio 40:1**; CHINT DTSU666 is named in the manual and V120005
  compatibility note. The manual's meter sign description says meter displays
  positive when power is output to grid and negative when purchased.
* CT calibration function corrects direction and phase assignment for CTs
  directly connected to the inverter; it requires battery+grid connection and
  load preferably off. No Modbus register/algorithm details for CT phase
  compensation are published in the inspected sources.
* The manual does not give CT phase displacement, meter phase-angle accuracy,
  low-power-factor accuracy at PF ≈ 0 or internal inverter compensation
  algorithms. CHINT accuracy tables specify active/reactive error classes only
  at standard power-factor test points (e.g. PF 1, 0.5L, 0.8C); they do not
  specify accuracy at the near-zero PF (`≈0.016`) observed here. CHINT manual
  also documents secondary-side register values and separate CT/PT ratio
  registers (`0x0006`/`0x0007`), wiring mode `0x0003` (0 = 3P4W, 1 = 3P3W),
  and PF sign (positive inductive, negative capacitive).

**Firmware/protocol:** The inspected 2021 PDF and V1.22 workbook both document
the same core `0x048x` AC/PCC block, but `0x1069–0x106B` appear only in V1.22
(2021 PDF leaves them blank), and V1.22 adds phase-power mode 3 and SVG bits
3–4 to `0x1105`; AC/basic/battery masks differ between the two devices as
listed above. This confirms that equal addresses should not be treated as
automatically identical across protocol 01.08 and 01.36 without checking the
specific document row and local words.

---

## 8. Comparative register matrix

Legend:

* **Acq** = confirmed acquired raw words/decoded values in stored SQLite evidence.
* **Live** = confirmed stored live measurement summary (not a setting).
* **Doc-not-acq** = documented but not acquired; `—` is missing evidence, never 0.
* **Mask-unsup** = published response mask declares address unsupported; never
  requested unless explicitly noted (the `0x1060` reviewed exception is marked).
* **Unresolved** = semantics, applicability or mask contradiction unresolved.

Static-setting snapshots: `0x1023/1024/1035/1038/1105–1109/1110` acquired
2026-12-11 16:57 UTC (bounded_research candidate3); `0x1060/1062` acquired
2026-12-12 16:50 UTC (candidate5); metadata/firmware acquired repeatedly on
2026-12-14 (identical across snapshots); diagnostics/BMS on 2026-12-14.

### 8.1 Firmware, identity and capabilities

| Parameter | Register | ARI raw | ARI decoded | Labor raw | Labor decoded | Qualification | Difference | Research relevance |
|---|---|---|---|---|---|---|---|---|
| Protocol version | `0x0044` | `[310]` | `01.36` | `[264]` | `01.08` | Acq; BCD | Confirmed | Firmware/protocol generation |
| Hardware version | `0x044D` ×2 | `[22064,12337]` | `V001` | `[22064,12337]` | `V001` | Acq; ASCII | Identical | Hardware identity not distinguishing |
| Communication chip firmware | `0x044F` ×4 | `[12374,12594,12336,12341]` | `V120005` | `[12374,12593,12851,13617]` | `V112351` | Acq; identity anomaly | Confirmed | Firmware difference |
| DSP master firmware | `0x0453` ×4 | same | `V120005` | same | `V112351` | Acq; identity anomaly | Confirmed | Firmware difference |
| DSP slave firmware | `0x0457` ×4 | same | `V120005` | same | `V112351` | Acq; identity anomaly | Confirmed | Firmware difference |
| ARM/safety firmware | — | — | — | — | — | Unresolved/unavailable | Unknown | Not readable in acquired map |
| Model rated power | `0x06ED` | — | — | — | — | Mask-unsup both; not requested | Operator 10 vs 8 kW | Model/rater difference |
| AC capability mask | `0x0480` ×4 | `[0,49976,26380,57727]` | `0x0000C338670CE17F` (latest) | `[0,49944,25356,24895]` | `0x0000C318630C613F` (latest) | Acq; static per device | ARI extra Q total + 3 phase active P bits | Reporting/capability difference |
| Basic config mask | `0x1000` ×4 | `[16895,25598,30,65535]` | `0x41FF63FE001EFFFF` | `[16895,25598,26,65535]` | `0x41FF63FE001AFFFF` | Acq | ARI extra `0x1012` support | Input-channel capability difference |
| Battery block mask | `0x0600` ×4 | `[0,0,3,65535]` | `0x000000000003FFFF` | `[0,0,0,2047]` | `0x00000000000007FF` | Acq | ARI extra `0x060B–0x0611` (Battery2) support | Multi-battery fields, not installed-module proof |
| Config battery mask | `0x1040` ×4 | `[0,4,2047,65535]` | `0x0000000407FFFFFF` | same | same | Acq | Identical; `0x1060/1069/106A/106B` clear | Mask/behaviour contradictions |
| BMS/system/remote/internal/energy/totals masks | multiple | — | identical | — | identical | Acq | No difference observed | Capability baseline |
| BMS version | `0x900B`; `0x9018–0x901B` | `[10033]`; `[86,1,0,33]` | raw / `86.1.0.33` | `[10012]`; `[86,1,0,12]` | raw / `86.1.0.12` | Acq; format unresolved | Confirmed | Battery firmware difference |
| BMS manufacturer/layout | `0x9007`; `0x900D` | ASCII `BTS 5K`; `[513]` | BTS 5K; `0x0201` | same | same | Acq | Identical | Same module family/layout |
| Pack cycle count | `0x060A`; `0x9074` | `[0]`; `[0]` | 0; 0 | `[64]`; `[64]` | 64; 64 | Acq | Confirmed | Battery age/history difference |
| BMS alarm words | `0x9016` ×2 | `[4096,0]` | bit 28 set | `[0,0]` | 0 | Acq; bit meanings unresolved | Confirmed | Meaning unresolved; not proof of fault |
| BMS protections | `0x9014/0x9015` | `[0]`/`[0]` | 0 | `[0]`/`[0]` | 0 | Acq; meanings unresolved | Identical zero | Not alarm-free proof |
| BMS realtime capacity | `0x900E` | `[38]` | raw 38 (unit unresolved) | `[921]` | raw 921 (unit unresolved) | Acq; unit inconsistent | Confirmed | Firmware/scale anomaly |
| BMS voltage/current/temp | `0x900F`, `0x9010`, `0x9011` | `[531]`, varies (latest `[65534]`), `[40]` | 53.1 V, −0.2 A, 4.0 °C | `[525]`, varies (latest `[65476]`), `[22]` | 52.5 V, −6.0 A, 2.2 °C | Acq; scale/sign/scope unresolved | Confirmed raw; interpretation unresolved | Independent BMS source |
| BMS SOC/SOH | `0x9012/0x9013` | 38–39 / 100 | 38–39 % / 100 % | 92–93 / 100 | 92–93 % / 100 % | Acq | Offsets vs inverter SOC | Battery state difference |

### 8.2 Regulation, feed-in, PCC, reactive and meter settings

| Parameter | Register | ARI raw | ARI decoded | Labor raw | Labor decoded | Qualification | Difference | Research relevance |
|---|---|---|---|---|---|---|---|---|
| Unbalanced Support | `0x1038` | `[1]` | enabled (0/1 enum) | `[1]` | enabled | Acq; mask-supported; effective behaviour unproven | No stored difference | Primary hypothesis; no configuration difference found |
| Parallel Control | `0x1035` | `[0]` | disabled | `[0]` | disabled | Acq | Identical | Unbalanced Support prerequisite satisfied on both |
| Feed-in limitation mode | `0x1023` | `[0]` | disabled | `[0]` | disabled | Acq; mode enum revision-dependent | No stored difference | Zero-export/per-phase limit not enabled on either |
| Anti-reflux/export power limit | `0x1024` | `[0]` | 0 W (×100 W) | `[0]` | 0 W | Acq; mapping to app label unverified | Identical | Limit set to zero raw while disabled |
| Power control flags | `0x1105` | `[0]` | bits all 0 (remote inactive) | `[0]` | bits all 0 | Acq | Identical | Remote active/reactive control inactive on both |
| Active export limit | `0x1106` | `[1000]` | 100.0 % | `[1000]` | 100.0 % | Acq; inactive while bit0=0 | Identical | Not active |
| Active import limit | `0x1107` | `[1000]` | 100.0 % | `[1000]` | 100.0 % | Acq; inactive while bit0=0 | Identical | Not active |
| Reactive power setpoint | `0x1108` | `[0]` | 0.0 % | `[0]` | 0.0 % | Acq; inactive while bit1=0 | Identical | Reactive control default/inactive |
| PF setpoint | `0x1109` | `[100]` | 1.00 p.u. | `[100]` | 1.00 p.u. | Acq; inactive while bit1=0 | Identical | Reactive/PF control default/inactive |
| Active limit speed / reactive response | `0x110A/110B` | — | — | — | — | Doc-not-acq; mask-supported | Unknown | Linked to inactive remote control |
| PCC power bias | `0x1069` | — | — | — | — | Doc-not-acq; mask-unsup both | Unknown | Could shift total PCC target by ±300 W; high-value missing evidence |
| PCC purchase control enable/limit | `0x106A/106B` | — | — | — | — | Doc-not-acq; mask-unsup both | Unknown | Total purchase-power target; missing |
| PCC sample mode | `0x1060` | `[1]` | power meter | `[0]` | not used | Acq via reviewed mask exception 2026-12-12 | Confirmed | Source provenance / regulation path hypothesis |
| CT ratio | `0x1062` | `[40]` | 40 | `[40]` | 40 | Acq; mask-supported | Identical | Configured ratio, not physical CT proof |
| EPS Control | `0x1029` | — | — | — | — | Doc-not-acq; mask-supported both | Unknown | EPS mode could affect grid/compensation |
| Input channel types | `0x1011–0x1014` | — | — | — | — | Doc-not-acq; mask-supported except `0x1012` ARI-only | Unknown; capability difference at `0x1012` | PV/battery channel configuration could affect routing/limits |
| Country code / safety version | `0x2004/0x2005` | — | — | — | — | Doc-not-acq; core mask not acquired | Unknown | Grid-profile/reactive-response hypothesis |
| Q(V)/PF settings | menu documented; register mapping not acquired | — | — | — | — | Unavailable | Unknown | Grid-support/reactive response |
| CHINT meter configuration | CHINT `0x0003/0x0006/0x0007` | — | — | — | — | No physical meter capture; passive path only | Unknown | CT/PT ratio, wiring mode and phase validation |
| Inverter total Q | `0x0486` | range `[−10…10]` var | mean −0.019 var | mask-unsup; occasional −10/−20 var words | mean −0.006 var | Acq live; Labor mask contradiction | Signed Q unavailable for PCC/phase; ARI only total near zero | Inverter reactive/output relation unresolved |
| PCC/phase Q and PF registers | `0x0489/0490/0491/0494/0495/049B/049C/049F/04A0/04A6/04A7/04AA/04AB` | `0x0000` | 0 (mask unsupported) | `0x0000` | 0 (mask unsupported) | Acq live; unavailable as signed measurement | No difference; unavailable | Cannot compare PCC/phase signed Q or PF |
| Reported total PF | `0x04BD` | `[64536]` | −1.000 | `[64537]` | −0.999 | Acq; constant, unresolved | Constant difference | Not used as measurement |
| Reported inverter/PCC S total | `0x0487/0x048A` | `0x0000` | 0 (mask unsupported) | `0x0000` | 0 (mask unsupported) | Acq; unavailable | Unavailable | Apparent power must be calculated/estimated separately |

### 8.3 Energy storage / battery configuration and live conditions

| Parameter | Register / source | ARI raw | ARI decoded | Labor raw | Labor decoded | Qualification | Difference | Research relevance |
|---|---|---|---|---|---|---|---|---|
| Energy storage mode | `0x1110` | `[0]` | self-use/self-consumption | `[0]` | self-use/self-consumption | Acq; mode semantics common 0 | Identical | Storage mode not different |
| Timed charge/discharge enable | `0x1112` | — | — | — | — | Doc-not-acq; selector `0x1111` excluded | Unknown | Schedule not active evidence |
| BMS communication protocol | `0x1046` | `[11]` | BTS 5K | `[11]` | BTS 5K | Acq; mask-supported | Identical | Same BMS protocol selection |
| Max charge current config | `0x104B` | `[3500]` | 35.0 A | `[1400]` | 14.0 A | Acq; inverter-held config | Confirmed | Model/config difference; current actual far below |
| Max discharge current config | `0x104C` | `[3500]` | 35.0 A | `[1400]` | 14.0 A | Acq | Confirmed | Model/config difference |
| DOD on-grid / EOD off-grid | `0x104D/104E` | `[80]/[80]` | 80 %/80 % | `[90]/[90]` | 90 %/90 % | Acq | Confirmed | Both SOCs far above discharge cut-off |
| Charging voltage / undervoltage | `0x1048/1049` | `[0]/[0]` | 0.0 V/0.0 V | `[0]/[0]` | 0.0 V/0.0 V | Acq; unset profile | Identical | Not a limit proof |
| Min discharge voltage | `0x104A` | `[420]` | 42.0 V | `[420]` | 42.0 V | Acq; profile contradicts tower | Identical | Inverter-held profile unreliable |
| Configured capacity / rated voltage | `0x104F/1050` | `[200]/[4500]` | 200 Ah/450.0 V | same | 200 Ah/450.0 V | Acq; contradicts 2×BTS5K | Identical | Not used for energy |
| Cell type / EPS buffer | `0x1051/1052` | `[0]/[5]` | 0 (V1.22 lead-acid/custom)/5 % | same | same | Acq; profile unresolved | Identical | Identity/profile inconsistency |
| Pack charge/discharge current limits | `0x0644/0645` | `[266]/[1333]` | 2.66 A/13.33 A | `[1333]/[1333]` | 13.33 A/13.33 A | Acq diagnostic snapshot; dynamic authority unverified | Charge limit differs | Possible restriction but > observed current |
| Battery totals / served pack | `0x0667`, `0x0668`, `0x0669`; `0x9072–0x9074` | `[0]`, SOC total 33 %, SOH 100; 51.5/103.8 Ah, cycles 0 | raw 0; 33 %; 100 %; consistent pack | `[0]`, SOC total 87 %, SOH 100; 253.3/107.9 Ah, cycles 64 | raw 0; 87 %; 100 %; remaining>full unresolved | Acq | SOC/cycles differ | Operating-state difference |
| Battery live U/I/P/SOC/SOH/T | `0x0604–0x0609` | mean 400.75 V, 0.20 A, +77.54 W, 32.82 %, 100 %, 4 °C | ranges as section 3 | mean 405.97 V, 0.036 A, +12.42 W, 87.44 %, 100 %, 22 °C | ranges as section 3 | Live aggregate | Charge power/SOC/temp differ | Strong operating-condition confound |
| PV1/PV2 live input | `0x0584–0x0589` | PV1 mean 161.49 W, 330.88 V, 0.499 A; PV2 0 | converter active | PV1 0 W, 41.30 V; PV2 0 W, ~99.9 V | no converter/PV power | Live aggregate | Confirmed excitation difference | Prevents direct causal comparison in retained window |
| Internal DC bus | `0x06CC` | mean 671.52 V, n=1248 | provisional | mean 680.73 V, n=626 | provisional | Live; semantics provisional | Present difference ~9 V | Operating-point difference; not control proof |
| Operating state | `0x0404` | code `[2]` in all stored | grid-connected | code `[2]` in all stored | grid-connected | Acq; provisional | Identical state captured | No EPS/off-grid state captured |

---

## 9. Stored electrical evidence analysis

### 9.1 Method and limitations

* Source: operational SQLite opened read-only with `mode=ro` and
  `PRAGMA query_only=ON`; bounded per-device/per-name queries using the
  `measurements_history` index and exact UTC bounds. No VACUUM, schema change,
  deletion, service operation or configuration change.
* Completed-cycle measurement rows were grouped by `cycle_id`; sequential
  blocks within one cycle are **not simultaneous** (AC, PV and battery requests
  are serialized ~0.1–0.4 s apart). Descriptive correlations are included only
  as exploratory same-cycle associations, not causal or control-loop evidence.
* Quantization: active power registers 10 W increments; current 0.01 A;
  voltage 0.1 V; battery power 10 W. Many PCC phase values are 0/±10/±20 W, so
  sign fractions and correlations are strongly quantized.
* Labor per-phase active power registers are mask-unsupported but stored; all
  Labor per-phase P statistics are diagnostic/unqualified as documented in
  `capability-mask-semantics.md` and are never promoted to calculation/energy
  eligibility here.
* The retained window is limited to 2026-12-14 14:28:28–16:33:59 UTC; older
  electrical history was not present. Auxiliary configuration snapshots from
  2026-12-11/12 are older than the electrical window and are not assumed to
  prove a setting did not change since.

### 9.2 Phase power, imbalance and PCC target

| Descriptor | ARI | Labor |
|---|---|---|
| Inverter phase sum mean / median (W) | 75.60 / 80.0 | 0.80 / 0.0 |
| Inverter reported total − phase sum mean / range (W) | +1.96 / [−20, +20], median 0 | −1.65 / [−20, +20], median 0 |
| Inverter phase max−min range mean / median (W) | 74.49 / 70.0 | 22.09 / 20.0 (spikes inflate; p95 60) |
| Inverter phase mean absolute deviation mean (W) | 26.84 | 8.53 |
| Inverter mixed-sign cycles | 4,503 / 7,330 = 61.4 % | 3,061 / 6,914 = 44.3 % |
| Inverter phase negative / zero / positive sample counts | L1 172/443/6715; L2 4554/2200/576; L3 24/46/7260 | L1 4568/2324/22; L2 2661/3241/1012; L3 27/2905/3982 |
| PCC phase sum vs reported total | Exactly equal in every cycle (max difference 0) | Exactly equal in every cycle (max difference 0) |
| PCC phase max−min range mean / median (W) | 6.52 / 10.0 | 1.62 / 0.0 (p95 10; rare spikes) |
| PCC mixed-sign cycles | 11 / 7,330 = 0.15 % | 7 / 6,914 = 0.10 % |
| PCC total mean / median / range (W) | −0.196 / 0.0 / [−250, 180] | −0.380 / 0.0 / [−530, 110] |
| PCC total \|P\| ≤ 10 W / ≤ 20 W / ≤ 50 W | 50.5 % / 63.5 % / 89.2 % | 95.9 % / 98.5 % / 99.5 % |
| PCC total zero / negative / positive fraction | 31.3 % / 30.8 % / 37.9 % | 85.2 % / 8.4 % / 6.3 % |

Interpretation:

* **ARI inverter phase powers are strongly unequal** with persistent negative L2
  (62.1 % of samples negative; 30.0 % zero) and predominantly positive L1/L3.
  Mixed-sign cycles are the majority. This is real stored evidence of
  unbalanced phase output under the active converter/battery condition. It does
  **not** identify whether Unbalanced Support caused it, because the same
  register is 1 on both devices and unequal phase output is also documented for
  normal operation; it is an observed control result, not a setting proof.
* **ARI PCC total active power remains near zero** (median 0 W; |P|≤20 W in
  63.5 %), while individual PCC phase registers are mostly within one or two
  10 W quanta and equal the total exactly because they are the same block's
  derived values. This is consistent with total-level cancellation of the
  converter/battery/inverter active exchange near a zero target; no signed
  per-phase compensation target can be read from the available PCC Q/PF
  registers. The PCC total has occasional 100–250 W swings; without faster
  synchronized reference and meter-boundary proof these cannot be attributed to
  a specific control loop.
* **Labor inverter total active power is near zero** (−0.85 W mean, median 0)
  with phase powers oscillating around small quantization increments and no
  active PV/converter input. Its PCC total is zero in 85.2 % of samples and
  within ±10 W in 95.9 %, while its PCC currents remain large (~6.7–6.9 A),
  consistent with a predominantly non-active/capacitive current at that point
  and no comparable active-power compensation task. This state cannot be used
  to infer Labor's compensation behaviour under converter excitation.
* **Battery/DC energy relation at ARI:** mean PV1 161.49 W, inverter AC 77.56 W,
  battery 77.54 W (charge positive). PV ≈ inverter AC + battery to within
  ~6.4 W of cycle-mean closure (sequential 0.1–0.4 s blocks; includes
  conversion losses/measurement error). The operator's caution is respected:
  this is not proof of extra generation; it is consistent with converter DC
  input supplying both AC output and battery charging. The screenshot example
  (+160 PV, +110 inverter, +30 battery, +20 PCC) has the same qualitative
  ordering but its exact data are not in the retained window.
* **Labor battery** has small positive mean +12.4 W with zero PV and near-zero
  PCC/inverter power; quantization/offset/measurement-scope causes are
  unresolved. It is not evidence of converter input power.

### 9.3 Estimated PCC apparent/nonactive quantities (unsigned only)

Using the accepted v0.8.3 experimental estimate `S_est = U_INV_phase ×
I_PCC_phase` and `|Q|_est ≈ √(S_est² − P_PCC²)` from the same AC block (grid
state code 2 within freshness; unsigned magnitude; **not** signed Q and no
signed Q derived):

| Quantity | ARI (7,330 cycles) | Labor (6,914 cycles) |
|---|---:|---:|
| Estimated phase S (VA) mean / median / range | 1734.38 / 1735.39 / [1581.2, 1895.7] | 1544.16 / 1551.42 / [1403.7, 1739.6] |
| Estimated phase-sum S (VA) mean / median / range | 5203.14 / 5199.94 / [5002.6, 5425.7] | 4632.48 / 4653.39 / [4423.2, 4843.3] |
| Estimated phase-sum `|Q|_est` (var) mean / median | 5202.98 / 5199.76 | 4632.45 / 4653.38 |
| Phase `|Q|_est` max−min mean (var) | 71.82 | 46.63 |

This is an explicit calculation from inverter voltage and PCC current under the
assumption `U_PCC ≈ U_INV`; it is not a measurement of signed PCC reactive
power and is not used to derive a quadrant/vector.

### 9.4 Exploratory time-aligned correlations (not causality)

Same-cycle (sequential-block) Pearson correlations, n = 7,330 ARI / 6,914 Labor
except where noted:

| Pair | ARI r | Labor r | Caveat |
|---|---:|---:|---|
| Inverter total vs phase sum | +0.991 | +0.972 | Same block, arithmetic identity |
| PCC total vs inverter total | +0.158 | +0.098 | Sequential blocks, quantization, control dynamics |
| PV1 power vs battery power | −0.008 | undefined (PV constant 0) | ARI PV only 130–190 W quantized changes |
| PV1 power vs inverter total | +0.001 | undefined | Same |
| Battery power vs inverter total | +0.305 | −0.417 | Sequential blocks, control response, quantization |
| DC bus vs PV power | +0.009 (n=1248) | undefined (PV constant) | 5 s adaptive DC-bus subset |
| PCC L1 vs L2 active P | +0.872 | +0.475 | Quantized, shared total regulation |
| Inverter L1 vs L2 active P | +0.634 | −0.036 | Labor per-phase P diagnostic only |

No closed-loop bandwidth, response time or causal direction is inferred. The
1 s cadence (with 0.1–0.4 s sequential block offsets), 10 W quantization and
different excitation conditions are insufficient for loop identification.

### 9.5 Emonio local recording versus SOFAR in the overlap window

Nearest-SOFAR AC sample to each of the 29 Emonio records (offsets mean
+0.047 s, median +0.066 s, range −0.637…+0.750 s; not simultaneous; Emonio
5 s recording of 2 s acquisition):

| Quantity (mean over 29 records) | Emonio local recording | ARI SOFAR aligned | Labor SOFAR aligned |
|---|---:|---:|---:|
| Total active P (W) | +102.6 | PCC −14.1; inverter +65.5 | PCC 0.0; inverter −9.0 |
| Total Q (var) | −6244.5 | inverter register 0 (PCC unavailable) | inverter register 0 (PCC unavailable) |
| PV1 power (W) | — | 169.0 | 0.0 |
| Battery power (W, charge +) | — | 74.8 | 18.3 |
| Battery SOC (%) | — | 33 | 88 |
| Phase P A/L1, B/L2, C/L3 (W) | −10.2 / −48.8 / +161.6 | PCC −4.8 / −3.8 / −5.5; inverter +23.4 / −26.2 / +66.9 | PCC 0 / 0 / 0; inverter −4.5 / −6.2 / +6.9 |
| Phase current A/L1, B/L2, C/L3 (A) | 8.662 / 8.983 / 10.270 | PCC 7.513 / 7.841 / 7.804 | PCC 6.874 / 6.723 / 6.785 |
| Reported total S / phase-sum S (VA) | 6251.1 (meter total S, equals phase arithmetic sum) | `S_est` 5180.9 (calculated estimate) | not compared |
| Estimated `|Q|` phase sum (var) | — | 5180.7 (unsigned estimate) | — |

Observed differences in this overlap:

* SOFAR ARI estimated phase-sum S is **~1.21× lower** than the Emonio total S
  (5181 vs 6251 VA); SOFAR PCC current sum (~23.16 A) vs Emonio phase current
  sum (27.92 A) has the same ~1.21 ratio. The per-phase current ratios are
  1.153 (L1/A), 1.146 (L2/B), 1.316 (L3/C) — **not uniform across phases**.
* Emonio active P is strongly phase-unbalanced (−10, −49, +162 W) while SOFAR
  ARI PCC phase P is near zero in all three phases and its inverter phase P is
  unbalanced in a different pattern (+23, −26, +67 W). The total Emonio P
  differs from SOFAR PCC total by ~116.7 W (mean), equivalent to a ~1.07°
  phase-angle difference if the entire difference were a phase error at
  −6244 var; phase-wise equivalent angles are 0.16° (A), 1.29° (B), 4.15° (C)
  at the respective Emonio Q. These equivalent angles are **hypothesis
  scale checks, not measured phase errors**; different measurement boundaries,
  CT scaling, phase-angle error, load/converter current paths and RMS algorithms
  all remain possible.
* Pearson correlation between Emonio total P and SOFAR ARI PCC total P is only
  +0.464 over 29 non-simultaneous samples; Emonio total P vs SOFAR inverter
  total is +0.045; no signed Q correlation is possible because SOFAR inverter Q
  is constant 0 in the interval. These low correlations are descriptive only.

---

## 10. Phase-compensation analysis

### 10.1 What is established

1. **Both inverters implement (or at least report) an enabled Unbalanced
   Support register (`0x1038=1`)** under the same documented 0/1 semantics; no
   stored raw difference exists. Both have Parallel Control disabled (`0x1035=0`).
2. **Neither has feed-in limitation / anti-backflow enabled (`0x1023=0`,
   `0x1024=0`)**. Thus the stored evidence does not support a difference in
   configured zero-export or total-versus-per-phase feed-in limit mode.
3. **ARI exhibits independent, strongly unequal inverter phase active powers**
   with persistent negative L2 under active converter/battery conditions; PCC
   total remains near zero. This is consistent with active per-phase behavior
   and total PCC cancellation at ARI, but unequal phase powers alone do not
   prove the Unbalanced Support setting is the cause.
4. **Labor's retained data has no converter excitation** (PV1/PV2 power zero,
   inverter total near zero, battery ~88 % SOC, grid-connected state 2), while
   PCC currents are large (~6.8 A) and PCC total is near zero. It therefore
   cannot demonstrate how Labor's inverter compensates a converter under matched
   conditions.
5. **Manual documentation links Unbalanced Support to the supplied three-phase
   smart meter** and phase correlation. ARI has `0x1060=1` (meter selected);
   Labor has `0x1060=0` (not used). This makes effective per-phase support on
   Labor questionable despite `0x1038=1`, because the documented prerequisite
   (meter selected/phase-correct) is not evidenced at Labor. Conversely, mode 0
   does not prove meter absence or prove that all per-phase functions are
   disabled; its exact firmware behaviour is unresolved.
6. **Total versus per-phase PCC target logic cannot be read directly**: the PCC
   target/bias registers (`0x1069`, `0x106A/B`) and any internal compensation
   algorithm are unavailable; no register documents a "compensate most exporting
   phase" vs "compensate phase sum" choice. Feed-in limitation register `0x1023`
   has phase-power mode 3 in V1.22 but is 0 on both.

### 10.2 Phase-angle sensitivity calculation

For small phase deviations, `|ΔP| ≈ |Q| × |Δφ|`. At Emonio's observed total
Q ≈ −6244 var (mean of local recording; operator values −6239…−6442):

| Phase-angle deviation | Approximate active-power deviation |
|---:|---:|
| 0.1° | 10.9 W |
| 0.25° | 27.2 W |
| 0.5° | 54.5 W |
| 1.0° | 108.9 W |
| 2.0° | 217.8 W |

This matches the task's sensitivity table and shows why an active-power
difference of ~100 W can coexist with <1° of effective phase disagreement at
6.2 kvar, and why low-power-factor accuracy/CT phase displacement is a
first-order issue here. The CHINT accuracy tables inspected do not specify
phase-angle error or active error at PF ≈ 0.016; they specify active percentage
error limits at PF 1 and 0.5L/0.8C (and reactive limits), so extrapolation to
the observed near-zero PF is not supported by documentation. No numerical
correction factor is applied to any stored or displayed value.

---

## 11. Meter and CT considerations

* Both installations are operator-confirmed to use CHINT DTSU666 meters; SOFAR
  exposes no meter identity/status registers. `0x1062=40` on both matches the
  manual's preconfigured smart-meter current ratio 40:1, but is only an inverter
  setting, not proof of the physical CT ratio, CT class, phase assignment,
  CT/PT ratio registers, wiring mode or meter firmware.
* Manual V13.2 §5.4 documents System C (direct smart meter) as default, System B
  meter+CTs (200 A/5 A default, accuracy class/load rating 1, CTs point to
  grid), and System A direct CTs (3000:1 standard, <100 mA secondary). It states
  smart meter default current ratio 40:1 and that CT calibration corrects
  direction/phase assignment. The inspected documents do not specify CT phase
  displacement versus current/load, nor inverter internal compensation/filter
  algorithms.
* The local Emonio recording at ARI shows ~1.15–1.32× larger phase currents and
  ~1.21× larger phase-sum S than SOFAR's estimated PCC quantities, with a
  non-uniform L3/C discrepancy; this is direct evidence that the instruments
  cannot be assumed to measure identical current paths/scaling. Possible
  explanations include different CT/measurement boundaries, actual CT ratio/PT
  wiring differences, phase-angle/CT burden differences, meter RMS/algorithm
  differences, and mode-0 Labor source provenance. None is confirmed.
* CHINT meter registers for wiring mode `0x0003`, CT ratio `0x0006`, PT ratio
  `0x0007`, firmware `0x0000`, currents/powers/Q/PF are documented in
  `registers/chint_dtsu666_research.toml`; no physical meter-side capture
  exists in this project (all shipped meter evidence is synthetic). The
  receive-only passive tap procedure in `docs/chint-physical-integration.md`
  requires a hardware-isolated listen-only interface, exclusive bus ownership
  and separate operator authorization; no second active master may be added.
* Fault bits `CTDisconnect` (ID45) and `MeterCommFault` (ID105) are documented
  in V1.22; all 30 stored fault words are zero. This neither proves meter health
  nor excludes a wiring/phase/calibration issue; the V1.22 map is not validated
  for 01.08/01.36.

---

## 12. Ranked hypotheses

Confidence is a research judgement based on stored evidence, not a statistical
probability. Hypotheses are ranked by plausible relationship to the observed
behaviour and strength of evidence, **not** merely because a setting differs.

### Rank 1 — Different actual electrical excitation / topology / measurement boundaries

* **Supporting evidence:** Retained window shows ARI converter/PV1 ~161 W at
  ~331 V, battery charging ~78 W, inverter AC ~78 W; Labor PV0 W, inverter
  ~−0.85 W, battery SOC 87–88 %, no converter active. Local Emonio currents/S
  differ from SOFAR ARI PCC estimates by ~1.21× overall and 1.15/1.15/1.32× per
  phase. Operator topology/boundaries are partly unverified.
* **Contradicting evidence:** Operator reports earlier "comparable" experiments
  and a consistent ARI pattern; current retained data cannot rule out that a
  matched experiment was performed outside retention.
* **Missing evidence:** Synchronized matched converter/capacitor runs on both
  installations; documented CT/measurement point and phase mapping for Emonio,
  CHINT and inverter; passive CHINT capture; topology confirmation.
* **Current confidence:** High that retained-window differences are confounded
  by this; medium that it fully explains the operator's earlier comparative
  observation.
* **Practical verification:** Run the section 16 matched steady-state matrix
  (converter off/capacitor only/converter active) on both installations with
  synchronized Emonio + SOFAR + optional passive CHINT capture, documenting
  boundaries before comparing.

### Rank 2 — PCC sample-mode difference (`0x1060`: ARI 1 meter vs Labor 0 not used)

* **Supporting evidence:** Only confirmed regulatory/measurement-source setting
  difference among the high-priority settings; manual explicitly links
  Unbalanced Support and feed-in limitation to the supplied three-phase smart
  meter/meter phase correlation; ARI mode1 selects meter, Labor mode0 does not;
  Labor PCC registers are still nonzero (~6.8 A) despite mode0, so provenance is
  unresolved and could affect regulation source/filtering.
* **Contradicting evidence:** Mode0 does not mean physical meter absence; both
  physically have CHINT; Labor still reports plausible PCC currents and near-zero
  P; `0x1060` mask bit clear on both and only one observation (2026-12-12);
  no evidence of meter communication fault.
* **Missing evidence:** Whether mode0 actually disables meter sampling on this
  firmware; re-read/confirmation of current value; controlled A/B with explicit
  authorization; meter-side evidence; whether Labor's PCC words come from an
  internal estimate/CT or cached meter data.
* **Current confidence:** Medium-high that it is a real configuration difference
  with plausible control relevance; low-medium that it is the sole cause.
* **Practical verification:** Document both `0x1060` values; under separate
  operator authorization and backup, compare same-condition Labor run with its
  existing mode versus mode1 (no autonomous write), or at minimum compare
  Labor's PCC registers against independent Emonio/CHINT passive readings to
  prove provenance. ARI can serve as an observational reference without change.

### Rank 3 — Firmware / protocol / capability implementation differences

* **Supporting evidence:** Confirmed `V120005` / protocol `01.36` vs `V112351`
  / `01.08`; AC mask differs in 4 bits; basic mask differs at `0x1012`; battery
  block mask differs at `0x060B–0611`; BMS firmware differs
  `86.1.0.33` vs `86.1.0.12`; BMS capacity/temperature scale anomalies; V120005
  release note adds modes/protections; identified firmware-dependent behavior
  is plausible.
* **Contradicting evidence:** No inspected release note attributes phase
  compensation/Unbalanced Support/PCC filtering changes to these versions; both
  implement identical `0x1038=1`, `0x1023=0`, `0x1110=0`; masks are capability
  declarations and do not by themselves establish algorithm differences;
  version strings for communication/master/slave are identical per device
  (identity anomaly), and protocol 1.08/1.36 applicability to V1.22 is
  unproven.
* **Missing evidence:** Firmware-specific register documentation/release notes
  for V112351; source-level algorithm descriptions; matched-state behavioral
  comparison; country/grid profile.
* **Current confidence:** Medium for firmware/protocol being a real axis of
  difference; low without matched experiments for causing the specific
  compensation difference.
* **Practical verification:** Same matched electrical conditions on both; compare
  inverter phase P/current response, PCC sample behavior, and battery/DC flow at
  multiple converter power levels; retain firmware/protocol identifiers per
  cycle; do not update/downgrade firmware.

### Rank 4 — Meter / CT / wiring / phase-angle/scaling differences

* **Supporting evidence:** Emonio vs SOFAR ARI currents/S differ by ~1.21× with
  non-uniform phase ratio; active-power difference ~117 W is equivalent to
  ~1.07° at −6.2 kvar; CHINT/SOFAR docs lack low-PF/phase-angle specs and
  physical CT/PT/meter configuration is unobserved; unbalanced-support manual
  stresses meter phase correlation; Labor mode0 provenance unresolved.
* **Contradicting evidence:** Both use operator-confirmed CHINT DTSU666 and
  configured `0x1062=40`; no active fault bits; both PCC current patterns are
  plausible for capacitive current; differences could be due to distinct CT
  points/boundaries rather than meter error.
* **Missing evidence:** Physical CT ratio/PT ratio/phase wiring and orientation;
  CHINT wiring mode/CT/PT registers; meter firmware/calibration; independent
  same-point comparison; CT phase-displacement data.
* **Current confidence:** Medium-high that meter/CT/measurement boundary differs
  or contributes; medium-low that a meter error specifically explains the
  inverter regulation difference.
* **Practical verification:** Establish same-point CT paths and phase mapping;
  passive receive-only CHINT capture (with authorization) or panel inspection of
  wiring mode/CT/PT ratios; compare Emonio and CHINT phase U/I/P/Q at matched
  timestamps; check differences scale with Q.

### Rank 5 — PCC power bias / purchase-control target difference (unavailable)

* **Supporting evidence:** Manual/V1.22 document a total-power PCC bias
  ±300 W (`0x1069`) and purchase limit (`0x106A/B`); a bias of ~100 W is the
  same order as the observed active-power discrepancy; exact values were never
  read because masks declare them unsupported. Mask clear bits are not a proof
  of absence (`0x1060` precedent).
* **Contradicting evidence:** No stored value suggests a bias exists; both
  devices have identical mask declaration for this region; default likely 0
  (document defaults not observed); feed-in limitation and remote control are
  disabled; `0x1069` is described as calibration, not normal operating mode.
* **Missing evidence:** Actual words at `0x1069/0x106A/0x106B`; whether masks
  are accurate for these addresses; whether the setting affects self-use/
  compensation with feed-in disabled.
* **Current confidence:** Low (evidence absent), but high research value; should
  be checked before attributing cause elsewhere.
* **Practical verification:** Explicitly reviewed, operator-authorized bounded
  FC03 read of `0x1069` (and `0x106A/106B`) per section 15; no writes; preserve
  words even if zero/exception; confirm significance against manual.

### Rank 6 — Unbalanced Support effective operation / prerequisite difference

* **Supporting evidence:** Manual documents per-phase current response under
  Unbalanced Support with smart meter phase correlation; ARI `0x1060=1` and
  shows strong per-phase asymmetry under converter load; operator reported app
  enable FAIL at ARI and earlier unbalanced currents appeared on transition to
  On Grid even with Unbalanced Support enabled and external circuit
  disconnected (operator observation from that earlier time; ARI EPS is now
  physically confirmed enabled by operator LCD photographs dated 2026-12-19,
  so the old EPS-disabled assumption is not current).
* **Contradicting evidence:** Stored `0x1038=1` on **both** devices; no raw
  register difference; equal phase powers are not proof of activation; Labor
  also shows mixed-sign per-phase words (though small/no excitation); manual
  says after V120002 parallel use possible and both have parallel disabled;
  no firmware-specific implementation evidence.
* **Missing evidence:** Effective internal status/prerequisite error code;
  whether Labor's mode0 prevents effective function; controlled enable/disable
  comparison (requires explicit authorization/operator safety review, not done
  here); matched converter load on Labor.
* **Current confidence:** Low that stored `0x1038` value difference explains
  behavior (it does not differ); medium that effective implementation/source
  prerequisite differs in combination with `0x1060`/firmware/profile. Do not
  infer activation solely from unequal phase powers.
* **Practical verification:** First match `0x1060`/meter source and electrical
  conditions; compare per-phase inverter P/I response on both; only with
  separate authorization, test `0x1038` state effect and inspect app/LCD status
  at both sites (no autonomous writes).

### Rank 7 — Feed-in limitation / total-versus-per-phase regulation mode

* **Supporting evidence:** Manual distinguishes Feed-in Limit (feeding phases
  only) vs Three phase limit (sum all phases, German balancing); V1.22 adds
  phase-power mode 3 to `0x1023`; such per-phase vs total logic is directly
  relevant to phase compensation.
* **Contradicting evidence:** Both devices read `0x1023=0` (disabled) and
  `0x1024=0`; remote active control flags `0x1105=0`; ARI already shows
  mixed-sign phase behavior and PCC near zero while feed-in limitation disabled;
  the operator physically inspected ARI Feed-In Limit disabled.
* **Missing evidence:** Mapping of nonzero enum values/app modes; possible
  hidden/firmware-specific mode; whether self-use/per-phase logic can operate
  without feed-in limitation enabled.
* **Current confidence:** Low for a stored configuration difference; the mode
  is simply disabled on both. Keep as a verified negative finding rather than a
  leading cause.
* **Practical verification:** Revalidate `0x1023/0x1024` if needed (already
  acquired raw0); document app LCD values on both during future matched tests;
  no change without authorization.

### Rank 8 — Battery/BMS operating limits and state

* **Supporting evidence:** Confirmed differences: config limits 35 A vs 14 A;
  DOD/EOD 80/80 vs 90/90; charge current-limit snapshot 2.66 A vs 13.33 A; SOC
  32–33 % vs 87–88 %; temp 4 °C vs 22 °C; BMS version/cycle/alarm difference;
  V120005 release note adds low-temperature protection; battery SOC/temperature
  can affect available charging power.
* **Contradicting evidence:** ARI was already charging ~78 W (92.8 % positive
  samples) at 4 °C/33 %; actual battery current ~0.2 A is far below the 2.66 A
  diagnostic limit and 35 A config; Labor has no converter/PV excitation and its
  88 % SOC is below full; both inverter SOCs far above discharge thresholds;
  protection words zero; BMS dynamic authority unresolved.
* **Missing evidence:** Dynamic BMS limits over time; whether temperature/SOC
  derates charging at higher converter power; matched SOC/temperature tests;
  BMS current/temperature scale validation.
* **Current confidence:** Low-medium that battery limits caused the observed
  comparison at ~160 W; medium that they become relevant at higher power or at
  low temperature; high that SOC/temp/state differences confound retained-data
  comparisons.
* **Practical verification:** Record BMS/inverter battery limits, SOC, temp,
  charge current/power during matched converter power steps; compare at similar
  SOC/temp if operator safely permits; do not modify battery settings.

### Rank 9 — Reactive-power / apparent-power priority

* **Supporting evidence:** Strong external capacitive Q ~−6.2 kvar; low PF;
  available inverter Q total reads near 0 while inverter phase currents are
  nonzero; datasheet PF range 0.8 lag–0.8 lead; active compensation could in
  principle interact with apparent-power/current limits.
* **Contradicting evidence:** Both remote reactive/PF flags are 0 with default
  inactive setpoints; no acquired Q(V)/cosφ(P) setting difference; apparent
  power ~0.8 kVA (inverter estimate) is far below 11/8.8 kVA rating; no signed
  PCC/phase Q is available to show reactive priority action.
* **Missing evidence:** Signed PCC/phase Q; grid-support/Q(V)/cosφ(P) settings;
  inverter mode/priority register; matched high-Q tests with independent
  signed metering.
* **Current confidence:** Low as a direct cause; medium as an unresolved
  measurement/context factor (external Q dominates phase-angle sensitivity).
* **Practical verification:** Passive CHINT capture gives signed phase Q/PF;
  inspect Q(V)/PF settings if documented register found; compare active
  regulation at varied capacitor bank states while keeping voltage/load safe;
  no correction factors applied.

### Rank 10 — Country / grid-profile difference

* **Supporting evidence:** Manual says country code selects grid compliance
  limits and menu has Safety Param/PF/QV time settings; V1.22 documents
  `0x2004 Country_Code`/`0x2005 Safety_Version`; both installations may be in
  different regulatory profiles (operator mentions Austrian TOR Erzeuger as
  unverified).
* **Contradicting evidence:** No acquired country code data; neither fault nor
  state difference observed; both grid-connected code2; active compensation is
  not obviously a grid-protection requirement.
* **Missing evidence:** `0x2000` mask and `0x2004/2005` values; firmware menu
  country display; country-code value table; Q(V)/PF profile.
* **Current confidence:** Unknown/low; cannot rank higher without data.
* **Practical verification:** Bounded mask-gated read in section 15 and
  documentation of LCD country/profile on both (read-only).

---

## 13. Confirmed findings

1. **Software baseline:** Release commit
   `54b7b8465219dd0c0ba9c6caa06483238e2acda9`, main merge
   `e889e3f3e28f9de2fe15e2480311783e38066bbd`, tag `v0.8.3.1`, schema 8,
   retention 6 h; existing functionality preserved.
2. **Firmware/protocol differs:** ARI `V120005` / protocol `01.36`; Labor
   `V112351` / protocol `01.08`. All three version registers return the same
   string on each device (identity anomaly); hardware version `V001` is
   identical; BMS firmware differs `86.1.0.33` vs `86.1.0.12`.
3. **Unbalanced Support is not a stored register difference:** `0x1038` raw
   `[1]` on both (documented enabled); `0x1035` parallel control raw `[0]` on
   both. Effective behaviour and ARI app FAIL remain unproven.
4. **Feed-in limitation is disabled on both:** `0x1023` raw `[0]` and `0x1024`
   raw `[0]` on both; remote active/reactive flags `0x1105=0`, setpoints default
   and inactive. No stored difference in enabled export limit mode.
5. **PCC sample mode differs:** `0x1060` raw `[1]` (power meter) ARI vs `[0]`
   (not used) Labor; `0x1062` CT ratio raw `[40]` on both. Mode 0 is not meter
   absence or communication health. Labor PCC words remain nonzero, so their
   provenance is unresolved.
6. **PCC power bias / purchase control values are unavailable:** `0x1069`,
   `0x106A/106B` are documented but mask-declared unsupported on both and never
   read; cannot be compared (`—`, not 0).
7. **Battery/energy configuration differs:** storage mode identically `0x1110=0`
   self-use; config current limits 35 A vs 14 A; DOD/EOD 80/80 vs 90/90;
   diagnostic pack charge limit 2.66 A vs 13.33 A; BMS version/cycles/alarms;
   SOC 32–33 % vs 87–88 %; temp 4 °C vs 22 °C; ARI charging ~78 W during active
   converter input while Labor has zero PV/converter input.
8. **Capability-mask differences confirmed:** AC mask extra ARI bits for
   `0x0486` and `0x048F/049A/04A5`; basic mask extra `0x1012` ARI; battery
   block mask extra Battery2 fields `0x060B–0x0611` ARI. Labor phase-P words and
   occasional Q words contradict its clear mask bits as already documented;
   mask bits are preserved unchanged.
9. **Local Emonio evidence confirms the ARI capacitive/unbalanced regime:** 29
   valid samples, total P mean +102.6 W, Q mean −6244.5 var, phase P −10.2 /
   −48.8 / +161.6 W, phase Q −1938 / −1998 / −2309 var, total S 6251.1 VA,
   low PF; matches operator-reported averages within rounding.
10. **SOFAR ARI shows active unbalanced phase compensation under load:** mean
    inverter P L1/L2/L3 = +28.1 / −13.3 / +60.8 W, total ~77.6 W, phase
    imbalance mean max−min ~74.5 W, L2 negative in 62.1 % of cycles; PCC total
    median 0 W (|P|≤20 W in 63.5 %). PV1 ~161.5 W ≈ inverter ~77.6 W + battery
    ~77.5 W within cycle-mean closure; no extra energy generation is inferred.
11. **SOFAR ARI estimated PCC S is ~21 % below Emonio S at the overlap** (5181 vs
    6251 VA) and current ratios are non-uniform across phases; Emonio active
    power differs by ~117 W despite similar total near-zero grid active power.
    Measurement boundary/scaling/phase-angle causes are unresolved.
12. **All stored electrical state observations are grid-connected code 2**; no
    EPS/off-grid state transition is stored; all 30 fault words zero (not a
    health proof); BMS protection words zero; alarm bit 28 set only on ARI
    (meaning unresolved).
13. **CHINT meter configuration is not digitally captured:** no physical meter
    traffic/registers exist locally; all CHINT observations in repository tests
    are synthetic. No second master or forwarding path is assumed.
14. **No software change is justified for this milestone:** existing Settings
    comparison, Device Details PCC/meter and firmware sections already present
    all acquired evidence with qualifications; missing items are unacquired/
    mask-unsupported and must not be replaced by speculative UI or values.

---

## 14. Unresolved questions

* Why does the ARI application report FAIL when enabling Unbalanced Support
  while stored `0x1038` raw is `1`? Is `0x1038` effective on both firmwares, or
  does a profile/read-modify/parallel/app prerequisite differ?
* What is the actual PCC measurement source at Labor when `0x1060=0` but PCC
  currents/P are nonzero? Is mode 0 "not used" truly disabling meter sampling,
  or does another source/path feed those registers?
* What are `0x1069` PCC power bias and `0x106A/0x106B` purchase-control values?
  Are the clear mask bits accurate for them?
* What are the country/grid-profile (`0x2004/0x2005`), EPS (`0x1029`), input
  channel (`0x1011–0x1014`, especially `0x1012`) and Q(V)/PF settings on both
  devices?
* Are the Emonio, CHINT and inverter PCC CTs on the same current path, same
  phase orientation and same scaling? What physical CT/PT ratios, wiring mode
  and meter firmware are installed? (CHINT `0x0003/0x0006/0x0007`.)
* Why are SOFAR PCC currents/S ~21 % lower than Emonio with non-uniform phase
  ratios? Is it measurement point, CT ratio/PT scaling, RMS/phase algorithm,
  phase-angle error, or genuine current path difference?
* Does the inverter control algorithm use total PCC active power, most-exporting
  phase, sum of phases, or another criterion? No readable register documents the
  internal per-phase target logic.
* Why is the inverter total Q register on ARI near 0 var while inverter phase
  currents imply substantial non-active current magnitude (~0.8–0.9 kVA from
  U×I)? Signed/phase Q is unavailable; harmonic/distortion, signed phase
  cancellation, or register semantics could be involved.
* Does the V120005 versus V112351 firmware difference alter phase balancing,
  meter interpretation, filtering or compensation? No firmware-specific
  documentation was found.
* Does the battery/BMS low temperature/high SOC/dynamic limit state affect
  charging or compensation at higher converter power? ARI already charges at
  78 W; dynamic BMS authority is unverified.
* Why does Labor report a small positive battery power with zero PV and
  near-zero inverter/PCC power? Quantization/offset/scope unresolved.
* Why do stored electrical cycles begin only at 14:28:28 despite 6 h retention?
  Reason not investigated; no historical data fabricated.

---

## 15. Proposed bounded register acquisition plan (not executed)

All proposals are **read-only FC03 only**, one request after a completed
electrical cycle on the existing authoritative worker/serial bus, electrical
priority preserved, original words stored before decoding, capability-mask-gated
where applicable. **No request is authorized or executed by this research
task.** No selector writes, no configuration writes, no broad scans, no
firmware changes, no second Modbus master.

| Priority | Parameter | Address / words / FC | Model applicability | Expected type / meaning | Mask status now | Risk / uncertainty | Why needed | Grouping / overhead |
|---:|---|---|---|---|---|---|---|---|
| 1 | EPS Control | `0x1029`, 1 word, FC03 | Both | U16 mode: 0 off, 1 EPS on no cold start, 2 EPS on with cold start (V1.22 row 512; 2021 PDF) | Config-basic mask supports on both (not acquired) | Low; documented RW read-only; no write | EPS configuration could affect grid/backup switching and Unbalanced Support interaction; ARI reported disabled, Labor unknown | One request per bounded session/device; not in current diagnostics plans; overhead ~1 request latency ~0.1–0.2 s |
| 2 | Input channel type config | `0x1011`, `0x1013`, `0x1014` each 1 word FC03 both; `0x1012` 1 word FC03 ARI only (Labor mask unsupported) | Both; `0x1012` ARI mask only | U16 raw: 0 unused, 1–127 PV channel, 128–255 battery, equal nonzero = parallel; installer RW, read-only here | `0x1011/1013/1014` supported both; `0x1012` ARI supported, Labor unsupported | Medium: installer configuration, read-only safe; do not write; Labor mask skip must be preserved | Explains `0x1012` mask difference and documents PV/battery channel assignment routing | ARI can group `0x1011/4` (all supported); Labor separate `0x1011/1`, `0x1013/1`, `0x1014/1`; 1 request ARI / 3 Labor per bounded session |
| 3 | PCC power bias / purchase control | `0x1069` 1 word I16 ×1 W (−300…300); `0x106A` 1 word U16 0/1; `0x106B` 1 word U16 ×100 W | Both | PCC total power deviation calibration; purchase-limit enable/value (V1.22 rows 569–571) | Config-battery mask declares all three unsupported on both; never read | **High uncertainty**: mask unsupported; values may be zero/exception/undefined; requires explicit new reviewed exception and operator authorization; no write | Directly could shift PCC total target by ±300 W, same order as observed active discrepancy | One bounded FC03 block `0x1069/3` per device (or separate `0x1069/1` + `0x106A/2` after review); 1 request/device; never continuous polling; preserve original words/errors |
| 4 | Country/grid safety profile | First `0x2000`, 4 words FC03 (AddressMask_Config_Core1); only if valid and bits for `0x2004/0x2005` set, `0x2004`, 2 words FC03 | Both | U16 `Country_Code`, U16 `Safety_Version` (V1.22 rows 725–727); code table not in inspected docs | Core mask not acquired; values not acquired | Medium-low: documented core configuration; mask must be read first; do not request if mask invalid/unsupported; do not read safety-name ASCII (V1.22 says unused/meaningless) | Tests country/grid-profile hypothesis and Q(V)/PF/grid support differences | 1 mask request/device + optional 1 value request/device; one-time bounded session; overhead ~2 requests/device |
| 5 | Optional remote response settings | `0x110A` 1 word U16 (×1 % active limit change rate), `0x110B` 1 word U16 (×0.1 s reactive response time), FC03 | Both | Documented values (V1.22 rows 616–617); tied to `0x1105` flags | Remote mask supports; flags currently 0; not acquired | Low; currently inactive because remote control flags 0; low immediate research value | Complete remote control response parameters for inventory; only useful if remote mode is later used | 2 requests/device; low priority; not needed for current matched test |
| 6 | Battery2 fields | `0x060B–0x0611` 7 words FC03 | ARI mask supports; Labor mask unsupported | Battery2 voltage/current/power/temp/SOC/SOH/cycles (2021/V1.22 battery block) | ARI supported; Labor unsupported; not acquired | Low read-only but only relevant if second battery input is physically populated; do not assume installation from mask | Confirms whether ARI has second battery data/mask difference that could affect battery limits | One request ARI only; low priority after battery topology check |
| 7 | Config revalidation | Existing reviewed `0x1038/1023/1024/1035/1110/1105–1109/104B/104C/104D/104E/1060/1062` | Both | Re-read only if operator wants current confirmation (values dated 12-11/12-12) | Existing reviewed allowlist; `0x1060` exception disabled by default | Low for reviewed mask-supported items; `0x1060` requires existing exception authorization; no change to mask semantics | Confirms settings unchanged since stored snapshots; no new information unless changed | Use existing metadata/diagnostics bounded session; no continuous increase; prefer stored evidence per policy |

**Explicitly not proposed:** broad scans; selector writes (`0x1030–0x1033`,
`0x1044`, `0x1111`, `0x9020`); writes to any configuration or battery setting;
firmware update/downgrade; reading undocumented/reset-on-read registers;
requesting `0x1010` without a reviewed exception (mask unsupported both);
requesting `0x1060` routine polling without authorization; connecting a second
master to meter/inverter bus; cloud access.

**Passive CHINT meter-side evidence (separate authorization path):** the
documented passive receive-only RS485 tap procedure in
`docs/chint-physical-integration.md` could capture existing inverter-meter
traffic without transmitting: meter firmware `0x0000`, wiring mode `0x0003`,
CT ratio `0x0006`, PT ratio `0x0007`, voltages/currents/P/Q/PF and ratio
registers, resolving meter configuration/phase-angle/path questions. It requires
an isolated listen-only hardware tap, exclusive ownership, unknown serial
parameters determined only from observed traffic, and operator approval; no
physical capture is performed here.

---

## 16. Experimental verification procedure (operator-authorized future work)

**Safety/prerequisites:** Any physical switching, configuration change,
capacitor change, converter adjustment, inverter setting change or meter-bus
tap requires separate operator authorization and electrical safety arrangements.
Do not execute autonomously. Keep existing operational service/workers running
unchanged; do not connect a second Modbus master; do not stop/restart service
during this research milestone.

### 16.1 Establish measurement truth and boundaries first

1. Draw and sign off the electrical topology: grid → PCC/CHINT CTs → capacitor
   network/converter/inverter/battery; mark where Emonio CTs are connected and
   where each SOFAR register's documented measurement point lies. Record CT
   orientation, phase labels A/B/C vs L1/L2/L3, turns ratio, PT ratio, meter
   wiring mode and meter address/baud **by physical inspection and/or passive
   listen-only capture** (no active polling from a new master).
2. Synchronize clocks (SOFAR host, inverter clock, Emonio host, CHINT/meter if
   applicable); record offsets. Use exact timestamps; no interpolation.
3. Verify phase mapping and signs with a safe known resistive/single-phase
   reference load before the experimental capacitor/converter run; document
   SOFAR vs Emonio phase assignment and any sign differences (do not silently
   invert stored data).
4. Document each installation's firmware/protocol strings and stored settings
   from the existing monitor; record battery SOC/temperature and BMS/inverter
   limits at the start/end of each run.

### 16.2 Matched steady-state test matrix (both installations, comparable order)

For each installation, record at least 3–5 minutes per steady state (longer if
the meter/register update cadence requires; record sample counts and cadence):

1. **Reference / converter isolated, capacitor network disconnected** (if
   switching can be done safely): baseline zero-exchange/battery state; confirm
   near-zero P/Q and phase currents.
2. **Capacitive network only, converter disconnected/off**: measure external
   Q/S/PF/phase currents with Emonio and SOFAR PCC/inverter; note any phase
   imbalance and compare SOFAR PCC current vs Emonio current per phase to test
   CT ratio/path/phase-angle differences.
3. **Capacitor network + converter active at several steady converter power
   levels** (e.g. low/medium/high within safe limits), with battery charging:
   record all quantities below; repeat at least two levels to see response
   scaling and deadband. Keep the same capacitor configuration and battery SOC
   range documented.
4. **Same converter/capacitor condition with a known single-phase or resistive
   load** (if safe) to verify per-phase versus total compensation and phase
   assignment.
5. **A/B source-mode test only under separate authorization**: if operator
   authorizes temporary controlled `0x1060` change (backup configuration first;
   no autonomous write), compare Labor mode 0 vs mode 1 under identical
   electrical conditions; otherwise compare as-is and rely on passive CHINT
   capture/Emonio to resolve source provenance. Never change without explicit
   authorization and restoration plan.

### 16.3 Quantities to record

For every steady state, record both devices with exact timestamps/IDs:

* **Emonio P3:** phase A/B/C and total U, I, P, Q, S, PF, frequency, energy
  counters; quality/age; recording interval.
* **SOFAR PCC:** phase I and P (`0x0492/0493`, `0x049D/049E`, `0x04A8/04A9`),
  total P (`0x0488`), phase/total Q/PF/S registers (with capability status and
  original words; expect unavailable/zero), estimated PCC U/S/N/PF/`|Q|_est`
  from v0.8.3 with assumptions and state freshness.
* **SOFAR inverter:** phase U/I/P, total P, total Q (`0x0486`), reported S/PF
  (with unresolved limits), currents.
* **PV input:** PV1/PV2 voltage, current, power; converter DC conditions where
  safe to measure independently.
* **Battery:** voltage, current, power (charge-positive documented), SOC, SOH,
  temperature; BMS-origin SOC/SOH/voltage/current/temperature/protection and
  available pack charge/discharge limits; note scale/sign unresolved.
* **State/configuration:** `0x0404` operating state (code 2 grid-connected),
  firmware/protocol per cycle, battery mode/DOD/EOD/config limits, fault words
  (all 30, with map caveat), DC bus voltage; configuration words re-checked
  read-only if authorized.
* **CHINT meter (optional authorized passive capture):** secondary currents,
  voltages, phase P/Q/S (if available), PF, frequency; wiring mode/CT/PT ratios
  and firmware; raw frames/timestamps preserved separately, never mixed with
  inverter registers.

### 16.4 Analysis and comparisons

Use window statistics over steady intervals (mean, median, min, max, sample
standard deviation, sample count); explicitly report sample cadence and
non-simultaneity. Calculate and label:

* phase active powers, phase sum, reported-total minus phase sum, phase
  max−min range and mean absolute deviation;
* PCC total active power distribution and fractions within explicit bands
  (±10/±20/±50 W), sign fractions per phase;
* per-phase inverter response versus total load/converter power; whether one
  phase remains uncompensated (e.g. negative L2), whether positive/negative PCC
  signs show different behavior;
* estimated PCC S/N/`|Q|_est` only with assumptions, never signed Q; Emonio
  signed Q/S/PF remains separate;
* battery charging/discharging power and energy exchange; energy balance
  `PV + battery/(AC+losses)` only as a descriptive residual, not proof of
  generation;
* apparent-power arithmetic sum separately from reported total (which is
  unavailable); phase-angle sensitivity `ΔP ≈ |Q|Δφ` applied only as a
  diagnostic comparison, never as a numerical correction;
* descriptive response timing only within cadence limits: do not claim
  bandwidth, causal direction or control delay shorter than the 1 s SOFAR /
  5 s Emonio cadence and block offsets; recommend synchronized faster recording
  only if explicitly authorized.

### 16.5 Interpretation matrix (what would discriminate hypotheses)

| Observation in matched test | Favors |
|---|---|
| Differences persist under identical converter/capacitor/battery/temp conditions with same meter path and scaling | Firmware/algorithm or effective PCC source/configuration |
| Labor PCC values match neither CHINT/Emonio nor expected Q scaling while ARI matches better | PCC sample mode `0x1060` / source provenance |
| Active-power differences scale approximately with `|Q|×sin Δφ` and vary with Q but not with converter mode | Meter/CT phase-angle or scaling difference |
| Changing `0x1060` (only if authorized) changes Labor compensation/PCC source without electrical change | PCC sample mode causal contribution |
| Battery/BMS limits clamp charge current or show temperature/SOC restriction as converter power rises | Battery/BMS operating limitation |
| Both sites behave similarly under matched excitation despite firmware difference | Firmware difference not causal for this behavior; prior observations were topology/condition-dependent |
| Toggling Unbalanced Support state (only if authorized) changes per-phase response on one/both while `0x1038` semantics verified | Unbalanced Support effective control (not merely register value) |

---

## 17. Conclusions

1. **No confirmed single cause** explains the ARI/Labor regulation difference
   from currently stored evidence. The two installations differ in several
   digitally confirmed ways, while their obvious regulation switches are
   identical for `0x1038` (enabled both) and `0x1023/0x1024` (disabled both).
2. The **strongest confirmed distinguishing settings** are PCC sample mode
   `0x1060` (`1` meter ARI vs `0` not used Labor), firmware/protocol
   (`V120005`/`01.36` vs `V112351`/`01.08`), capability masks, and battery
   configuration/BMS/state. The **strongest confirmed evidence-level confound**
   is that the retained electrical window has active converter/PV excitation
   and low-SOC/cold battery at ARI but zero PV/converter power and high-SOC/warm
   battery at Labor; therefore retained data cannot compare active compensation
   under matched conditions.
3. **Unbalanced Support configuration itself is not different:** raw `0x1038=1`
   on both. Unequal phase powers observed at ARI are a real control result but
   are not proof that Unbalanced Support caused them or that the setting differs.
   Effective operation may still depend on firmware/profile/meter source and
   cannot be decided from the register alone; the ARI app FAIL remains open.
4. **Feed-in limitation mode/target is disabled on both** (`0x1023=0`,
   `0x1024=0`; remote limits inactive). It cannot explain a stored configuration
   difference in the enabled mode, though the enum mapping and internal
   total/per-phase logic remain undocumented.
5. **PCC sample mode `0x1060` is a confirmed difference with a plausible
   mechanism:** the manual requires the supplied three-phase smart meter and
   correct phase correlation for Unbalanced Support, and mode 0 is not meter
   absence. Labor's nonzero PCC words under mode 0 leave source provenance
   unresolved and require passive meter-side evidence or an explicitly
   authorized controlled comparison.
6. **PCC power bias `0x1069` and purchase control `0x106A/B` remain unread and
   mask-declared unsupported on both**; they could shift total PCC target by up
   to ±300 W, so they are high-value bounded read-only checks, but no value is
   fabricated and no correction is applied.
7. **Meter/CT and measurement-boundary differences are material:** Emonio and
   SOFAR ARI differ by ~21 % in estimated phase-sum S/current with non-uniform
   phase ratios, and a 1° phase error at −6.2 kvar produces ~109 W active-power
   error. No numerical correction is justified without independent same-point
   validation. CHINT physical registers/ratios/wiring remain unobserved; all
   CHINT repository evidence remains synthetic.
8. **Stored ARI behavior is clear descriptively:** inverter phase active power
   is strongly unbalanced (+28/−13/+61 W mean; negative L2 62 % of cycles),
   PCC total median 0 W with 63.5 % within ±20 W, PV1 ~161.5 W split roughly
   between inverter AC ~77.6 W and battery charging ~77.5 W; this is consistent
   with local active compensation/energy routing under converter excitation,
   not proof of extra generation or of a specific control algorithm.
9. **Recommended next steps (operator-authorized only):** (a) execute the
   bounded read-only register checks for `0x1029`, `0x1011–0x1014` (mask-gated,
   including ARI-only `0x1012`), `0x1069–0x106B` under a new reviewed exception,
   and `0x2000/0x2004/0x2005`; (b) establish physical CT/measurement boundaries
   and passive CHINT evidence; (c) run the matched converter/capacitor/battery
   steady-state matrix on both installations with synchronized recording; and
   (d) only under separate authorization evaluate controlled source-mode/
   Unbalanced Support A/B tests and firmware-specific documentation. Do not
   change firmware, battery settings, inverter configuration or operational
   service.
10. **Software/version decision:** No viewer or calculation change is justified
    by this milestone; existing Settings comparison, Device Details and stored
    evidence already expose the acquired words and qualifications, and missing
    settings are unacquired/mask-unsupported. The deliverable is this research
    documentation only; v0.8.3.1 release tag and existing functionality are
    preserved.

---

# Targeted regulation-register investigation follow-up (2026-12-14)

This follow-up was requested after commit `e741a51`. It authorizes a narrowly
bounded FC03-only read-only investigation of the documented regulation
registers below. **No physical request was executed because the operational
service is the sole local owner of both logger channels and has no safe
in-service research-request interface.** The authorized scope, blocker,
resulting instrumented probe mechanism and updated assessment are recorded
here. No register value in this section is invented; unavailable values remain
`—`.

## T1. Authorized scope and verified baseline

* Software baseline: v0.8.3.1; release commit
  `54b7b8465219dd0c0ba9c6caa06483238e2acda9`; main merge
  `e889e3f3e28f9de2fe15e2480311783e38066bbd`; prior research commit
  `e741a51411caf3ad473c4fd262c00f52f0074e7c`; regression baseline
  **537 passed, 6 skipped**; schema **8**; retention **6 h**.
* Installation identities verified from existing configuration and stored
  evidence: `inverter_home` (ARI) HYD 10KTL-3PH, `V120005`, protocol `01.36`,
  `0x1060=1` stored 2026-12-12; `inverter_lab` (Labor) HYD 8KTL-3PH,
  `V112351`, protocol `01.08`, `0x1060=0` stored 2026-12-12. Both have
  operator-confirmed CHINT DTSU666 meters.
* Authorized read-only FC03 scope:
  1. `0x1069/1` I16 ×1 W PCC power deviation (documented range −300…+300 W);
     `0x106A/1` U16 purchase-control enable 0/1; `0x106B/1` U16 ×100 W purchase
     power limit. One contiguous `0x1069/3` FC03 first; only on an illegal-
     address/similar exception, one bounded individual read per documented
     address (`0x1069/1`, `0x106A/1`, `0x106B/1`). Explicit research-only mask
     exception authorized for these three addresses despite clear mask bits.
  2. `0x1060/1` PCC sample mode (existing reviewed mask exception) and
     `0x1062/1` CT ratio.
  3. `0x1029/1` EPS control.
  4. `0x1011/1`, `0x1012/1`, `0x1013/1`, `0x1014/1` input-channel
     configuration. ARI current mask supports all four (contiguous 4-word read
     permitted); Labor mask supports only `0x1011/0x1013/0x1014` and declares
     `0x1012` unsupported; no new Labor exception authorized.
  5. `0x2000/4` core capability mask; followed by `0x2004/1` country code and
     `0x2005/1` safety version only if the mask is valid and declares them
     supported.
  6. Optional bounded refresh of previously validated settings:
     `0x1023, 0x1024, 0x1035, 0x1038, 0x1046, 0x104B, 0x104C, 0x104D,
     0x104E, 0x1105, 0x1106, 0x1107, 0x1108, 0x1109, 0x1110`.
* No writes, selector writes, firmware/configuration changes, scans, new
  exceptions beyond `0x1060`/`0x1069–0x106B`, new meter master, duplicate
  acquisition service or operational service restart were authorized or used.

## T2. Acquisition architecture inspection and operational blocker

Read-only inspection of the running process (`pid 79507`, command
`... python -m ari_sofar.cli --config .../config.toml serve`) and source code
showed:

* The service holds local `ServiceOwnership` locks for both physical channels
  for its entire lifetime and runs one authoritative worker per device.
* The HTTP API exposes GET evidence endpoints and only `PUT .../acquisition`
  pause/resume plus retention setting; **no endpoint can submit a research
  read**, and browser/WebSocket paths never contact a logger.
* Existing scheduled auxiliary jobs cover only:
  * `MetadataDiscovery` assigned candidate4 (identity/BMS/battery config,
    including `0x104B/0x104C`, every 3600 s; latest stored snapshots ARI
    2026-12-14 16:38:36 UTC, Labor 2026-12-14 15:54:11 UTC);
  * `DiagnosticsJob` assigned candidate6 (`fault_status`, `internal`, `energy`,
    `bms`, `system`, `battery_limits`, `battery_protocol`, `pcc_source`).
  * `pcc_source` runs every 3600 s; it re-reads `0x1062` successfully
    (latest ARI 16:39:35 UTC `[40]`, Labor 15:57:30 UTC `[40]`) but records
    `0x1060` as `mask_exception_not_authorized` because
    `diagnostics_pcc_mode_exception` is false in the running configuration.
  * None of `0x1069–0x106B`, `0x1029`, `0x1011–0x1014`, `0x2000/0x2004/0x2005`
    or the non-40 s/40 m Priority-6 settings is in a current scheduled plan.
* The service process cannot load a new interface without restarting, and
  restarting/stopping it is explicitly prohibited without separate
  authorization. Opening a separate socket would violate exclusive ownership.
  Therefore **the only safe conclusion is an operational blocker for physical
  execution in this run**.

A safe command attempting to use the new probe under exclusive ownership was
run only to verify the blocker; it exited before opening any socket or database
row:

> `Regulation research probe: cannot start. inverter_home: local acquisition
> service or CLI already owns this channel (possible local owner: pid 79507:
> ... serve). No physical request was issued and no database row was written.
> The running acquisition service remains the sole owner.` (exit 2)

The operational service was not paused, stopped, restarted or modified.

## T3. Narrowly scoped research mechanism implemented and synthetic-tested

Because the existing running service cannot accept the authorized bounded
requests, the necessary mechanism was implemented offline on dedicated branch
`feature/regulation-register-research`:

* **Catalogue** `registers/sofar_g3_aux_122_candidate7.toml`
  (`sofar_g3_aux_122_research@0.6.0-candidate7`, extends immutable
  candidate6) adds only ten documented definitions:
  `eps_control 0x1029`, `input_type_channel0..3_config 0x1011–0x1014`,
  `pcc_input_power_control 0x106A`, `pcc_input_limit_power 0x106B`,
  `core1_capability_mask 0x2000`, `country_code 0x2004`, `safety_version
  0x2005`. All use FC03 and preserve definition sources/applicability.
* **Module** `src/ari_sofar/regulation_research.py` is not imported by the
  service worker, application or any scheduled job. It implements:
  * fixed, reviewed address/count plans only (`ProbeAllowlistTransport`
    exposes only `read_holding_registers` and `disconnect`; no write method);
  * original masks are read only from stored evidence or the freshly acquired
    `0x2000` mask and preserved alongside every result; no mask bit is changed;
  * explicit run-time nonpersistent exceptions only for `0x1060` and
    `0x1069–0x106B`, recorded as `exception_authorized`/`exception_applied`
    beside the unchanged original mask words/status;
  * raw words persisted before decoding in existing
    `auxiliary_snapshots`/`auxiliary_blocks`/`auxiliary_values` tables under
    kind `targeted_regulation_research`, decoder
    `ari-sofar-targeted-research/0.1.0`;
  * one initial attempt, maximum one retry for a non-Modbus transient
    communication failure, no retry of a Modbus exception, and one bounded
    individual fallback per documented address only after an exception on the
    grouped `0x1069/3` read;
  * ledger fields per attempt: device ID, function code, start address, word
    count, request/response timestamps, duration, raw response words, error,
    Modbus exception/code candidate, preserved mask evidence/status,
    documentation reference, decoded candidate, semantic qualification and
    acquisition outcome;
  * status `partial` whenever any skip/failure occurs; `interrupted` on an
    unhandled interruption.
* **Tool** `tools/regulation_probe.py` requires explicit
  `--confirm-exclusive-ownership`, acquires `ServiceOwnership` before opening
  any transport or database, runs only the fixed plan, and exits cleanly with
  no request/DB write when another local owner exists. It is not a recurring
  schedule.

Exact command prepared for a future operator-authorized execution **after**
exclusive ownership is available without violating the current service:

```sh
.venv/bin/python tools/regulation_probe.py \
    --config config.toml --confirm-exclusive-ownership \
    --plans all --ledger /tmp/opencode/regulation-ledger.json
```

Synthetic tests in `tests/test_regulation_probe.py` pass (11 tests): catalogue
extension/immutability, strict address/word allowlist, no write methods,
raw-first storage and signed/enum decoding, grouped success without fallback,
grouped illegal-address exception with one fallback per address and no retry,
transient retry limited to one, ARI contiguous input read vs Labor mask-gated
individual reads without `0x1012`, `0x1060` exception/`0x1062` mask gate,
country mask validity/bit gating, Priority-6 refresh with missing-mask skips,
and ownership blocker prevention of any transport call/database file creation.
Full offline regression, including the existing browser suites, passed:
**548 passed, 6 skipped** (537 existing + 11 new synthetic probe tests;
the prior baseline was 537 passed, 6 skipped). No viewer/browser code was
changed.

## T4. Executed request ledger (this investigation)

**Physically executed requests: 0. Successful responses: 0. Unsuccessful
responses: 0. Exceptions: 0. Raw response words newly acquired: none.**
Existing stored evidence was re-read read-only; no new database snapshot was
created by this run.

| Priority | Address / count | ARI | Labor | Outcome |
|---|---|---|---|---|
| 1 | `0x1069/1`, `0x106A/1`, `0x106B/1` (group `0x1069/3` planned) | — | — | Not executed (ownership blocker); masks still declare unsupported |
| 2 | `0x1060/1` | Stored 2026-12-12 `[1]`; latest 2026-12-14 diagnostic skipped `mask_exception_not_authorized` | Stored 2026-12-12 `[0]`; latest skipped likewise | No new physical read; prior stored difference remains |
| 2 | `0x1062/1` | Stored latest 2026-12-14 16:39:35 UTC `[40]` | Stored latest 2026-12-14 15:57:30 UTC `[40]` | Recent stored confirmation; identical |
| 3 | `0x1029/1` | — | — | Not executed (ownership blocker) |
| 4 | `0x1011–0x1014` | — | — | Not executed; ARI mask supports all4, Labor mask supports 1011/1013/1014 only |
| 5 | `0x2000/4`, `0x2004/1`, `0x2005/1` | — | — | Not executed (ownership blocker) |
| 6 | `0x1023/1024/1035/1038/1046/104B/104C/104D/104E/1105–1110` | Existing snapshots from 2026-12-11/12 and recent metadata/diagnostics | Existing snapshots from 2026-12-11/12 and recent metadata/diagnostics | No new physical read; stored values unchanged as reported in section 8 |

## T5. Recent stored confirmations and documentation verification

* Official protocol definitions were re-verified against V1.22 sheet 3 rows
  503, 506/507, 512, 524, 527, 538, 543–546, 560, 562, 569–571, 611–620,
  725–727 and the 2021 PDF:
  * `0x1069` `PCCPowerDeviation` I16 ×1 W, range −300…300, total PCC power
    deviation calibration;
  * `0x106A` `PCCInputPowerControl` U16 0/1 total purchase-power limit enable;
  * `0x106B` `PCCInputLimitPower` U16 ×100 W total purchase-power limit;
  * `0x1029` `EPS_Control` U16 0 off, 1 on/disable cold start, 2 on/enable cold
    start;
  * `0x1011–0x1014` `InputType_Channel0..3_Config` U16 raw 0 unused, 1–127 PV
    input, 128–255 battery input, equal nonzero values parallel; installer RW;
  * `0x2000–0x2003` `AddressMask_Config_Core1` U64; `0x2004` `Country_Code`
    U16 RW; `0x2005` `Safety_Version` U16 RW; no inspected document maps
    country-code values to a country/standard, so any future raw word must
    remain raw/unresolved unless a manufacturer code table is obtained.
* Recent stored Priority-6 evidence (unchanged):
  * `0x1046`/`0x104B`/`0x104C` refreshed in adapter metadata/diagnostics:
    ARI 2026-12-14 16:38–16:39 UTC: BMS protocol `[11]`, max charge/discharge
    `[3500]/[3500]` = 35.0/35.0 A; Labor 2026-12-14 15:54–15:57 UTC:
    `[11]`, `[1400]/[1400]` = 14.0/14.0 A.
  * `0x1038`, `0x1023`, `0x1024`, `0x1035`, `0x104D`, `0x104E`, `0x1105–0x1110`
    remain at their stored 2026-12-11 16:57 UTC values (enabled both /
    disabled both / self-use both / remote inactive both as reported in section
    8); no newer physical read occurred in this run.
  * `0x1062` CT ratio is the only targeted register recently re-acquired:
    `[40]` on both (timestamps above); `0x1060` remains the older 2026-12-12
    successful exception observation because the running service's `pcc_source`
    exception is disabled.

## T6. Updated targeted register matrix (new observations vs stored evidence)

| Parameter | Address | ARI raw / decoded | Labor raw / decoded | Mask status | Qualification | Difference |
|---|---:|---|---|---|---|---|
| PCC power bias | `0x1069` | — / — (not executed; old mask clear on both) | — / — (not executed; old mask clear on both) | Config-battery mask `0x0000000407FFFFFF` declares unsupported both; original mask preserved | Documented V1.22 row 569 I16 ×1 W −300…300; read-only exception authorized in this milestone but blocked; no value inferred | Unknown / unavailable |
| PCC purchase control enable | `0x106A` | — / — | — / — | Mask unsupported both | Documented row 570 U16 0/1; exception authorized, blocked | Unknown / unavailable |
| PCC purchase power limit | `0x106B` | — / — | — / — | Mask unsupported both | Documented row 571 U16 ×100 W; exception authorized, blocked | Unknown / unavailable |
| PCC sample mode | `0x1060` | `[1]` → 1 (stored 2026-12-12 16:50:41 UTC; no new read) | `[0]` → 0 (same date) | Mask bit clear both; existing reviewed exception | Confirmed stored configuration difference; latest 2026-12-14 scheduled attempts skipped as exception disabled; not proof of meter presence/health | **Confirmed difference**; current re-confirmation blocked |
| CT ratio | `0x1062` | `[40]` → 40 (re-acquired 2026-12-14 16:39:35 UTC) | `[40]` → 40 (re-acquired 2026-12-14 15:57:30 UTC) | Mask-supported both | Recent stored confirmation; inverter setting only, not physical CT proof | **Confirmed identical** |
| EPS control | `0x1029` | — / — | — / — | Config-basic mask supports both; not acquired | Documented row 512 enum 0/1/2; blocked | Unknown / unavailable |
| Input channel 0–3 | `0x1011–0x1014` | — / — | — / — | ARI basic mask supports all four (`[16895,25598,30,65535]`); Labor supports `0x1011/1013/1014`, `0x1012` clear (`[16895,25598,26,65535]`) | Documented row 503; blocked; no Labor exception introduced | Capability difference at `0x1012`; values unknown |
| Core capability mask | `0x2000` | — / — | — / — | Not yet acquired | Documented row 725 / 2021 PDF; blocked | Unknown |
| Country code | `0x2004` | — / — | — / — | Requires valid `0x2000` mask; not acquired | Documented row 726; raw code mapping unresolved; blocked | Unknown |
| Safety/grid profile version | `0x2005` | — / — | — / — | Requires valid `0x2000` mask; not acquired | Documented row 727; encoding unresolved; blocked | Unknown |
| Feed-in mode / export limit | `0x1023/0x1024` | `[0]` / `[0]` (stored 2026-12-11) | `[0]` / `[0]` (stored 2026-12-11) | Supported both | Existing stored evidence; no newer refresh | Identical disabled/0 W |
| Unbalanced Support / Parallel | `0x1038` / `0x1035` | `[1]` / `[0]` | `[1]` / `[0]` | Supported both | Existing stored evidence; no newer refresh | Identical |
| BMS protocol / max currents | `0x1046/104B/104C` | `[11]` / `[3500]` / `[3500]` → BTS 5K / 35 A / 35 A | `[11]` / `[1400]` / `[1400]` → BTS 5K / 14 A / 14 A | Mask-supported (config-battery) | Recently refreshed 2026-12-14 metadata/diagnostics | Protocol same; current limits differ |
| DOD / EOD | `0x104D/104E` | `[80]` / `[80]` | `[90]` / `[90]` | Mask-supported both | Stored 2026-12-11; no newer refresh | Confirmed stored difference |
| Remote power and setpoints | `0x1105–0x1110` | `[0]`, `[1000]`, `[1000]`, `[0]`, `[100]`, `[0]` | same | Mask-supported both | Stored 2026-12-11; no newer refresh | Identical; remote inactive, self-use both |

New physical differences: **none newly readable** in this run because execution
was blocked. Confirmed similarities from recent stored evidence: CT ratio 40
both; BMS protocol 11 both; unchanged disabled/identical control settings from
2026-12-11. Confirmed stored difference remains PCC sample mode (`1` vs `0`),
plus previously documented firmware/protocol, battery config/BMS/state and
capability-mask differences. Capability-mask contradictions preserved:
`0x1060/0x1069–0x106B` remain declared unsupported in original masks while
`0x1060` has a prior readable value under explicit exception; no mask bits were
rewritten and no successful future exception read will be promoted to validated
semantics automatically.

## T7. Updated hypothesis assessment (ordered by current priority)

1. **PCC sample mode (`0x1060`)**
   * Supporting: confirmed stored difference ARI 1 (meter) vs Labor 0 (not
     used); manual connects Unbalanced Support/feed-in limitation to the
     supplied three-phase smart meter/phase correlation; Labor PCC registers
     remain nonzero under mode 0, leaving source provenance unresolved.
   * Contradicting: mode 0 is not meter absence; both have operator-confirmed
     CHINT meters; stored `0x1060` is from 2026-12-12, not freshly reacquired
     (running exception disabled); no communication fault observed.
   * Uncertainty: whether mode 0 disables meter sampling or changes internal
     regulation source/phase compensation on these firmware builds; current
     value confirmation needed.
   * Relationship: plausible source/feedback difference for active-power and
     per-phase regulation.
   * Verification: future bounded probe of `0x1060/0x1062` when ownership
     available; passive CHINT capture/Emonio comparison; only with separate
     authorization, controlled Labor mode 0 vs 1 test under identical
     electrical conditions.

2. **PCC power bias (`0x1069`)**
   * Supporting: documented total-power calibration ±300 W; a bias of ~100 W
     is the same order as the observed Emonio/SOFAR active-power discrepancy;
     masks declare unsupported but mask clear bits have been contradicted
     before (`0x1060`), and this milestone explicitly authorizes an exception.
   * Contradicting: value never read; no evidence bias is nonzero or active;
     default likely zero; feed-in limitation/remote control inactive.
   * Uncertainty: actual word; whether calibration/offset affects regulation
     when feed-in limitation is disabled; whether unsupported addresses answer
     meaningfully.
   * Relationship: could shift total PCC target/interpretation by up to
     ±300 W if nonzero and active, but semantics are unconfirmed.
   * Verification: execute `0x1069/3` grouped read under exclusive ownership;
     fallback individual only on Modbus exception; compare candidate bias with
     Emonio/SOFAR phase/total P and PV/battery balances; never auto-subtract.

3. **PCC purchase control (`0x106A/0x106B`)**
   * Supporting: documented total purchase-power limit enable/value; could
     restrict grid import/battery charging or alter active compensation under
     certain targets; authorized exception.
   * Contradicting: both values/addresses never read; masks unsupported both;
     converter experiment is near-zero net PCC exchange rather than a purchase
     limit scenario; self-use mode and feed-in limitation disabled.
   * Uncertainty: enable state/limit value; actual effect when disabled or
     with total power target; firmware applicability.
   * Relationship: if enabled with a limit near observed exchange, could alter
     battery charging/active response; no evidence yet.
   * Verification: same grouped/fallback read; cross-check with manual V13.2
     §7.4.3 item 12 and documented total-power semantics; no writes.

4. **Input channel configuration (`0x1011–0x1014`)**
   * Supporting: ARI mask supports all four, Labor mask supports only
     `0x1011/1013/1014`; experimental converter feeds PV input instead of
     solar panels, so channel type/parallel configuration could affect
     MPPT/DC routing/derating and thus active compensation.
   * Contradicting: no values acquired; config_basic mask difference alone is
     not proof of differing active channel values; existing live PV1/PV2
     registers show ARI PV1 active (~331 V/~161 W) and Labor PV inputs at
     ~41 V/~100 V with zero power, already a major operating difference.
   * Uncertainty: actual channel-type words (0/1–127/128–255, parallel groups);
     whether channel configuration affects converter operating point or
     regulation; no documented MPPT algorithm details.
   * Relationship: plausible via DC input configuration/MPPT behavior, not
     established as per-phase AC compensation cause.
   * Verification: ARI `0x1011/4`; Labor `0x1011/1`, `0x1013/1`, `0x1014/1`
     only (never `0x1012`); document converter connection/input topology and
     correlated PV/MPPT behavior; do not infer algorithms from registers alone.

5. **Country/grid profile (`0x2004/0x2005`)**
   * Supporting: manual says safety parameter selects country/grid code and
     affects grid monitoring; V1.22 documents `0x2000` mask, `0x2004`
     country code, `0x2005` safety version; Austrian TOR Erzeuger profile
     applicability is unverified; profiles can differ per site.
   * Contradicting: no acquired profile data; both grid-connected state code 2
     with zero stored fault words; no evidence active compensation differs
     because of grid protection.
   * Uncertainty: mask support; raw codes; mapping of raw code to country/
     standard; Q(V)/PF profile implications.
   * Relationship: possible grid-support/reactive behavior influence, but
     currently speculative; do not invent country-code interpretations.
   * Verification: execute `0x2000/4` mask; only if valid and supported read
     `0x2004/1` and `0x2005/1`; report raw identifiers as raw until a
     manufacturer mapping table is obtained; compare LCD country code if safe.

6. **EPS configuration (`0x1029`)**
   * Supporting: documented enum 0/1/2; EPS interplay with Unbalanced Support
     is documented; the 2026-12-14 digital read was ARI `0`/Labor `1`, and
     operator LCD photographs dated 2026-12-19 physically confirm ARI EPS
     enabled; mask supports both.
   * Contradicting: all stored operating states are grid-connected code 2;
     EPS function should not by itself imply off-grid operation, and no
     off-grid/EPS transition was stored.
   * Uncertainty: current exact `0x1029` enum words on both (fresh read
     pending; ARI historical `0` is not current); whether EPS enable affects
     grid-tied per-phase behavior beyond state transition.
   * Relationship: possible mode/prerequisite difference; distinguish
     configuration from actual state (never infer off-grid from enabled flag).
   * Verification: bounded `0x1029/1` read; compare with same-cycle `0x0404`
     state observations and LCD status; no configuration writes.

7. **Effective Unbalanced Support**
   * Supporting: manual describes independent per-phase current response with
     supplied three-phase meter and correct phase wiring; ARI shows strong
     phase active-power imbalance (+28/−13/+61 W mean) under active converter;
     manual requires meter; ARI `0x1060=1` vs Labor `0x1060=0`.
   * Contradicting: stored `0x1038=1` on both; same 0/1 semantics; parallel
     control disabled both; no raw difference; unequal phase powers alone are
     not proof of the setting being active; no new read possible this run.
   * Uncertainty: effective firmware implementation, prerequisite error/app
     FAIL, interaction with PCC source mode and country profile; Labor lacks
     active converter excitation in retained data.
   * Relationship: plausible effective-control difference even with equal raw
     register value, especially combined with `0x1060`/firmware/prerequisite.
   * Verification: first match PCC mode/meter path and converter excitation;
     compare per-phase inverter P/I response; only under separate
     authorization test `0x1038` enable/disable state and inspect LCD/app
     status (never infer activation from unequal phase powers alone).

8. **Firmware/protocol differences**
   * Supporting: confirmed ARI `V120005`/`01.36` vs Labor `V112351`/`01.08`;
     AC/basic/battery masks differ; BMS firmware differs; V120005 changelog
     adds features/protections; capability implementation could differ.
   * Contradicting: no release note attributes phase/meter compensation changes
     to these versions; identical core register settings; no matched electrical
     condition evidence; version register identity anomaly persists.
   * Uncertainty: firmware-specific control algorithm/meter filtering/PCC
     source behavior; applicability of V120005/V112351 to inspected protocol
     documents.
   * Relationship: plausible background factor, not established cause.
   * Verification: matched converter/capacitor/battery steady-state runs on
     both; retain firmware/protocol per cycle; do not update/downgrade firmware.

9. **Meter/CT measurement behaviour**
   * Supporting: Emonio vs SOFAR ARI overlap differs ~1.21× in estimated S /
     current with non-uniform phase ratios (1.153/1.146/1.316); active-power
     difference ~116.7 W equivalent to ~1.07° at −6244 var; physical CT/PT/
     wiring/meter config unobserved; `0x1062=40` only configured ratio.
   * Contradicting: same CHINT DTSU666 model operator-confirmed both and same
     configured ratio 40; no active fault bits; differences could be different
     measurement boundaries rather than meter error.
   * Uncertainty: physical CT ratio/PT ratio/wiring mode/phase mapping/meter
     firmware/calibration/CT phase displacement; Emonio vs CHINT path identity.
   * Relationship: high sensitivity under Q~6.2 kvar and low PF; possible
     feedback/scaling error could shift active compensation.
   * Verification: physical boundary/phase audit; passive receive-only CHINT
     capture with authorization for `0x0003/0x0006/0x0007` and phase values;
     synchronized same-point comparison; never apply unvalidated correction.

10. **Battery regulation constraints**
    * Supporting: confirmed differences in config current 35 vs 14 A, DOD/EOD
      80/80 vs 90/90, diagnostic pack charge limit 2.66 vs 13.33 A, SOC
      32–33 % vs 87–88 %, temp 4 °C vs 22 °C, BMS version/cycles/alarm; low
      temperature protection feature documented in V120005.
    * Contradicting: ARI already charged ~78 W (92.8 % positive samples) while
      active; actual currents ~0.2 A far below limits; Labor no converter
      excitation; both SOCs above discharge thresholds; protection words zero;
      dynamic BMS authority unverified.
    * Uncertainty: dynamic BMS limits over time, temperature/SOC derating at
      higher converter power, matched SOC/temperature comparison.
    * Relationship: likely secondary at ~160 W, potentially relevant at high
      power/low temperature or battery full; SOC/temp state already confounds
      retained comparison.
    * Verification: log battery/BMS limits, SOC/temp, charge power during
      matched converter power steps; compare at similar conditions if safe;
      no battery setting changes.

## T8. Remaining uncertainties / limitations after this follow-up

* Physical acquisition of all Priority-1 through Priority-5 registers and the
  optional Priority-6 refresh remains **unexecuted** because the operational
  service holds exclusive ownership. No raw words from `0x1069–0x106B`,
  `0x1029`, `0x1011–0x1014`, `0x2000/0x2004/0x2005` were obtained in this run.
* `0x1060` remains a stored difference from 2026-12-12; it was not re-confirmed
  on 2026-12-14 because the running service's exception flag is disabled.
* `0x1062` was recently re-confirmed 40 on both (ARI 16:39:35 UTC, Labor
  15:57:30 UTC).
* The source of Labor's nonzero PCC registers under mode 0, effective
  Unbalanced Support implementation, physical CT/meter path and phase-angle
  scaling, country/grid profile, EPS configuration, input-channel config and
  battery/BMS constraints remain open.
* The retained electrical window still lacks comparable active converter
  excitation at Labor, so the primary regulation question remains unresolved
  until matched conditions or independent control-system evidence are obtained.

## T9. Recommended next experimental step

1. Obtain separate operator authorization to make exclusive ownership available
   for the bounded probe (for example, a planned service stop/restart with the
   new probe, or an approved in-service request-queue mechanism; no such
   restart or service change was performed here). Then run the exact bounded
   command in T3 and archive the private ledger.
2. Interpret results per the distinction rules in the prompt: documented
   semantics vs raw words vs decoded candidate vs mask status vs firmware
   applicability vs semantic qualification; keep any mask-unsupported success
   explicitly labelled and never automatically promote it to validated truth.
3. If `0x1069` is nonzero/different, compare candidate bias against stored
   mean PCC/Emonio/inverter/PV/battery powers and phase powers as research
   evidence only; do not subtract or calibrate any stored measurement.
4. If `0x106A/0x106B` indicate purchase control disabled/enabled/limit, map to
   manual §7.4.3 item 12 and assess whether the observed near-zero PCC target
   could be affected; do not change the setting.
5. Establish physical meter/CT boundaries and passive CHINT evidence, then run
   the matched converter/capacitor/battery steady-state comparison procedure
   from section 16 on both installations.

---

# Executed targeted regulation-register investigation (2026-12-14 17:12–17:14 UTC)

Operator authorization for a controlled temporary stop/restart was granted.
The previously blocked bounded probe was executed successfully under exclusive
ownership, the original operational service was restored immediately, and
normal monitoring is active. The earlier "not executed" entries in T4/T6 are
superseded by the actual results below; the historical blocker narrative is
retained to preserve provenance.

## T10. Service interruption, execution and restoration

* Preflight verified one operational service: PID `79507`, cwd
  the local repository root, command
  `.venv/bin/python -m ari_sofar.cli --config <repository-root>/config.toml serve`,
  configuration hash
  `ef13aa68a26be2e30918757440bde7dc63ed25b2b7b59e4a465ffc32095926b3`;
  both devices `requested=true, actual=online`; schema 8; retention 6 h.
  No other local acquisition process was present; the operator confirmed no
  other workstation was communicating with either logger.
* Graceful termination used verified PID `79507` and `SIGTERM` only; no
  force-kill, lock deletion or unrelated process action. Stop requested
  `2026-12-14T17:12:21.498613+00:00`, service exit observed
  `17:12:51.320295+00:00`, exclusive ownership verified
  `17:12:51.349065+00:00`.
* Probe executed `17:13:01.307Z`–`17:13:05.632Z` (4.325 s), ledger written to
  private `/tmp/opencode/regulation-ledger.json` (not committed).
* Original service relaunched `17:13:05.635Z`; API ready `17:13:06.159Z`.
  Actual measured gaps between last completed cycle before stop and first
  completed cycle after restart: **ARI 16.394 s**
  (`17:12:50.574`→`17:13:06.968`), **Labor 16.854 s**
  (`17:12:50.534`→`17:13:07.388`).
* After restart, a real integration defect was discovered: `/api/v1/devices`
  returned HTTP 500 because the new structured research payload reused
  `parameter_id=pcc_measurement_source_mode` while the existing reader assumed
  a scalar `value_json`. This was corrected narrowly in
  `EvidenceQueries._metadata_value` (unwrap matching structured
  `fields[parameter_id].decoded_candidate` while preserving raw words and
  legacy scalar behavior) with a regression test. No calculation, register or
  mask semantics were changed.
* Minimal second controlled restart to load the fix: stop requested
  `17:13:49.232532+00:00`, graceful exit `17:14:21.657985+00:00`, new service
  PID `138610`, API ready `17:14:22.221434+00:00`. Actual measurement gaps:
  **ARI 1.023 s**, **Labor 2.083 s**. `/api/v1/devices` now returns HTTP 200
  with fresh PCC-source values.
* Final restoration verification: exactly one operational owner (PID `138610`),
  original command/cwd/config unchanged, both devices online and recording
  fresh successful cycles, API version/devices/storage endpoints available,
  DB schema remained 8, retention policy remained 6 h, config hash unchanged,
  acquisition-state sidecar remained both `true`. No private configuration
  change was made.

## T11. Actual executed request ledger and response counts

Ledger metadata: `function_code=3`, catalogue
`sofar_g3_aux_122_research@0.6.0-candidate7`, decoder
`ari-sofar-targeted-research/0.1.0`.

| Device | Snapshot ID | Kind/status | Executed FC03 requests | Successes | Communication exceptions | Modbus exceptions | Skipped |
|---|---|---|---:|---:|---:|---:|---:|
| `inverter_home` | `ad936b1f-1493-480d-93a3-c7d2f76448be` | `targeted_regulation_research` / `completed` | 23 | 23 | 0 | 0 | 0 |
| `inverter_lab` | `cce1d9cd-a270-44d3-8758-0487b4eabefa` | `targeted_regulation_research` / `partial` | 25 | 25 | 0 | 0 | 1 (`0x1012` unsupported_by_mask) |
| **Total** | | | **48** | **48** | **0** | **0** | **1** |

No retries and no `0x1069` individual fallbacks were needed: the grouped
`0x1069/3` request returned success on both devices. Request latencies were
about 56–117 ms; total probe duration 4.325 s; no communication instability
observed.

Exact acquisition times (request→response UTC) and raw words for the targeted
registers:

| Address | Parameter | ARI request→response, raw words, mask/qualification | Labor request→response, raw words, mask/qualification |
|---:|---|---|---|
| `0x1069/3` | PCC bias / purchase enable / purchase limit | `17:13:01.428321`→`17:13:01.502368`; raw `[0,0,0]`; fields raw `[0]` I16→`0 W`, `[0]` U16→`0` `purchase_power_limit_disabled`, `[0]` U16×100→`0.0 W`; mask `declared_unsupported`; exception applied; semantic `documented_unverified` | `17:13:03.124335`→`17:13:03.221031`; raw `[0,0,0]`; same decoded candidates `0 W`, `0` `purchase_power_limit_disabled`, `0.0 W`; mask `declared_unsupported`; exception applied; semantic `documented_unverified` |
| `0x1060/1` | PCC sample mode | `17:13:01.506501`→`17:13:01.572405`; raw `[1]`; decoded `1` `meter`; mask `declared_unsupported`; exception applied | `17:13:03.224870`→`17:13:03.320601`; raw `[0]`; decoded `0` `not used`; mask `declared_unsupported`; exception applied |
| `0x1062/1` | CT ratio | `17:13:01.576663`→`17:13:01.653729`; raw `[40]`; decoded `40`; mask `declared_supported` | `17:13:03.325340`→`17:13:03.411345`; raw `[40]`; decoded `40`; mask `declared_supported` |
| `0x1029/1` | EPS control | `17:13:01.658965`→`17:13:01.724096`; raw `[0]`; decoded `0` `emergency_power_supply_disabled`; mask `declared_supported` | `17:13:03.415891`→`17:13:03.501877`; raw `[1]`; decoded `1` `emergency_power_supply_enabled_no_cold_start`; mask `declared_supported` |
| `0x1011/4` (ARI block) / individual Labor | Input channels 0–3 | `17:13:01.728098`→`17:13:01.807623`; raw `[128,0,1,2]`; channel0 `128` (battery input), channel1 `0` (unused), channel2 `1` (PV input), channel3 `2` (PV input); mask `declared_supported` | ch0 `17:13:03.506039`→`17:13:03.592103` raw `[128]` battery; ch1 `0x1012` **not requested** (`unsupported_by_mask`, raw `—`); ch2 `17:13:03.597700`→`17:13:03.692112` raw `[1]` PV; ch3 `17:13:03.695839`→`17:13:03.781231` raw `[2]` PV; masks `declared_supported` for read channels |
| `0x2000/4` | Core capability mask | `17:13:01.811694`→`17:13:01.878398`; raw `[57344,0,0,127]` = `0xE00000000000007F`; self-bits valid; supports `0x2004/0x2005`; fresh mask evidence | `17:13:03.784854`→`17:13:03.882017`; raw `[57344,0,0,127]` = `0xE00000000000007F`; identical |
| `0x2004/1` | Country code | `17:13:01.882528`→`17:13:01.939259`; raw `[3328]` = `0x0D00`; mask `declared_supported`; raw identifier only, mapping unresolved | `17:13:03.885946`→`17:13:03.981830`; raw `[3328]` = `0x0D00`; same |
| `0x2005/1` | Safety/grid profile version | `17:13:01.943007`→`17:13:02.010223`; raw `[1008]` = `0x03F0`; mask `declared_supported`; encoding unresolved | `17:13:03.985321`→`17:13:04.081520`; raw `[608]` = `0x0260`; mask `declared_supported`; encoding unresolved |

All successful observations remain semantic qualification
`documented_unverified` / read-only candidate; capability-mask status is
preserved beside each. Mask-unsupported zeros at `0x1069/0x106A/0x106B` and
`0x1060` are **readable but mask-unsupported** observations, not rewritten mask
bits and not automatically confirmed executable settings.

### T11.1 Priority-6 regulation configuration refresh (actual 2026-12-14 readings)

| Address | Parameter | ARI raw → decoded | Labor raw → decoded | Mask | Outcome |
|---:|---|---|---|---|---|
| `0x1023` | Feed-in limitation mode | `[0]` → `disabled` | `[0]` → `disabled` | supported | identical |
| `0x1024` | Export power limit | `[0]` → `0.0 W` | `[0]` → `0.0 W` | supported | identical |
| `0x1035` | Parallel control | `[0]` → `disabled` | `[0]` → `disabled` | supported | identical |
| `0x1038` | Unbalanced Support | `[1]` → `enabled` | `[1]` → `enabled` | supported | identical |
| `0x1046` | BMS protocol | `[11]` → `bts_5k` | `[11]` → `bts_5k` | supported | identical |
| `0x104B` | Max charge current config | `[3500]` → `35.0 A` | `[1400]` → `14.0 A` | supported | **different** |
| `0x104C` | Max discharge current config | `[3500]` → `35.0 A` | `[1400]` → `14.0 A` | supported | **different** |
| `0x104D` | DOD (on-grid) | `[80]` → `80 %` | `[90]` → `90 %` | supported | **different** |
| `0x104E` | EOD (off-grid) | `[80]` → `80 %` | `[90]` → `90 %` | supported | **different** |
| `0x1105` | Power control flags | `[0]` → bits all inactive | `[0]` → bits all inactive | supported | identical |
| `0x1106` | Active export limit | `[1000]` → `100.0 %` | `[1000]` → `100.0 %` | supported | identical |
| `0x1107` | Active import limit | `[1000]` → `100.0 %` | `[1000]` → `100.0 %` | supported | identical |
| `0x1108` | Reactive setpoint | `[0]` → `0.0 %` | `[0]` → `0.0 %` | supported | identical |
| `0x1109` | PF setpoint | `[100]` → `1.00 p.u.` | `[100]` → `1.00 p.u.` | supported | identical |
| `0x1110` | Energy storage mode | `[0]` → `self consumption` | `[0]` → `self consumption` | supported | identical |

ARI refresh requests ran `17:13:02.014680`–`17:13:03.100269`;
Labor ran `17:13:04.085249`–`17:13:05.593728`; all 30 refresh requests were
successful.

## T12. Findings by register / decision relevance

### PCC power bias (`0x1069`)

Both devices returned raw `[0]` (I16 → `0 W`) via the successful grouped
`0x1069/3` request, with original mask status `declared_unsupported` and the
explicit research exception recorded. **There is no observed ARI/Labor
difference at this register.** It is a readable but mask-unsupported zero:
this could be a genuine value zero, a placeholder, or a mask-unsupported zero;
it cannot be declared a confirmed calibration value or confirmed active
setting without further semantic validation. If it were a confirmed zero bias,
it could not explain a difference between sites; no correction or subtraction
is applied. If it is a placeholder while the mask bit is misleading, its true
calibration semantics remain unresolved.

### PCC purchase control (`0x106A/0x106B`)

Both returned raw `[0]`/`[0]` in the grouped read: enable candidate `0`
(`purchase_power_limit_disabled`), limit candidate `0.0 W` (×100 W), with
mask `declared_unsupported`. **No observed difference.** As mask-unsupported
zeros these cannot be treated as confirmed disabled/zero settings; however
there is no evidence of a purchase-control difference that could explain the
regulation difference, and no import-limit/battery-charging restriction is
demonstrated. No setting was changed.

### PCC sample mode (`0x1060`) and CT ratio (`0x1062`)

Freshly re-confirmed at 17:13 UTC: **ARI `[1]` = power meter; Labor `[0]` =
not used**; both mask-unsupported exception reads preserved with original mask
`0x0000000407FFFFFF`. `0x1062` freshly returned `[40]` on both under
mask-supported status. Mode 0 remains not proof of meter absence, and both
still have operator-confirmed CHINT DTSU666 meters. This remains a confirmed
configuration difference and a plausible regulation-source/prerequisite
candidate.

### EPS configuration (`0x1029`)

Historical 2026-12-14 read, freshly acquired and mask-supported at that time:
**ARI raw `[0]` = emergency power supply disabled; Labor raw `[1]` = enabled
without cold start.** This is superseded for ARI by operator LCD photographs
dated 2026-12-19 confirming ARI EPS enabled (fresh digital enum pending); do
not present ARI `0x1029=0` as current. This was a newly
confirmed configuration difference. It is not evidence that Labor is currently
off-grid: all stored operating states remain grid-connected code 2. Because
the manual documents interaction between EPS mode and Unbalanced Support
startup/preconditions, this difference increases the relevance of the EPS /
effective Unbalanced Support hypothesis, without establishing causality. No
EPS setting was modified.

### Input channel configuration (`0x1011–0x1014`)

* ARI contiguous read raw `[128, 0, 1, 2]`: channel0 = 128 (battery input),
  channel1 = 0 (unused), channel2 = 1 (PV input), channel3 = 2 (PV input).
* Labor: channel0 `[128]` battery input, channel2 `[1]` PV input, channel3
  `[2]` PV input; channel1 `0x1012` **not requested** because Labor mask
  declares it unsupported (`unsupported_by_mask`, raw `—`).
* Among all read channels, the raw values are **identical**. No confirmed
  input-channel configuration difference was observed; ARI channel1 is unused
  and Labor channel1 remains unavailable. Raw values do not establish MPPT
  algorithms; the experimental converter connection/topology remains a
  separate operating difference.

### Country and safety profile (`0x2000/0x2004/0x2005`)

* Core mask identical on both: raw `[57344,0,0,127]` =
  `0xE00000000000007F`; self-bits valid; `0x2004` and `0x2005` supported.
* Country code raw `[3328]` = `0x0D00` on **both** devices; raw identifier is
  identical. No inspected documentation maps this value to a country/grid
  standard; mapping remains unresolved and no interpretation is invented.
* Safety/grid-profile version raw `[1008]` (`0x03F0`) ARI vs `[608]` (`0x0260`)
  Labor: **newly confirmed raw difference**. Encoding/applicability is
  unresolved; it may correlate with firmware/safety-package generations and
  could affect grid-related behavior, but no causal link to active phase
  compensation is established.

### Refreshed similarities and differences

Refreshed configuration confirms: feed-in limitation still disabled on both;
export power limit still 0 on both; parallel control disabled on both;
Unbalanced Support still enabled on both; BMS protocol BTS 5K on both;
energy storage self-use on both; remote active/reactive controls inactive and
setpoints default on both. Confirmed persistent differences remain max
charge/discharge configured current 35 A vs 14 A and DOD/EOD 80/80 vs 90/90.
No previously observed configuration similarity changed.

## T13. Updated comparative register matrix (new rows)

| Parameter | Address | ARI raw → decoded candidate | Labor raw → decoded candidate | Mask status | Qualification | Difference |
|---:|---|---|---|---|---|---|
| PCC power bias | `0x1069` | `[0]` → `0 W` | `[0]` → `0 W` | declared unsupported both; exception applied both | Readable mask-unsupported zero; semantic status `documented_unverified`; not confirmed disabled/calibrated | **No value difference observed**; semantics unresolved |
| PCC purchase-control enable | `0x106A` | `[0]` → `0` `purchase_power_limit_disabled` | `[0]` → same | declared unsupported both; exception applied both | Readable mask-unsupported zero; not confirmed setting | No value difference observed |
| PCC purchase power limit | `0x106B` | `[0]` → `0.0 W` | `[0]` → `0.0 W` | declared unsupported both; exception applied both | Readable mask-unsupported zero; not confirmed setting | No value difference observed |
| PCC sample mode | `0x1060` | `[1]` → `1` meter | `[0]` → `0` not used | declared unsupported both; exception applied both | Freshly acquired 2026-12-14 17:13; documented candidate | **Confirmed difference** |
| CT ratio | `0x1062` | `[40]` → 40 | `[40]` → 40 | supported both | Freshly acquired 2026-12-14 17:13 | Confirmed identical |
| EPS control | `0x1029` | `[0]` → disabled | `[1]` → enabled no cold start | supported both | Freshly acquired 2026-12-14 17:13; enum documented; state code still grid-connected | **New confirmed difference** |
| Input channel 0 | `0x1011` | `[128]` → battery input | `[128]` → battery input | supported both | Fresh 2026-12-14 17:13; raw semantics documented | Identical |
| Input channel 1 | `0x1012` | `[0]` → unused | — | ARI supported; Labor unsupported | Labor not requested/no raw; ARI fresh | Not comparable |
| Input channel 2 | `0x1013` | `[1]` → PV input | `[1]` → PV input | supported both | Fresh | Identical |
| Input channel 3 | `0x1014` | `[2]` → PV input | `[2]` → PV input | supported both | Fresh | Identical |
| Core capability mask | `0x2000` | `[57344,0,0,127]` = `0xE00000000000007F` | same | fresh mask valid | Fresh | Identical |
| Country code | `0x2004` | `[3328]` → `0x0D00` raw | `[3328]` → `0x0D00` raw | supported both | Fresh; mapping unresolved | Identical raw |
| Safety profile version | `0x2005` | `[1008]` → `0x03F0` raw | `[608]` → `0x0260` raw | supported both | Fresh; encoding/applicability unresolved | **New confirmed raw difference** |
| Priority-6 settings | various | unchanged as T11.1 | unchanged except battery current/DOD/EOD | supported | Fresh refresh 2026-12-14 17:13 | Similarities confirmed; battery config differences persist |

## T14. Newly confirmed differences and similarities

**Newly confirmed differences (fresh physical reads):**

1. `0x1029` EPS configuration (2026-12-14 digital): ARI `[0]`, Labor `[1]`
   (enabled no cold start). **Correction 2026-12-19:** ARI EPS is physically
   confirmed enabled by operator LCD photographs; the ARI `0` reading is
   historical only and fresh enum is pending. Labor remains pending fresh read.
2. `0x2005` safety/grid-profile version raw: ARI `1008`, Labor `608`.

**Previously confirmed differences re-confirmed/active:**

* `0x1060` PCC sample mode `1` vs `0`.
* `0x104B/0x104C` configured max charge/discharge current `35 A` vs `14 A`.
* `0x104D/0x104E` DOD/EOD `80/80 %` vs `90/90 %`.
* Firmware/protocol and capability-mask differences remain from prior
  sections (not re-read by this bounded plan beyond refreshed settings).

**Newly confirmed similarities (fresh physical reads):**

* `0x1069=0`, `0x106A=0`, `0x106B=0` raw on both (readable mask-unsupported
  zeros; no observed value difference).
* `0x1062=40` both; `0x1011=128`, `0x1013=1`, `0x1014=2` both; `0x2000` mask
  identical; `0x2004=3328` raw both.
* Refreshed `0x1023/0x1024/0x1035/0x1038/0x1046/0x1105–0x1110` identical as
  listed in T11.1.

**Capability-mask contradictions preserved, not rewritten:** `0x1060/0x1069/
0x106A/0x106B` remain declared unsupported in original masks yet returned
successful responses under the explicitly authorized bounded exceptions.
`0x1012` remained unsupported on Labor and was skipped without a request.
Mask-unsupported zeros at `0x1069–0x106B` are not promoted to confirmed
settings.

## T15. Revised ranked hypotheses

1. **PCC sample mode (`0x1060`)** — freshly confirmed ARI meter vs Labor not
   used; documented smart-meter/phase prerequisite for Unbalanced Support;
   plausible regulation-source difference. Still no controlled mode A/B or
   meter-path proof. Verify with passive CHINT capture/Emonio and authorized
   A/B only under identical conditions.
2. **PCC power bias (`0x1069`)** — freshly read `[0]` on both; no value
   difference; mask-unsupported zero cannot be assumed confirmed zero/active
   calibration. Thus it does **not** support a site-difference explanation
   from the observed raw words, though mask semantics remain unresolved. No
   correction applied.
3. **PCC purchase control (`0x106A/0x106B`)** — freshly read `[0,0]` on both;
   no observed difference and no demonstrated import/charging restriction;
   mask-unsupported zeros remain unconfirmed settings; lower explanatory
   support.
4. **Input channel configuration (`0x1011–0x1014`)** — readable channels
   identical (`128` battery, `1`/`2` PV); ARI `0x1012=0` unused vs Labor
   unavailable; no confirmed readable-value difference. Converter excitation
   at ARI vs absent Labor remains an operating-condition difference, not a
   configured channel-value difference.
5. **Country/grid profile (`0x2004/0x2005`)** — country raw identical
   (`3328`); safety profile raw differs (`1008` vs `608`), newly confirmed.
   Mapping/encoding unresolved; possible firmware/grid-profile relevance but
   no causal link to per-phase active compensation established.
6. **EPS configuration (`0x1029`)** — 2026-12-14 digital difference was ARI
   `0` vs Labor `1`; **2026-12-19 operator LCD photographs confirm ARI EPS
   enabled**, superseding ARI `0` as current (fresh enum pending). Manual links
   EPS and Unbalanced Support startup; all stored state observations remain
   grid-connected, so this is not proof of off-grid operation. Increased
   priority for effective-control testing; no setting changed.
7. **Effective Unbalanced Support** — `0x1038=1` on both still; same
   prerequisite uncertainty; newly discovered EPS and PCC-mode differences
   could affect effective prerequisites/behavior; unequal ARI phase powers
   remain observational evidence, not proof of activation. Verify with
   matched conditions/state and authorized state comparison.
8. **Firmware/protocol differences** — unchanged confirmed `V120005`/`01.36`
   vs `V112351`/`01.08`; new safety-version difference may correlate with
   firmware/safety package, but no algorithm causality proven.
9. **Meter/CT measurement behaviour** — fresh `0x1060/0x1062` confirm mode
   difference and same configured CT ratio 40; physical CT/PT/wiring and
   Emonio/SOFAR ~21 % discrepancy remain unresolved; phase-angle sensitivity
   still material under ~−6.2 kvar.
10. **Battery regulation constraints** — refreshed differences (35 vs 14 A,
    DOD/EOD 80 vs90) confirmed; ARI already charged ~78 W at 4 °C/33 % SOC;
    no evidence this limited the ~160 W experiment; battery state remains a
    confound for matched tests.

## T16. Actual monitoring interruption and restoration confirmation

* First interruption (probe execution): stop requested 17:12:21.499 UTC;
  measurement gaps ARI **16.394 s**, Labor **16.854 s**; probe succeeded in
  4.325 s; original service API restored `17:13:06.159` UTC.
* Second interruption (required API integration defect correction): stop
  requested 17:13:49.233 UTC; measurement gaps ARI **1.023 s**, Labor
  **2.083 s**; fixed service API ready `17:14:22.221` UTC. Total elapsed from
  first stop request to final restored API was 120.723 s, but actual
  per-device acquisition gaps were the smaller figures above.
* Both restarts were graceful; no lock files deleted, no forced kill, no
  unrelated process touched, no duplicate ownership.
* Final service: exactly one owner PID `138610`, original command/config/cwd;
  both devices `requested=true actual=online`; fresh successful cycles
  recorded (confirmed beyond 17:14:30 UTC); `/api/v1/version`,
  `/api/v1/devices`, `/api/v1/storage` available (devices now 200 with fresh
  PCC-source values); schema 8; retention 6 h; config hash unchanged.

## T17. Software/test/git note for executed follow-up

* Actual software defect found during restoration: structured targeted
  research payloads collided with scalar legacy PCC-source metadata readers,
  causing `/api/v1/devices` HTTP 500. Corrected narrowly in
  `EvidenceQueries._metadata_value`; regression test added; no version
  increment/tag created.
* No electrical calculations, raw words, masks or settings were modified.
* Full offline regression including the existing browser suites after the fix:
  **549 passed, 6 skipped** in 526.89 s (537 baseline + 11 targeted probe tests
  + 1 structured-payload metadata regression test).
* The private full ledger remains outside Git at
  `/tmp/opencode/regulation-ledger.json`; this document contains sanitized
  technical values and timestamps sufficient to reproduce interpretation.

---

# EPS experiment and PCC regulation-source investigation (2026-12-14 17:00–18:05 UTC analysis)

This milestone is research/documentation only. No inverter register was written,
no EPS/Unbalanced/feed-in/meter setting was changed by this project, no service
interruption was performed, retention was unchanged, and no existing
operational measurement was modified or deleted. The operator performed the EPS
configuration change manually.

## E1. Evidence preservation (private, outside Git)

Because operational retention is 6 h, the ARI electrical evidence was exported
read-only on 2026-12-14 at 18:05:15 UTC into the ignored private local research
dataset `.private-evidence/eps-20261214/` (not committed):

* `ari_cycles_1630_1805.jsonl.gz` — 5,463 cycles, 16:30:00–18:05:30 UTC.
* `ari_blocks_1630_1805.jsonl.gz` — original raw block responses/timings for
  those cycles.
* `ari_measurements_1630_1805.jsonl.gz` — 206,847 measurement rows with exact
  timestamps, original words, decoded values, units, qualifications,
  catalogue/decoder identities, block/cycle IDs and device ID.
* `ari_auxiliary_evidence.json` — ARI auxiliary snapshots/blocks/values
  including configuration and diagnostics in the retained period.
* `emonio_2026-12-14T161933Z/` — preserved copy of the locally available
  29-record Emonio recording (16:19:35–16:21:55 UTC).
* `analyze_eps.py` — private read-only analysis helper for arbitrary
  `--transition T` windows (5/10/15 min, 60 s stabilization exclusion, gap-aware
  time weighting/integration; no interpolation).

The operational database was opened `mode=ro` with `PRAGMA query_only=ON`; no
retention, database row, configuration or service state was changed.

## E2. EPS digital confirmation and bounded activation time

Stored auxiliary evidence was inspected for `0x1029` (`eps_control`, U16,
documented 0 = EPS disabled, 1 = EPS enabled without cold start, 2 = EPS enabled
with cold start):

| Observation | Device | Raw word | Decoded candidate | Timestamp (response UTC) | Snapshot/status |
|---|---|---|---:|---|---|
| Previously acquired last known value | ARI | `[0]` | `0` `emergency_power_supply_disabled` | 2026-12-14 17:13:01.724096 | `targeted_regulation_research`, completed, mask-supported |
| Previously acquired | Labor | `[1]` | `1` `emergency_power_supply_enabled_no_cold_start` | 2026-12-14 17:13:03.501877 | same kind, partial due unrelated `0x1012` mask skip |

* **Latest digitally acquired ARI EPS value:** `0x1029=[0]` disabled at
  **2026-12-14 17:13:01.724 UTC**.
* **Last known disabled observation:** the same 17:13:01.724 UTC reading.
* **First known enabled observation:** **none in stored evidence**. No
  acquisition after 17:13 UTC read `0x1029` again; the operator's manual enable
  is therefore operator-reported, not yet digitally confirmed.
* **Earliest possible activation:** strictly after **2026-12-14 17:13:01.724
  UTC** (bounded below by the last disabled digital observation).
* **Latest possible activation:** not digitally bounded. Under the operator's
  report that EPS was enabled during the 17:00:12–18:00:12 UTC experimental
  period, the operator-implied upper bound is **≤ 2026-12-14 18:00:12 UTC**;
  this upper bound is operator reference context, not a local Modbus reading.
  No exact transition timestamp is invented.
* A fresh minimal read would use the existing ownership-protected probe once
  an additional service interruption is separately authorized:
  `.venv/bin/python tools/regulation_probe.py --config config.toml --confirm-exclusive-ownership --plans eps --ledger /tmp/opencode/eps-probe.json`
  (read-only; not executed in this milestone).

## E3. Before/after quantitative EPS analysis

Method: original 1 s stored measurements from the private export, not rolling
visualization values. Time-weighted mean uses step-hold weights over adjacent
valid acquisition timestamps with gaps >2 s excluded (no interpolation across
gaps); medians/standard deviation/min/max/percentiles are over valid samples;
integrated energy is trapezoidal over adjacent valid intervals with gaps >2 s
split/excluded; positive/negative/zero durations are time-weighted over valid
intervals. The operator screenshot trend used a trailing 60 s mean and was not
used as measurement evidence.

**Activation-time limitation:** because the exact EPS transition is unknown and
no enabled `0x1029` read exists, no single rigorously attributed before/after
split can be asserted. Two complementary analyses are reported:

1. **Representative equal-duration windows** (10 min) anchored to the
   operator-reported period and the last known disabled time: disabled
   `17:03:01.724–17:13:01.724` (entirely before the last disabled read) versus
   operator-reported late EPS-enabled phase `17:50:12–18:00:12` (activation
   timestamp unverified). Equal 5 min and 15 min windows were also calculated
   (see E3.2).
2. **Activation-time sensitivity** across every candidate transition minute in
   the feasible range after 17:13:01.724 UTC with 60 s stabilization exclusion,
   for 5/10/15 min equal windows. This tests whether any plausible transition
   time would show a sustained battery improvement.

### E3.1 Detailed 10-minute comparison

| Quantity | EPS disabled `17:03:01.7–17:13:01.7` | Operator-reported EPS-enabled late `17:50:12–18:00:12` | Absolute difference | Relative difference | Qualification |
|---|---:|---:|---:|---:|---|
| Battery current time-weighted mean (A) | 0.2194 | 0.2134 | −0.0060 | −2.74 % | Valid n 576/588; coverage 95.05 %/97.95 %; missing 29.71/12.70 s |
| Battery current median (A) | 0.22 | 0.20 | −0.02 | −9.09 % | Sample median |
| Battery current sd / min–max (A) | 0.1543 / −0.31…0.88 | 0.1793 / −0.48…0.87 | — | — | Unweighted sample dispersion |
| Battery current p05/p95 (A) | 0.01 / 0.46 | 0.00 / 0.513 | — | — | Percentiles |
| Battery power time-weighted mean (W) | 85.147 | 82.835 | −2.312 | −2.72 % | Charge positive; valid intervals 570.29/587.30 s |
| Battery power median / sd (W) | 80.0 / 61.69 | 80.0 / 71.25 | 0 / +9.56 | — | Sample dispersion |
| Battery power min–max (W) | −120…350 | −190…350 | — | — | Includes brief discharge samples |
| Battery power p05/p95 (W) | 0 / 180 | 0 / 200 | — | — | Quantized 10 W registers |
| Battery voltage mean (V) | 401.395 | 401.606 | +0.210 | +0.05 % | Valid n 576/588 |
| Battery SOC (%) | 33.0 constant | 33.0 constant | 0 | 0 | No step |
| Battery temperature (°C) | 4.0 constant | 4.0 constant | 0 | 0 | No step |
| Integrated signed battery energy (Wh, observed intervals) | 13.4606 (570.29 s) | 13.5085 (587.30 s) | +0.0479 | +0.36 % | Coverage differs; time-weighted power fell −2.72 %; no favorable accumulation |
| Battery positive / negative power duration (s) | 537.08 / 6.98 | 519.45 / 13.97 | −17.63 / +6.99 | — | Time-weighted within valid intervals |
| Charging current limit (`0x0644`, diagnostic) | `[266]` → 2.66 A | latest observed 2026-12-14 17:15:21 UTC `[266]` → 2.66 A | 0 | 0 | Documented pack limit; dynamic BMS authority unverified; latest stored snapshot |
| Discharging current limit (`0x0645`) | `[1333]` → 13.33 A | same latest `[1333]` → 13.33 A | 0 | 0 | Same qualification |
| Configured max charge/discharge (`0x104B/104C`) | `[3500]/[3500]` → 35 A/35 A | same refreshed 17:13 UTC | 0 | 0 | Inverter-held configuration, not dynamic BMS limit |
| PV1 voltage mean (V) | 344.87 | 346.44 | +1.57 | +0.45 % | Valid n 576/588; p05/p95 304.7/386.3 → 317.6/372.9 |
| PV1 current time-weighted mean (A) | 0.4938 | 0.5299 | +0.0361 | +7.31 % | Gap-aware time-weighted valid samples 576/588 |
| PV1 power time-weighted mean (W) | 166.33 | 180.14 | +13.80 | +8.30 % | Median 170→180 W; p05/p95 160/170→170/190 W; PV2=0 |
| Total PV input power (W) | 166.33 | 180.14 | +13.80 | +8.30 % | PV1+PV2; same |
| Inverter AC total P mean (W) | 77.876 | 78.155 | +0.278 | +0.36 % | Median 80 both; p05/p95 −10/150 → −20/150 W |
| Inverter AC L1 P mean (W) | 31.573 | 38.843 | +7.270 | +23.0 % | Phase calibration/provisional |
| Inverter AC L2 P mean (W) | −15.551 | −25.187 | −9.635 | +62.0 % magnitude | Persistent negative L2; more negative |
| Inverter AC L3 P mean (W) | 59.549 | 64.283 | +4.734 | +7.95 % | Phase calibration/provisional |
| Inverter current L1/L2/L3 mean (A) | 1.0807 / 1.2298 / 1.3996 | 1.0328 / 1.2991 / 1.4106 | −0.048 / +0.069 / +0.011 | — | Charge direction not inferred |
| Inverter total reactive Q `0x0486` mean (var) | −0.0688 | −0.0334 | +0.0354 | — | ARI mask supported but resolution 10 var; median 0 both; qualified range −10…0 |
| Inverter phase imbalance max−min mean (W) | 75.135 | 89.741 | +14.605 | +19.4 % | Increase in unequal phase output |
| Inverter phase mean-absolute-deviation mean (W) | 28.591 | 34.137 | +5.546 | +19.4 % | Same |
| Inverter mixed-sign phase cycles | 61.1 % (576) | 85.4 % (588) | +24.3 pp | — | Same-cycle phase signs |
| PCC total P mean (W) | −0.666 | +2.105 | +2.772 | — | Near zero; median 0 both; p05/p95 −80/60 → −70/60 W |
| PCC L1/L2/L3 P mean (W) | −0.391 / +2.038 / −2.314 | +0.158 / +0.835 / +1.112 | +0.549 / −1.203 / +3.426 | — | Quantized 10 W; near zero |
| PCC currents L1/L2/L3 mean (A) | 7.522 / 7.860 / 7.651 | 7.646 / 7.871 / 7.745 | +0.123 / +0.011 / +0.094 | +1.64 / 0.13 / 1.23 % | Inverter PCC registers |
| Estimated PCC nonactive L1/L2/L3 mean (VA) | 1682.95 / 1734.68 / 1712.22 | 1721.74 / 1747.85 / 1760.82 | +38.78 / +13.17 / +48.60 | +2.30 / 0.76 / 2.84 % | Calculated estimate `N=√((U_INV·I_PCC)²−P_PCC²)`; same-block; unsigned; no signed Q |
| Estimated PCC unsigned `|Q|_est` phase sum (var) | 5129.85 | 5230.41 | +100.56 | +1.96 % | Unsigned magnitude estimate only; not signed reactive power |
| Estimated PCC apparent S phase sum (VA) | 5130.04 | 5230.59 | +100.55 | +1.96 % | Calculated estimate; not reported total S |
| PCC mixed-sign phase cycles | 0.0 % (576) | 0.85 % (588) | +0.85 pp | — | Quantized/near-zero phases |

Exact valid sample counts, missing-data durations and time-weighted positive/
negative durations for each quantity above follow the method; inverter/PCC
measurement channels generally have ~570–591 s valid duration of 600 s per
window (95–98.5 % coverage). The missing intervals are retained as missing, not
interpolated.

### E3.2 5-minute and 15-minute window checks

Same disabled reference ending at last known disabled 17:13:01.724 UTC versus
late operator-reported period ending 18:00:12:

| Window | Battery current mean pre→post (A) | Battery power mean pre→post (W) | Battery energy pre→post (Wh) | PV1 power pre→post (W) | Inverter total P pre→post (W) |
|---|---:|---:|---:|---:|---:|
| 5 min (`17:08:01.7–17:13:01.7` vs `17:55:12–18:00:12`) | 0.2137→0.2279 (+0.0142, +6.65 %) | 82.79→89.12 (+6.33) | 6.442→7.264 (+0.822) | 164.95→182.13 (+17.18) | 78.88→79.55 (+0.68) |
| 10 min (`17:03:01.7–17:13:01.7` vs `17:50:12–18:00:12`) | 0.2194→0.2134 (−0.0060, −2.74 %) | 85.15→82.83 (−2.31) | 13.461→13.508 (+0.048) | 166.33→180.14 (+13.80) | 77.88→78.15 (+0.28) |
| 15 min (`16:58:01.7–17:13:01.7` vs `17:45:12–18:00:12`; pre extends 2 min before screenshot start) | 0.2129→0.2124 (−0.0005, −0.24 %) | 82.61→82.39 (−0.22) | 19.829→20.193 (+0.364) | 167.21→179.59 (+12.38) | 78.37→79.37 (+1.00) |

The 5-min window's small positive battery-current difference (+0.014 A) tracks
a +17 W higher PV input and flips sign in the 10-min window (−0.006 A, −2.7 %)
and is essentially zero in 15-min (−0.0005 A, −0.24 %). The short-window
energy differences (0.05–0.82 Wh) are also affected by slightly different
coverage/missing intervals and PV excitation drift; they do not form a
consistent improvement.

### E3.3 Activation-time sensitivity (robust to unknown transition time)

For each candidate activation minute `T` after the last known disabled read
(17:13:01.724 UTC), excluding `[T, T+60 s]` stabilization, equal pre/post
windows were evaluated across the feasible range (export ends 18:05:00 UTC):

| Duration | Candidate splits tested | Quantity | Median after−before (p05…p95) | Min…max |
|---|---:|---|---:|---:|
| 5 min | 46 (17:14–17:59) | Battery current (A) | +0.003 (−0.031…+0.034) | −0.037…+0.041 |
| 5 min | | Battery power (W) | +1.03 (−12.47…+13.62) | −14.17…+16.99 |
| 5 min | | Battery energy (Wh) | +0.015 (−0.760…+1.139) | −1.048…+1.382 |
| 5 min | | PV1 power (W) | +1.26 (−3.40…+6.87) | −3.80…+7.39 |
| 10 min | 41 (17:14–17:54) | Battery current (A) | 0.000 (−0.015…+0.015) | −0.026…+0.020 |
| 10 min | | Battery power (W) | −0.06 (−5.98…+5.59) | −10.38…+7.86 |
| 10 min | | Battery energy (Wh) | +0.062 (−0.565…+1.162) | −1.210…+1.434 |
| 10 min | | PV1 power (W) | +3.24 (−1.29…+7.38) | −1.50…+7.47 |
| 15 min | 36 (17:14–17:49) | Battery current (A) | +0.004 (−0.021…+0.018) | −0.023…+0.019 |
| 15 min | | Battery power (W) | +0.96 (−8.43…+7.65) | −9.41…+7.78 |
| 15 min | | Battery energy (Wh) | +0.236 (−1.748…+2.066) | −1.894…+2.160 |
| 15 min | | PV1 power (W) | +3.57 (−0.62…+7.86) | −0.81…+8.20 |

Across **every** plausible activation timestamp in the feasible interval, the
battery current difference remains tiny (within approximately ±0.04 A for 5-min
windows and ±0.02 A for 10–15-min windows), battery power differences remain
randomly around zero (medians within ~1 W; 5–95 % ranges ~±6–14 W), and
integrated battery energy differences are under ~2 Wh over 5–15 min. PV input
power meanwhile increases with time (daylight/excitation drift) in late
windows; battery charging does not increase despite that higher PV input.

Inverter total AC active power remains stable (~78–79 W) and PCC total active
power remains near zero (median 0) in all windows. Phase compensation becomes
more unequal in the late window (L1 +7.3 W, L2 −9.6 W more negative, L3
+4.7 W; total unchanged; phase imbalance max−min +14.6 W, mixed-sign cycles
+24 pp; estimated PCC unsigned magnitude/currents slightly higher), but no
total output or battery charging gain accompanies it.

### E3.4 Numerical conclusion for the EPS experiment

**The operator's visual observation is numerically supported for the stored
17:00–18:05 UTC ARI data: EPS activation is not associated with any measurable
sustained increase in battery charging current, battery charging power, or
integrated battery energy under the available converter conditions.**
Battery current means are ~0.2 A before/after, battery power means ~83–85 W
before/after with a slight decrease in the 10-min comparison, integrated energy
is ~13.5 Wh per observed 10-min window with coverage-normalized difference
unfavorable/slightly negative, and no plausible unknown activation time yields
a sustained positive step. PV input was slightly higher in the late windows, so
the absence of battery-charging improvement is not explained by lower PV
excitation within these windows. This is an association/observation for this
single experiment with unknown exact transition time and not a universal claim
that EPS has no effect in other conditions. A fresh digital read of `0x1029`
and the exact transition timestamp remain required for definitive attribution.

Battery charging current limits were unchanged in available observations
(pack diagnostic snapshot 17:15:21 UTC: 2.66 A charge / 13.33 A discharge;
configured max 35 A/35 A refreshed 17:13 UTC), far above the ~0.2 A actual
current; SOC remained 33 %, battery temperature 4 °C. Thus the observed lack
of charging improvement is not explained by a changed configured/diagnostic
charging limit, though dynamic BMS limits are not continuously logged.

## E4. PCC sample mode `0x1060` — detailed documentation findings

### E4.1 Confirmed acquired observations

* ARI `0x1060` raw `[1]` → `1`, interpreted by V1.22/2021 documentation as
  `Electricity meter / 电表`.
* Labor `0x1060` raw `[0]` → `0`, interpreted as `not used / 不使用`.
* Both physically reconfirmed 2026-12-14 17:13 UTC under the explicit reviewed
  mask exception; original mask `config_battery_mask=0x0000000407FFFFFF`
  declares bit32 (`0x1060`) clear on both. Both answered stable values despite
  clear mask bit; mask bits preserved unchanged. `0x1062` CT ratio `[40]` on
  both under mask-supported status.

### E4.2 Official register terminology across documents

| Document / version | Address/name | Type/access | Documented values | Notes / uncertainty |
|---|---|---|---|---|
| SOFAR HYD-3PH and SOFAR-G3 Modbus Protocol 2021-10-14 (INTERNAL) | `0x1060` `PCCSampleMode`; "PCC power acquisition device configuration" | U16; table range 0–2; RW | 0 not used; 1 Electricity meter; 2 CT; 3 ARPC | Range field inconsistent with listed value 3; firmware applicability to 01.36/01.08 unproven |
| SOFAR G3 V1.22 3PH workbook, sheet 3 row 560 | `0x1060` `PCCSampleMode`; Chinese "PCC功率采集设备配置" / English "PCC power harvesting equipment configuration" | U16; range 0–2 (inconsistent); End-user; RW | 0 不使用 / not used; 1 电表 / Electricity meter; 2 CT; 3 ARPC; 4 采集器 / Collector | Adds collector mode 4; same address/name; protocol doc, not firmware release note |
| SOFAR Modbus-G3 Protocol V1.39 (March 2025), §5.3.3 | `0x1060` "PCC power acquisition device configuration" | U16; RW | Lists 1 Electricity meter; 2 CT; 3 ARPC; 4 Logger | Revision history does not list a change to `0x1060`; explicit 0 text absent in this table extract; CT ratio `0x1062` shown S16 range −9999…9999 vs V1.22 U16; semantics on V120005/V112351 not established by V1.39 |
| 2026-03-12 HYD 5–20KTL-3PH manual | No `PCCSampleMode` name/menu entry found | — | — | Menu structure still lists CT Calibration but no PCC sample-mode choice |

**Conclusion:** The register officially represents a **configurable PCC power
acquisition/sampling device selection** (source selector), not an acquired
electrical measurement and not explicitly an internal status flag. The
documents call it "device configuration" and mark it RW (End-user in V1.22).
It is documented as a setting; whether a read value reflects effective active
configuration or a stored/default shadow value is not guaranteed by the
documents. The exact option list differs slightly between 2021/V1.22/V1.39 and
between models; no evidence equates it to other models' binary "PCC Meter/CT"
switch without qualification.

### E4.3 What functions are documented to depend on it?

Some PCC acquisition functions are documented to need external measurement,
but the documents do **not** explicitly state for HYD 5–20KTL-3PH V120005/
V112351 that `0x1060` is the single switch consumed by every regulation loop:

* **Feed-in limitation** (§5.11/V1.22 0x1023): requires a power measurement
  device (CT or smart meter) and is disabled on both installations.
* **Unbalanced Support** (§7.4.3 item 11): manual explicitly requires
  conjunction with the supplied three-phase smart meter and correct phase
  correlation for independent per-phase output current response. ARI mode1 vs
  Labor mode0 is therefore a plausible prerequisite difference, but not proof
  that Labor's effective support is disabled.
* **Self-use/battery charging** (§7.3.1): manual says if export is not allowed,
  smart meter and/or CT plus feed-in limit must be installed/enabled; self-use
  uses PV/load/battery/grid balance and therefore needs grid information, but
  no explicit register-level statement maps `0x1060=0` to a particular fallback
  or to battery-charge derating.
* **PCC power bias `0x1069` / purchase control `0x106A/0x106B`**: manual calls
  `0x1069` calibration for PCC power calculation and `0x106A/B` total purchase
  power limit; this confirms PCC power is processed/calibrated/used against
  targets, but not whether Modbus PCC telemetry and control-loop input are the
  exact same filtered value. Both read raw `[0]` under mask-unsupported
  exception, no observed site difference.
* **Display vs control:** no inspected document guarantees that the Modbus PCC
  registers (`0x0488/0x0493/0x049E/0x04A9`, `0x0492/0x049D/0x04A8`, etc.) are
  identical to the values entering the current/phase control loop, or whether
  separate filtering/averaging/calibration is applied. Treat telemetry-control
  identity as unconfirmed.

### E4.4 Why does Labor return valid-looking PCC measurements with mode 0?

Confirmed observations and candidate explanations (not established):

1. **Mode 0 is "not used" for the selected external source, not proof of no
   measurement path.** Labor's PCC registers return ~6.7–6.9 A phase currents
   and varying 10 W-quantized active power; both installations physically have
   CHINT DTSU666 meters. Mode0 cannot be read as meter absence.
2. **Fallback source/calculated path.** An analogous SOFAR manual for a
   different family (HYD 3-6K-EP) documents "Set PCC Meter" Enable/Disable:
   when disabled with CT connected, PCC power is calculated from CT sampling
   current; with no CT connected, PCC power is inverter output power to grid.
   This is not proof for HYD 5–20KTL-3PH, but demonstrates SOFAR firmware can
   populate PCC registers from a fallback/CT/internal path while the meter
   setting is disabled. HYD 5–20KTL-3PH V1.22 itself lists separate modes
   0/1/2/3/4 including CT and ARPC.
3. **Telemetry still populated from meter or another internal subsystem** even
   when not selected as active PCC regulation source; possibly the external
   CHINT communication still runs/display path separate from control source, or
   the stored mode value is stale/shadow/default. No documentation confirms
   this for these firmware builds.
4. **Firmware/profile-dependent semantics.** Labor firmware V112351/protocol
   01.08 and safety version raw 608 differ from ARI V120005/01.36/raw1008;
   semantics of mode values across firmware generations are not documented.
5. **Register mask inconsistency.** Both devices' config-battery mask declares
   `0x1060` unsupported while it answers stably. The reason is unknown; a
   mask bit is not a reliable oracle for register function or effective state.

### E4.5 Official configuration interface findings

* **HYD 5–20KTL-3PH manuals** (V10.0 2023, V8.1 2024, V13.2 Issue13
  01/07/2025, and 2026-03-12 HYD 5–20KTL-3PH manual) list main menu System
  Settings and Advanced Settings including Battery Parameters, Feed-in Limit,
  CT Calibration, Unbalanced Support, PCC Purchase Control, PCC power bias,
  EPS GFCI, etc. **No LCD menu entry for `PCCSampleMode`/PCC sample source/CT
  vs meter selection was found** in the HYD 5–20KTL-3PH menus. The only
  documented CT menu is **9. CT Calibration** (correct direction and grid
  phase assignment of directly connected CTs; needs battery+grid, load
  preferably off). Smart Meter Configuration in §5.4/§5.10.3 refers to the
  CHINT meter display settings (Modbus address 1, baud 9600, current ratio
  40:1), not an inverter menu to choose `0x1060`.
* **Other/newer SOFAR models** document related but not proven-identical
  interfaces:
  * HYD-5-20K-LT1 (2026) Advanced Settings → `15. PCC Meter/CT` (Enable/
    Disable; default Enable; must be enabled when CT/meter measures PCC, else
    abnormal operation/false alarms; password level 1 `0001`; model/firmware
    different from installed HYD 5–20KTL-3PH).
  * HYD-10K-LS1 / ESI manuals: Advanced Settings → `PCC Meter/CT` enable/disable.
  * HYD 3-6K-EP: Advanced Settings → `10. Set PCC Meter` enable/disable.
  * SOFAR 25–50KTLX-G3 / 7–10.5KTLM-G3: `13. PCC Select` (PCC Meter/PCC ARPC or
    CT/Meter selection).
  * SofarCloud Web User Manual Issue04 09.2025 lists device parameter
    "PCC meter/CT" and 485 parameter "PCC power harvesting device", indicating
    an official cloud/app interface can expose/configure such a setting for
    supported products; login not attempted; options/access/firmware applicability
    to these two installations are not established.
* **Result:** No verified manufacturer-supported local LCD menu path exists in
  the inspected HYD 5–20KTL-3PH documentation to inspect `0x1060` directly.
  Do not invent a path. Operator could potentially inspect an authorized
  installer/SOFAR app parameter page if documented for this exact model/
  firmware, but no cloud login/bypass is performed here; the existing read-only
  bounded research probe remains the verified method to read `0x1060` locally.

## E5. Possible inverter feedback/regulation architecture

Documented/confirmed elements:

* Physical grid → CHINT DTSU666 voltage/current inputs (System C direct meter
  default in V13.2; System B meter+CTs 200 A/5 A; System A direct CTs 3000:1
  separate 6-pole CT port). Operator confirms CHINT DTSU666 on both sites;
  actual wiring/CT configuration not locally captured.
* Meter RS485 A/B → inverter COM pins 5/6 (V13.2 §5.10.3 Table 12: COM pin5
  RS485+ A2 ↔ meter pin24; COM pin6 RS485− B2 ↔ meter pin25; max1200 m,
  shielded twisted pair, termination recommended). Verified against manual.
* Inverter maps PCC measurements into Modbus registers `0x0488` total P,
  `0x0493/049E/04A9` phase P, `0x0492/049D/04A8` phase currents, plus
  mask-unsupported Q/S/PF registers; raw values show phase/total P sum matches
  exactly same-block. Whether these values are native CHINT words, cycle-summed
  phase values, filtered/averaged, or calibrated PCC-acquisition values is not
  documented.
* `0x1060` selects PCC power acquisition device configuration (0 none/not used,
  1 meter, 2 CT, 3 ARPC, 4 collector/logger; V1.39 lists 1–4). ARI selects 1;
  Labor selects 0. `0x1062` configures CT ratio 40 on both.
* `0x1069` PCC power bias (documented calibration of PCC acquired total power),
  `0x106A/B` purchase-power limit enable/value, `0x1060` acquisition source,
  `0x1023` feed-in limit, `0x1038` Unbalanced Support (smart meter/phase
  correlation documented), `0x1110` self-use energy mode.
* Physical CHINT meter side likely has native phase U/I/P/Q/PF registers
  (CHINT manual); SOFAR Modbus exposes only a subset and mostly no Q/PF.

Candidate architecture paths (hypotheses; no single one confirmed for both
sites):

* **Path 1 (meter source):** CHINT meter measures phase/total quantities →
  RS485 Modbus to inverter → firmware samples/filters/calibrates (`0x1069` bias,
  `0x1062` ratio possibly applied) → internal control data + Modbus PCC telemetry.
  ARI `0x1060=1` is consistent; whether control and telemetry use identical
  values remains unknown.
* **Path 2 (CT/fallback/internal):** inverter directly samples CTs or computes
  PCC/fallback from internal inverter measurements; `0x1060=0/2/3/4` selects
  such source; telemetry may still carry a value from another subsystem. Labor
  `0x1060=0` with nonzero PCC currents/P is consistent with a fallback/other
  path, but not proven; its PCC currents (~6.8 A) are much larger than its
  inverter output currents (~0.64 A), so a purely inverter-output calculation
  would not explain the observed PCC current magnitude unless scaling/CT
  measurement is involved.
* **Path 3 (split telemetry/control):** PCC Modbus registers are a telemetry
  readback computed separately from the control-loop input (different filter,
  averaging, total vs phase aggregation, native meter total vs phase sum, or
  calibration); display/telemetry matches neither control behavior nor other
  meters exactly. No manufacturer register chart confirms or excludes this;
  `0x1069` bias/`0x106A/B` limit suggest an acquisition/calibration layer but
  do not prove identity with telemetry.
* **Path 4 (firmware/safety differences):** V120005/01.36 vs V112351/01.08 and
  safety raw 1008 vs 608 may select different sampling/filtering/algorithm
  behavior; undocumented.

Unknown components: whether control loop consumes CHINT phase P, CHINT total
P, internal phase sum, filtered/averaged values, CT samples, or another
variable; filter time constants/averaging windows; total vs per-phase target
logic; whether PCC power bias/ratio apply to control, telemetry, or both; meter
configuration in both installations; firmware-specific source selection at
mode0.

## E6. Existing Emonio versus SOFAR overlap comparison

Private ARI Emonio recording remains available and was copied into the private
dataset above (`2026-12-14T161933Z`; 29 VALID records, 5 s recording interval,
2 s acquisition). Prior aligned analysis (nearest SOFAR ARI sample within
~−0.64…+0.75 s; not simultaneous) remains the best overlapping evidence:

| Quantity (mean, 29 aligned records) | Emonio P3 | SOFAR ARI | Comparison / qualification |
|---|---:|---:|---|
| Phase A/L1 voltage (V) | 223.768 | 223.345 | Close (~0.19 %) but different points assumed; SOFAR AC voltage is inverter-side |
| Phase B/L2 voltage (V) | 222.447 | 222.141 | Close (~0.14 %) |
| Phase C/L3 voltage (V) | 225.376 | 225.641 | Close (~0.12 %) |
| Phase A/L1 current (A) | 8.662 | PCC 7.513 | Emonio 15.3 % higher |
| Phase B/L2 current (A) | 8.983 | PCC 7.841 | Emonio 14.6 % higher |
| Phase C/L3 current (A) | 10.270 | PCC 7.804 | Emonio 31.6 % higher |
| Phase active P A/L1 (W) | −10.2 | PCC −4.8 | Different magnitude/sign pattern vs inverter +23.4 W |
| Phase active P B/L2 (W) | −48.8 | PCC −3.8 | Emonio negative; inverter −26.2 W |
| Phase active P C/L3 (W) | +161.6 | PCC −5.5 | Emonio strongly positive; inverter +66.9 W |
| Total active P (W) | +102.6 | PCC −14.1; inverter +65.5 | Emonio −SOFAR PCC ≈ +116.7 W; equivalent ~1.07° at −6244 var if phase error only |
| Total signed Q (var) | −6244.5 | inverter register 0; PCC Q unsupported | Signed Q only on Emonio; SOFAR PCC signed Q unavailable |
| Apparent power S (VA) | 6251.1 (reported total equals phase arithmetic sum) | estimated phase-sum 5180.9 | Emonio ~1.21× SOFAR estimate |
| Unsigned estimated reactive magnitude sum (var) | — | estimated 5180.7 | `|Q|_est` unsigned; not comparable as signed Q |
| Phase PF | −0.005 / −0.024 / +0.070 | estimated PCC P/S ≈ −0.003/−0.002/−0.003 | Very low PF near zero; magnitudes diverge |
| Total PF | +0.016 | reported `0x04BD` constant −1.000 (unresolved) | Cannot compare reported PF |

Accounting factors preserved: timestamp offsets up to 0.75 s / 5 s sampling;
different measurement boundaries not established; phase mapping assumed A/B/C →
L1/L2/L3; CT ratio/scaling and native meter interpretation unresolved; Emonio
uses independent CTs/meter; SOFAR PCC phase voltage is unavailable (estimate
uses inverter voltage); no correction factor or phase-angle adjustment applied;
a mismatch may reflect different physical current paths rather than meter
error.

## E7. Native CHINT passive communication path and capture readiness

Verified existing research/implementation:

* Physical wiring in SOFAR V13.2 manual §5.10.3 Table 12: inverter COM pin5
  RS485+ (A2) ↔ CHINT pin24; COM pin6 RS485− (B2) ↔ CHINT pin25; twisted
  shielded pair, max1200 m, termination at ends; meter preconfigured Modbus
  address1, baud9600, current ratio40:1 (operator-confirmed CHINT DTSU666 on
  both sites; actual traffic not locally captured).
* Existing project `ari_sofar.chint` infrastructure is **implemented and
  synthetic-tested offline**: passive RTU framing/CRC/reassembly/exceptions/
  duplicates/partial/malformed diagnostics; receive-only tap wrapper with no
  transmit method; separate meter schema v1 SQLite file; raw frames/exchanges
  persisted before decoding; secondary-side decoding and separate candidate
  primary scaling only if observed ratio registers `0x0006`/`0x0007`; catalogue
  `chint_dtsu666_research.toml`; read/comparison queries and synthetic fixtures;
  CLI replay/status/frames/compare; web drawer/summary; explicit
  `transmit_capability: absent` and synthetic labels. No physical capture has
  occurred; all shipped observations remain synthetic.
* **Not authorized/possible in this milestone:** physical tap connection or
  capture. No second active master, no transmission, no cloud login.

Practical passive RS485 investigation plan (future operator authorization):

1. Use galvanically isolated receive-only RS485 listener/tap on existing
   SOFAR COM5/6 ↔ CHINT24/25 pair; verify driver-enable physically disabled and
   no bus loading/termination change (docs/chint-physical-integration.md).
2. Bounded capture ≤10 min or ≤500 frames, preserving timestamped raw chunks
   outside Git; do not disturb inverter polling.
3. Derive **from observed traffic only**: meter slave address (request/response
   bytes), baud rate from bit timing/CRC-valid frames, serial framing
   (data/parity/stop), function codes (expected FC03 but record actual),
   requested start addresses/word counts, original response words, request and
   response intervals/latencies, exception frames/CRC errors/timeouts, polling
   cadence.
4. Parse the **requested subset only** (a passive capture reveals only registers
   the inverter asks for; do not assume all documented CHINT registers appear).
   Record native voltage, phase currents, phase/total active power, and native
   signed Q/PF if present; identify gaps if inverter requests only energy
   counters/summary registers.
5. Record configured CT/PT ratio/wiring registers only if actually requested
   on the bus; otherwise remain unresolved; no active meter query.
6. Repeat capture for ARI and Labor with equivalent method to compare requested
   register groups/polling/interpretation (Case C diagnostic); no second master;
   service/ownership safety per existing procedure.

### E7.1 Three-source comparison methodology

| Case | Observations | Diagnostic target | Next test |
|---|---|---|---|
| A | Emonio ≈ native CHINT; SOFAR PCC differs | Inverter-side processing/scaling/filtering/firmware/internal compensation/telemetry-vs-control | Compare raw CHINT words vs SOFAR registers by phase/time; inspect `0x1060`/`0x1069`/firmware; matched source test |
| B | Native CHINT ≈ SOFAR PCC; Emonio differs | Physical measurement boundary/CT orientation/ratio/phase/accuracy at low PF | Map Emonio/CHINT/inverter CT paths; verify CT ratio/orientation/phase; compare same-point steady-state |
| C | Native CHINT communication differs between ARI and Labor | Different requested register groups/polling strategy/meter interpretation/firmware source | Compare passive captures side-by-side (addresses/counts/cadence/words); do not assume one strategy |
| D | All three agree, inverter regulation differs | Internal control algorithm/firmware/safety profile/effective Unbalanced Support | Matched active-converter experiment both sites; controlled settings comparison only with separate authorization |

No case is concluded. Physical boundaries/phase mapping/instrument clocks must
be documented before interpretation; no forced agreement/calibration factor.

## E8. Matched Labor experiment protocol (proposal; not executed)

The retained Labor electrical data lacks active converter excitation. Future
Labor experiment must match the ARI experimental setup while respecting
electrical safety and not autonomously changing wiring/settings:

* Record/document before each run: converter operating point/control, PV1/PV2
  input voltage/current/power, capacitor network configuration and connection
  point, grid voltages, battery voltage/SOC/temperature, EPS configuration
  (`0x1029` current raw read if authorized), operating state `0x0404`, PCC
  sample mode `0x1060`, firmware/protocol, inverter phase compensation and
  battery/BMS limits.
* Use the same capacitor/converter excitation range and comparable steady-state
  windows (≥3–5 min per condition; 5/10/15 min analysis windows; no
  interpolation across gaps). Match or explicitly report differences in
  converter power level, grid voltage, battery SOC/temperature and EPS state.
* Minimum Emonio measurements: phase A/B/C and total U, I, P, Q signed, S, PF,
  frequency, timestamps/interval, quality.
* Minimum SOFAR measurements: PCC phase currents/P, total PCC P, estimated PCC
  U/S/N/`|Q|_est` with assumptions (signed Q unavailable), inverter phase
  U/I/P, total P, total Q `0x0486` where supported, PV U/I/P, battery
  U/I/P/SOC/SOH/temp, operating state, configuration snapshots/diagnostics
  (battery limits/BMS), fault words.
* Compare net grid active power, internal energy circulation (PV ↔ AC/battery),
  and actual battery energy accumulation separately (trapezoidal signed battery
  energy with coverage/missing reporting); do not treat net PCC near zero as
  proof of generation or battery gain.
* Establish measurement boundaries/phase mapping first; passive CHINT capture
  where authorized; do not assume Emonio/CHINT/inverter identical paths. No
  configuration changes/config writes; any controlled setting comparison needs
  separate authorization.

## E9. Updated hypothesis ranking

1. **PCC measurement source / sample-mode difference (`0x1060`)**
   * Supporting: freshly confirmed ARI `[1]` meter vs Labor `[0]` not used;
     register officially named "PCC power acquisition/harvesting device
     configuration", RW/configurable; manual requires smart meter/phase
     correlation for Unbalanced Support and external measurement for feed-in
     limit/self-use no-export; Labor still returns nonzero PCC values under
     mode0; ARI/Emonio/SOFAR discrepancies show source/scaling matters.
   * Contradicting: mask declares unsupported on both; no document proves mode0
     disables effective regulation or that Modbus PCC telemetry equals control
     feedback; both have physical CHINT meters; Labor mode0 still yields
     plausible PCC currents/P; no controlled mode A/B.
   * Current confidence: medium-high as principal axis; not proven sole cause.
   * Unknowns: exact firmware mapping of mode0/1..4, fallback path, whether
     control vs telemetry uses same filtered values, effect on self-use/
     Unbalanced/battery charging.
   * Verification: passive CHINT capture (native vs SOFAR), physical CT/boundary
     audit, fresh repeated `0x1060` reads, and only with separate authorization
     controlled Labor mode0-vs-mode1 test under matched converter conditions.

2. **Effective inverter regulation algorithm**
   * Supporting: ARI shows strong per-phase active-power imbalance and
     persistent negative L2 while total PCC median 0; total vs phase target
     rules not documented; Labor behavior under converter excitation absent;
     manual only describes per-phase current response under Unbalanced Support.
   * Contradicting: no register/algorithm exposure; no direct control-loop
     data; same Unbalanced Support enabled both; unequal phase powers not proof
     of specific algorithm; telemetry vs control unknown.
   * Current confidence: medium that algorithm/control implementation differs
     or interacts with source; low as isolated proof.
   * Unknowns: feedback variable (total vs phase vs most-exporting phase),
     filtering/gain/delay, active-power prioritization, interplay with safety
     profile/EPS.
   * Verification: matched Labor converter experiment with phase-resolved
     Emonio/SOFAR/CHINT at multiple excitation levels; controlled source/state
     comparisons only if authorized.

3. **Firmware and safety-profile differences**
   * Supporting: ARI V120005/01.36/safety raw1008 vs Labor V112351/01.08/raw
     608; capability masks differ; official release note V120005 adds
     modes/protections but no specific phase/meter algorithm statement.
   * Contradicting: no firmware-specific register/menu documentation proving
     control algorithm change; both share key settings (0x1038=1, 0x1023=0,
     0x1110=0, country raw3328); identical host meter model; V1.39/V1.22 docs
     don't map firmware-specific mode semantics.
   * Current confidence: medium-low for specific behavior; plausible background.
   * Unknowns: firmware release notes for V112351; internal filtering/
     compensation/meter interpretation differences; safety profile effect.
   * Verification: matched experiment with same source/meter/CT; compare
     telemetry/filter behavior; obtain manufacturer firmware-specific docs; no
     firmware changes.

4. **Native CHINT meter interpretation**
   * Supporting: CHINT DTSU666 supports many native registers (U/I/P/Q/S/PF);
     SOFAR exposes only subset/unsupported zeros; Emonio/SOFAR phase currents
     differ non-uniformly ~15–32 %, S ~21 %; CT ratio/config/word order/
     primary scaling unresolved; passive capture not performed.
   * Contradicting: same meter model operator-confirmed both, configured CT
     ratio 40 both, stable plausible values; no active meter fault bits; mismatch
     could be physical boundary not meter interpretation; no native capture
     evidence.
   * Current confidence: medium-high measurement relevance; low-medium
     standalone regulation cause.
   * Unknowns: actual native requested registers, meter firmware/config word
     order, IrAt/UrAt/CT/PT, phase mapping, whether meter supplies phase vs
     total control target.
   * Verification: authorized passive RS485 capture per E7, replay/inspect
     frames/exchanges, compare native registers against SOFAR/Emonio; no
     transmitting master.

5. **CT and measurement-boundary differences**
   * Supporting: Emonio vs SOFAR ARI currents/S differ notably with phase C
     largest; phase-angle sensitivity at −6.24 kvar means 1° ≈109 W active
     error; CHINT accuracy tables don't specify PF≈0.016/phase-angle error;
     physical CT locations/orientation/ratio/phase mapping unverified.
   * Contradicting: voltage magnitudes close (0.1–0.2 %); same meter model and
     configured ratio; differences could be different current paths/topology
     rather than measurement error; no independent same-point reference.
   * Current confidence: medium-high for a measurement contribution; low-medium
     for specifically CT error vs boundary difference.
   * Unknowns: CT class/burden/phase displacement vs current, actual wiring
     point (meter vs Emonio vs inverter), phase orientation, low-PF accuracy.
   * Verification: same-point three-source measurement incl. passive CHINT
     native phase P/Q/PF; verify CT ratios/orientation/phase; compare across
     capacitor-only vs converter-active states.

6. **EPS configuration (pending fresh digital enum)**
   * Supporting/corrected status: the historical 2026-12-14 digital read was
     ARI `0` vs Labor `1`; operator LCD photographs dated 2026-12-19 physically
     confirm ARI EPS enabled (exact enum fresh read pending); manual links
     EPS/Unbalanced Support startup.
   * Contradicting/current numeric evidence: ARI EPS-enabled state is confirmed
     physically by LCD photographs but not digitally reconfirmed (last digital
     read `[0]` historical 17:13:01.724 UTC); across 5/10/15 min windows and all plausible activation
     splits, battery current/power/energy show no sustained improvement
     (battery current medians ~0.21–0.22 A; 10-min mean 0.219→0.213 A; battery
     power 85.1→82.8 W; energy 13.46→13.51 Wh; PV +13.8 W); all stored states
     grid-connected code2; no off-grid operation observed.
   * Current confidence: low that EPS produced a measurable charging
     improvement in this experiment; configuration difference itself confirmed
     only before operator change; digital after-state pending.
   * Unknowns: exact transition time, fresh `0x1029` read, whether EPS affects
     regulation at other converter powers/conditions or after standby/restart.
   * Verification: fresh `0x1029` read (minimal EPS probe under separate
     authorization), exact transition timestamp, repeat matched windows;
     do not claim universal no-effect.

7. **Battery operating conditions**
   * Supporting: ARI SOC33 %, temp4 °C, pack charge limit2.66 A vs Labor
     SOC87–88 %, temp22 °C, limit13.33 A; config 35 A vs14 A; low temp
     protection in V120005 release note; dynamic BMS authority unverified.
   * Contradicting: ARI charging was steady ~80 W during EPS experiment; actual
     current ~0.2 A far below limit2.66 A/config35 A; SOC/temp unchanged
     before/after; no active protection bits; limit unchanged.
   * Current confidence: low at ~160 W experiment as cause; medium as confounder
     for cross-site comparison/higher power.
   * Unknowns: dynamic BMS limits not continuously logged, temperature/SOC
     derating at higher converter power/full SOC.
   * Verification: matched Labor/Ari experiment with continuously logged battery
     limits/SOC/temp and controlled power steps (no battery setting changes).

## E10. Remaining blockers

* Fresh digital read of ARI `0x1029` requires a separately authorized
  exclusive-ownership read-only window using the existing probe; operator LCD
  photographs dated 2026-12-19 physically confirm EPS enabled, while the last
  digital value was the historical 2026-12-14 `[0]`.
* Exact EPS activation timestamp not established; operator must supply it (or
  accept bounded sensitivity analysis).
* `0x1060`/`0x1069`/`0x106A/B` remain mask-unsupported register observations;
  semantics/effective behavior and telemetry-control identity unconfirmed.
* No physical CHINT passive capture yet; receive-only isolated tap, exclusive
  meter-bus access and separate authorization absent; serial parameters/CT/PT/
  wiring not locally observed.
* No matched active-converter Labor electrical evidence; retained Labor window
  has zero PV/converter input.
* Physical CT/measurement points and Emonio/CHINT/inverter boundary alignment
  unconfirmed; no correction factors applied.
* Firmware-specific documentation for V112351/protocol01.08 and exact `0x1060`
  mode0 behavior unavailable.

## E11. Software/operational status for this milestone

No software change was necessary; existing acquisition, calculations,
reconstruction formulas, sign conventions, theme, history rendering, scheduling
and research probe were reused unchanged. No service interruption/restart,
register write, configuration change, retention change, database record
modification/deletion or physical CHINT capture was performed. Private dataset
and analysis helper were stored outside Git under the ignored
`.private-evidence/eps-20261214/` directory; only sanitized technical findings
are committed in this document.
