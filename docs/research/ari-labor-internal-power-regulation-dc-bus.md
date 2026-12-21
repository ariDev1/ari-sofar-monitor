# ARI / Labor internal power regulation, DC-bus midpoint diagnostics and patent-guided firmware review

Status: 2026-12-20, read-only research assessment. Branch
`research/external-energy-management`. No Modbus write, firmware
update/downgrade, battery or grid setting change, service restart, gateway or
production configuration change, acquisition-scheduling change, capacitor
change or physical probe was performed. Labor remained autonomous and strictly
read-only; the delta capacitors at both installations were untouched. This
report uses existing persisted evidence and public manufacturer/patent
documents only. Private serials, network details, credentials and raw captures
are excluded.

> Follow-up addendum (2026-12-20): see **§9** for verified PCC configuration,
> static ARM disassembly verification of `0x1060`/`PCC Meter Control` and the
> internal diagnostic zero fields, HYD 3–6K-EP and HYD 5–20KTL-3PH
> source/fallback documentation, historical PCC/inverter/LOAD comparison,
> CN115241926B/CN108039715A active-current direction-switching assessment,
> updated ranked hypotheses and internal-diagnostic validity reassessment.
> **§9.10** adds read-only static C28x/C2000 DM/DS disassembly and CLA
> analysis, resolves the DM telemetry-frame/ARM-parser byte alignment and
> documents concrete V120005/V112351 DM control-code differences without
> changing the independent energy-balance requirement. **Correction
> (2026-12-20):** the half-bus/balance-current fields are parsed by the ARM
> **type-1** branch from a DS type-1 frame, not by the DM type-2 branch;
> `0x06C5` comes from DS page `0x3BC[0x2C]` (frame offset `0x4C`), not DM
> page `0x3B7[0x12]`. **§9.11** contains the corrected mapping and the
> independently resolved A06C and mode-parameter analyses.

This report extends, without replacing,
[Labor sustained zero-PV battery charging and energy balance](labor-sustained-charging-energy-balance.md),
[ARI / Labor comparative inverter-regulation investigation](ari-labor-regulation-comparison.md),
[ARI / Labor firmware, PCC/EPS and BMS semantics — independent review](ari-labor-firmware-semantics-independent-review.md),
[ARI / Labor firmware inventory and V112351 migration assessment](ari-firmware-inventory-and-v112351-migration-assessment.md),
[PCC sample mode, native CHINT evidence and synchronized measurement plan](pcc-sample-mode-chint-synchronized-comparison-plan.md),
and [diagnostics acquisition](../diagnostics-acquisition.md).

Evidence classes are kept separate throughout:

1. **Read-verified acquired evidence** — original register words/decoded values
   in retained databases or preserved exports, with timestamps.
2. **Manufacturer documentation** — SOFAR manuals, protocol tables, patents and
   official disclosures. Documented semantics are not automatically proven on
   either installed firmware build.
3. **Operator / installation reference** — models, permanently connected delta
   capacitors and operating context.
4. **Calculated quantities** — alignment, ranges, sums and window statistics
   derived from stored evidence.
5. **Inferences and hypotheses** — explicitly conditional, with supporting,
   contradictory and missing evidence.
6. **Firmware static inspection** — archive hashes, headers and strings
   inspection, plus read-only static disassembly of ARM/Thumb-2 and
   C28x/C2000 DM/DS images (§9.9–§9.11). No firmware was executed, flashed or
   modified; no source-level or symbol-level implementation proof exists.

## Executive summary

| Question | Finding | Evidence quality |
|---|---|---|
| What do `0x06C4–0x06D0` mean? | The 2021 G3 protocol and V1.22 workbook define them as read-only internal diagnostics: GFCI leakage current, balance current, three phase-current DC components, three phase-voltage DC components, total/positive/negative DC bus voltage, LLC bus voltage and buck/boost current. Positive and negative bus values are magnitudes to ground (positive-to-ground and negative-to-ground) whose sum is the total bus voltage. | Manufacturer protocol documentation + 764 paired successful observations |
| Is the internal DC bus midpoint balanced differently at ARI and Labor? | No difference was observed in the available diagnostic evidence. Across 764 paired observations, positive-minus-negative bus voltage was at most 0.4 V and averaged 0.066 V absolute; 362/764 (47 %) were exactly 0.0 V after 0.1 V quantization. `0x06C5` balance current read raw `0` in 764/764 observations on both devices. | Read-verified, but low-rate and zero-valued registers may be unpopulated (see below) |
| Are the constant-zero internal registers unpopulated? | Static ARM disassembly distinguishes them: `0x06CF` (LLC bus voltage) and `0x06D0` (buck/boost current) are never written into the source RAM structure or response buffer and are unpopulated zero fields; `0x06C5` (balance current) is copied from a DS **type-1** telemetry-frame word that is **not** a placeholder slot — corrected §9.10/§9.11 trace it to DS page `0x3BC[0x2C]` at frame offset `0x4C` (via the `0x8A502` scaling routine) — but that word was zero in all 764 observations; true zero vs calibration/resolution or upstream limitation remains unresolved. Response construction itself does not force these values to zero. | Static ARM + DM/DS disassembly + 764 paired observations |
| Is balance current, LLC voltage or buck/boost current associated with Labor's sustained charging? | No observable association. All three registers read constant raw `0` in 764/764 observations, including during two sustained Labor zero-PV charging windows (14:53–16:06 and 19:37–20:34 UTC on 2026-12-16); however `0x06CF`/`0x06D0` are unpopulated and `0x06C5` carries an all-zero telemetry source word, so their zeros are not proof of converter/midpoint inactivity. | Read-verified + static disassembly; physical validity of zero values unresolved |
| Does `0x06CD + 0x06CE` equal `0x06CC`? | Yes within non-simultaneous sampling. With nearest `0x06CC` within ±6 s, the 575 aligned differences had mean +0.07 V, median 0 V, sd 2.2 V; `0x06CD`/`0x06CE` are the two bus halves. Static ARM code copies them from two separate telemetry source words and computes `0x06CC` as their sum. | Read-verified relationship + static disassembly; timing residual and quantization bounded |
| What does Labor's `0x1060` raw `0` mean? | **Not a configured “not used” mode.** V112351 clears its 80-byte response buffer and never writes the `0x1060` word (nor implements a `0x1060` handler or `PCC Meter Control` string), so raw `0` is a zero placeholder. V120005 instead writes `0x1060` from a persisted boolean `PCC Meter Control` field (`0x04001934`): default repair is raw `1`, readback can only be 0/1, and written values 1–4 are coerced to 1. Static ARM reference tracing found no consumer of that field in meter communication or active-power feedback; an effect in non-ARM/DM/DS images is unproven. | Static ARM disassembly + stored readbacks; downstream functional effect unproven |
| Do manufacturer patents prove the algorithm used in V112351 or V120005? | **No.** SOFAR patents and the SZSE disclosure establish documented and product-applicable concepts, including software/hardware integration of CN115037178B in PV inverters. They do not identify specific firmware versions, models or register-level behavior. Static string inspection of the three official archives found no readable midpoint/zero-sequence/harmonic-control algorithm labels. | Documentation + static binary strings; not implementation proof |
| What explains Labor's reported sustained zero-PV charging? | Still unresolved. The new internal-bus evidence removes bus-midpoint imbalance as an observed correlate and shows the DC bus was being regulated normally; it does not supply or explain the reported +24–27 W average DC/AC residual (+30–45 W in strong windows). The leading candidates remain unmeasured/under-reported PCC active exchange at the capacitor/CT boundary or a battery-current/derived-power offset; a patented control algorithm difference is plausible but unproven. | Existing energy-balance calculation + new bus diagnostics; independent measurement missing |
| What is the next decisive step? | A measurement-only, read-only, synchronized independent calibrated 3-phase AC meter at the Labor PCC/CHINT boundary plus an independent calibrated DC battery clamp/shunt during a naturally occurring sustained zero-PV charging window, with optional non-invasive delta-capacitor leg current clamps and a receive-only CHINT RS485 tap. No writes, setting changes or capacitor state changes. | Recommended; requires operator safety/authorization |

---

## 1. Manufacturer findings with precise source references

### 1.1 Register definitions, scaling, signedness and capability mask

The locally inspected SOFAR G3 protocol documents are the
[SOFAR HYD-3PH / G3 Modbus Protocol 2021-10-14](https://community.jeedom.com/uploads/short-url/h2ifBNaahtgfHSUtD5b6y63ftq5.pdf)
and the
[SOFAR G3 V1.22 three-phase workbook](https://github.com/user-attachments/files/18220633/SOFAR_Modbus_Protocol_English_G3_V1.22.only.3PH.xlsx).
The 2021 PDF internal-information table lists the following rows (all access
`R`, function code 03 read-only; scale/sign as documented):

| Address | Name | Type | Scale / unit | Documented description | 2021 PDF row / V1.22 sheet 3 row |
|---|---|---|---|---|---|
| `0x06C4` | `GFCI` / leakage current | U16 | ×1 mA | Leakage current; V1.22 example `0x0005` = 5 mA | PDF table row `06C4`; row 225 |
| `0x06C5` | `Current_Bus_Balance` | I16 | ×0.01 A | Balance current; V1.22 remark `注：实现三相平衡` (“note: to achieve three-phase balance”) | row `06C5`; row 226 |
| `0x06C6` | `DCI_R` | I16 | ×1 mA | R-phase current DC component | row `06C6`; row 227 |
| `0x06C7` | `DCI_S` | I16 | ×1 mA | S-phase current DC component | row `06C7`; row 228 |
| `0x06C8` | `DCI_T` | I16 | ×1 mA | T-phase current DC component | row `06C8`; row 229 |
| `0x06C9` | `DCV_R` | I16 | ×1 mV | R-phase voltage DC component | row `06C9`; row 230 |
| `0x06CA` | `DCV_S` | I16 | ×1 mV | S-phase voltage DC component | row `06CA`; row 231 |
| `0x06CB` | `DCV_T` | I16 | ×1 mV | T-phase voltage DC component | row `06CB`; row 232 |
| `0x06CC` | `Voltage_Bus` | U16 | ×0.1 V | Total BUS voltage; V1.22 notes PV input is stepped up to BUS voltage before inversion | row `06CC`; row 233 |
| `0x06CD` | `Voltage_Bus_P` | U16 | ×0.1 V | BUS positive voltage; V1.22 remark `bus+, the voltage to ground is positive` | row `06CD`; row 234 |
| `0x06CE` | `Voltage_Bus_N` | U16 | ×0.1 V | BUS negative voltage; V1.22 remark `bus-, negative voltage to ground` (magnitude) | row `06CE`; row 235 |
| `0x06CF` | `Voltage_Bus_LLC` | U16 | ×0.1 V | LLC Bus voltage | row `06CF`; row 236 |
| `0x06D0` | `Current_BuckBoost` | I16 | ×0.01 A | BuckBoost current | row `06D0`; row 237 |
| `0x06D1` | `Voltage_Bus_P_Half` | U16 | ×0.1 V | BUS positive half voltage; not requested in the reviewed plans | row `06D1`; row 238 |
| `0x06D2` | `Voltage_Bus_N_Half` | U16 | ×0.1 V | BUS negative half voltage; not requested | row `06D2`; row 239 |

The capability mask `0x06C0/4` returned `[0, 504, 1, 65535]` =
`0x000001F80001FFFF` on both devices in every successful mask read. Bits
0–16 are set, so offsets 4–16 (`0x06C4–0x06D0`) are all declared supported;
offset 17 (`0x06D1`) and higher are not declared supported in this mask word
group. This matches the observed successful reads of the reviewed `internal_a`
(`0x06C4/8`) and `internal_b` (`0x06CD/4`) blocks on both devices. The 2021 PDF
also shows `0x06CF` and `0x06D0` without the same explicit `1 / 0` support
column values as the earlier rows; V1.22 lists them with no remark. The mask
supports them on both installed devices, but mask support does not prove the
firmware populates a physically meaningful value.

**Definition caveats.** `0x06C5` is documented as “Balance current”, but the
V1.22 remark “to achieve three-phase balance” does not establish whether the
measured current is a DC-bus midpoint balancing current or a three-phase/AC
balancing quantity. `0x06C6–0x06CB` are phase current/voltage DC components
(not DC-bus midpoint current/voltage). `0x06CF` and `0x06D0` are explicitly
documented as LLC bus and buck/boost current but have no verified physical
measurement point or validity statement on these firmware builds.

### 1.2 HYD installation manual topology, BUS Balanced Circuit and neutral arrangement

The official **HYD 5…20KTL-3PH user manual updated 2024-10-14**
([public PDF](https://www.sofarsolar.com/upload/file/20241015/1728977616885099281.pdf))
contains, in section **3.4.2 Electrical block diagram**, Figure **3-4
Electrical schematic diagram** (printed page 13; PDF page 16). It shows, at
block level:

* PV1/PV2 inputs through EMI/MPPT and DC conversion stages, and Battery1/
  Battery2 inputs through EMI/DC conversion stages, feeding a split DC bus.
* A distinct **`BUS Balanced Circuit`** block connected to the bus nodes
  labelled **`BUS+`**, **`BUS_N`** and **`BUS-`**.
* A DC/AC conversion stage, LC filter, GFCI, EMI filter and the AC relays:
  **Relay1** toward GRID, **Relay2/Relay3** toward LOAD, and **Relay4**
  between N and PE. The manual note explicitly states that HYD 5…20KTL-3PH
  (2024) has built-in **Relay4 N-PE**.

Section **5.3 System Electrical Topology** (printed page 40; PDF page 43)
shows two installation arrangements: **System 1: internal relay controls
N-PE shorting** and **System 2: N and PE wires connected together**
(Australia/South Africa/New Zealand). Section 7.4 / advanced settings include
a **`NeutralPointGrounding`** enable/disable item (old manual menu path
`2.Advanced Setting → 14.NeutralPointGrounding`, password hint `0715`; the
2024 manual also documents it under `15.NeutralPointGrounding` with the same
function). The 2024 block diagram is a product-family diagram: it does not give
component values, board revisions, firmware assignment or a per-model
(8KTL vs 10KTL) circuit difference, and it does not establish whether the
dedicated balancing circuit or a software midpoint-balance algorithm dominates
in either observed installation. The older 2023 manual and the 2022 German
manual show the same system-topology/neutral-grounding arrangement but predate
the 2024 diagram.

**Implication.** The dedicated `BUS Balanced Circuit` and `BUS_N` midpoint,
together with the N-PE neutral relay, are real documented product-family
hardware features. They are not proof that either firmware build executes a
specific patented control law, nor proof that the two installations have
identical board revisions or neutral/grounding states.

### 1.3 SOFAR patents reviewed

The following primary patent texts were reviewed. None names an installed
firmware version; implementation in V112351 or V120005 is therefore **not
assumed**.

#### CN115037178B — DC bus voltage balancing capability adjustment

* **Title / assignee / dates:** “Method and device for adjusting bus voltage
  balance capability”; Shenzhen SOFARSOLAR Co., Ltd.; filed 2022-08-15,
  published/granted 2022-11-08; application CN202210973379.9.
  [Google Patents](https://patents.google.com/patent/CN115037178B/en).
* **Technical content:** For a three-phase multilevel inverter (explicitly
  T-type, I-type/NPC or other three-level variants), calculates a modulation
  ratio from grid positive-sequence voltage and bus voltage (bus voltage
  derived from positive and negative bus voltages `Up` and `Un`), calculates a
  balance-quantity threshold from that modulation ratio, and limits a balance
  control amount so the balance capability remains usable during grid-voltage
  dynamics such as asymmetric low-voltage ride-through. The balance control
  amount is combined with a common-mode zero-sequence voltage and the
  three-phase differential-mode output voltage references before PWM; an
  improved T-type arrangement connects the filter-capacitor midpoint to the
  DC-bus midpoint to add a common-mode current degree of freedom. The patent
  states applicability to SVPWM, third-harmonic injection or DPWM modulation.
* **Relevance to local evidence:** This is a switching/modulation-level
  midpoint-balance mechanism. Its observable effect would be maintenance of
  positive/negative bus balance during modulation/grid dynamics, which is
  consistent with the observed near-equal bus halves, but low-rate `0x06CD/CE`
  diagnostics cannot prove this specific threshold/integration algorithm is
  implemented.

#### CN114447993B — Power regulation using independent DC bus voltage references

* **Title / assignee / dates:** “Power control method, device, controller and
  optical storage system”; Shenzhen SOFARSOLAR; filed 2022-04-08,
  published/granted 2022-07-29; application CN202210367255.6.
  [Google Patents](https://patents.google.com/patent/CN114447993B/en).
* **Technical content:** Determines a system DC-bus voltage reference from
  battery voltage data and grid voltage data: takes the maximum of (battery
  average voltage + a first margin) and (grid RMS voltage + a second margin).
  It then derives **independent per-module bus voltage references**:
  battery control module reference = system bus reference + a third margin
  (based on bus ripple and loop response speed); PV control module reference =
  system bus reference + twice that third margin. Each module uses bus voltage
  as control-loop feedback and its own reference, independently adjusting
  battery, PV and DC/AC power; in an anti-backflow condition the DC/AC power
  limit is load power plus anti-backflow power.
* **Relevance:** This is a total DC-link reference/coordination patent
  relevant to battery/PV/DC-AC control thresholds, not directly a midpoint
  voltage-balancing patent. The observed total bus difference (~672 V ARI
  vs ~685 V Labor) is compatible with different operating points and/or
  references, but cannot identify whether this patent is implemented.

#### CN116032138B — Harmonic suppression and DC-bus voltage balancing

* **Title / assignee / dates:** “Driving method, driving device, inverter
  circuit and inverter”; Shenzhen SOFARSOLAR; filed 2023-03-29,
  published/granted 2023-07-07; application CN202310316447.9.
  [Google Patents](https://patents.google.com/patent/CN116032138B/en).
* **Technical content:** For M ≥ 3 inverter branches with first and second DC
  bus capacitors, suppresses branch-current harmonics through a preset control
  (for example gain adjustment or a harmonic notch module). It computes the
  absolute difference between the first and second bus-capacitor voltages and
  adjusts the harmonic-suppression degree based on that absolute difference
  (gain increase/decrease or notch-module start/stop thresholds). It also
  calculates a zero-sequence voltage adjustment from the difference between
  the two bus-capacitor voltages and adds it to the inverter branch voltages
  to determine PWM. The claims combine harmonic suppression and bus-voltage
  balance.
* **Relevance:** This directly links bus-half imbalance to harmonic-notch/
  zero-sequence modulation. It is a candidate explanation for firmware
  differences in harmonic/active-damping behavior, but no local telemetry
  exposes notch state, zero-sequence injection, PWM or switching-frequency
  harmonic content, and no readable firmware symbol/string identifies this
  algorithm.

#### EP4266527A2 — Parallel storage regulation and PCC feedback

* **Title / assignee / dates:** “Parallel photovoltaic energy storage system,
  control method, photovoltaic energy storage master and slave thereof”;
  Shenzhen SOFARSOLAR; priority 2022-04-24, publication 2023-10-25; family
  CN114552663B / ZL202210434740.0; later granted EP4266527B1 (2025-04-30).
  [Google Patents](https://patents.google.com/patent/EP4266527A2/en).
* **Technical content:** Applies to a parallel system of single-phase PV
  storage power modules with a master/slave hierarchy. In grid-connected
  operation the master collects grid working current **through the point of
  common coupling (PCC)** to obtain grid power, compares it with an
  anti-countercurrent setting as a feedback value, and with maximum unit power
  and a power-regulation response coefficient calculates and sends a power
  limit to each slave. In off-grid operation the second switch module is
  opened and the first switch module closed to supply emergency loads from
  the PV storage modules; CAN communication/current-sharing and square-wave
  synchronization are also claimed.
* **Relevance:** It demonstrates SOFAR uses PCC current/power feedback and
  anti-countercurrent power limiting in a **parallel single-phase** family,
  not in the HYD 5…20KTL-3PH itself. The SZSE disclosure (entry 18, page 74)
  explicitly associates ZL202210434740.0 with single-phase optical-storage
  all-in-one products. It cannot be assumed to be the 3-phase HYD PCC/phase
  regulation loop.

#### ZL202222105370.4 — Bus midpoint voltage balancing circuit

* **Verified source:** SOFAR IPO prospectus patent list (public copy,
  2025-03-27), entry **146**, page **1-1-193**: utility model
  **“一种母线中点电压的平衡电路及功率变换系统”** (“A bus midpoint voltage
  balancing circuit and power conversion system”), Shenzhen SOFARSOLAR,
  patent number **ZL202222105370.4**, filing date **2022-08-10**, 10-year
  term, originally obtained.
* **Limit of review:** The full patent publication text was not retrieved
  through the reviewed primary patent databases; only the official
  disclosure/patent-list title, type, number, owner and filing date are
  verified here. It confirms a SOFAR hardware-circuit family member for bus
  midpoint balancing exists, consistent with the manual's dedicated `BUS
  Balanced Circuit`, but its circuit topology/control details remain
  unverified and cannot be assigned to either installed unit.

### 1.4 Shenzhen Stock Exchange disclosure

The official disclosure
[`RAS_202302_89E9F742D21444619FA5B67FF239E109.pdf`](https://reportdocs.static.szse.cn/UpFiles/rasinfodisc1/202302/RAS_202302_89E9F742D21444619FA5B67FF239E109.pdf)
(“reply to IPO review inquiry”, 2023-02) was reviewed. On **PDF page 75**,
patent list entry **24** is:

* **Patent:** `一种母线电压平衡能力的调节方法及其装置` (“Method and device for
  adjusting bus voltage balance capability”), **ZL202210973379.9**
  (corresponding to CN115037178B).
* **Related products:** grid-connected inverters and energy-storage inverters
  (`并网逆变器、储能逆变器`).
* **Disclosed application:** “The bus voltage balance capability adjusting
  method and device described in this patent are used to dynamically adjust
  the balance capability of the DC-bus midpoint voltage under dynamic grid
  voltage changes, reduce positive/negative bus voltage fluctuation, and are
  integrated into PV inverters by software and hardware means.” (Translation
  of the Chinese table text: `用于电网电压动态变化情况下，动态调节直流母线中点电压的平衡能力，减小正负母线电压波动，以软件以及硬件方式集成于光伏逆变器`.)

Context from the same disclosure: page **74** entry **14** is
ZL202210413852.8 (`母线电压的调整方法及装置、光伏逆变器`, bus voltage
adjustment), entry **15** is ZL202210367255.6 (CN114447993B, power control
method/controller/optical-storage system, related to energy-storage inverters
and integrated into optical-storage all-in-one machines), and entry **18** is
ZL202210434740.0 (CN114552663B, parallel optical-storage system, related to
single-phase optical-storage all-in-one machines). The disclosure also states
that certain patents (including entries 1–3, 7–8, 12–16, 19–24, 28–31) are
widely applied in grid-connected and energy-storage inverters. This is
manufacturer self-disclosure that the patented technology is productized; it
does **not** identify HYD 5/6/8/10/15/20KTL-3PH, V112351, V120005 or register
behavior, and it is not a firmware implementation proof.

---

## 2. Available evidence and data-quality assessment (Phase 1)

### 2.1 Inventory of read-only diagnostic data

All operational databases/snapshots and preserved exports were opened
read-only/query-only. No new physical request was made and no database content
was modified. The following sources were identified and used:

| Source (private/local path not reproduced with secrets) | Devices and period | Internal `0x06C4–0x06D0` coverage | Other useful evidence |
|---|---|---|---|
| Live production SQLite `ari-sofar.sqlite` (read-only query at extraction ~2026-12-20 20:37 UTC) | Cycle rows from 2026-12-20 14:48 UTC (ARI) and 2026-12-18 15:05 UTC (Labor); current measurement rows both devices 2026-12-20 14:48–20:37 UTC | ARI 1 successful paired snapshot from 2026-12-16 (retained) + 11 successful mask reads; 18 ARI `internal_a`/`internal_b` attempts from 2026-12-20 15:32–20:01 UTC all failed with `TransportConfigurationError: Register interval is outside the authorized allowlist`. Labor 1 successful paired snapshot from 2026-12-17 08:15 UTC; no fresh Labor `diagnostics_internal` attempts. | Live essential measurements, `0x06CC`, aux snapshots and current status. Current retained measurement window shows ARI PV ~200 W / battery ~104 W mean; Labor PV 0 W / battery ~38 W mean / PCC ~−0.3 W mean / PCC currents ~6.7–6.9 A / DC bus ~686 V. |
| v0.6.5 operational snapshots (`operational-snapshot.sqlite`, `operational-snapshot-v070.sqlite`) | Both devices 2026-12-11 to 2026-12-13 15:58 UTC | 120 paired ARI + 70 paired Labor successful `internal` observations, 2026-12-13 13:50–15:57 UTC, nominal 60 s cadence. | Essential AC/PV/battery/state/`0x06CC` for alignment. |
| Pre-v9 backup `ari-sofar-v8-pre-v9-20261216.sqlite` | ARI/Labor 2026-12-15 to 2026-12-16 08:13 UTC (aux snapshots include older metadata) | 85 paired ARI + 61 paired Labor successful observations, 2026-12-16 06:41–08:13 UTC. | Essential measurements and metadata. |
| Phase 4.1 pre-backup (`ari-sofar.sqlite.phase4.1-before.sqlite`) | ARI/Labor 2026-12-16 14:30–20:34 UTC | 229 paired Labor successful observations; ARI `internal_a`/`b` 356 attempts each blocked by transport allowlist (`communication_error`). | Essential data covers the Labor EPS/fault event and sustained zero-PV charging windows. |
| EPS experiment preserved evidence (`ari_auxiliary_evidence.json`, `ari_measurements_1630_1805.jsonl.gz`, `ari_cycles_1630_1805.jsonl.gz`) | ARI 2026-12-14 14:29–18:04 UTC | 198 paired ARI successful observations. | Essential ARI converter/PV/battery context. |
| Preserved 2026-12-19 experiment snapshots (`experiment-20261219T102453Z-production-snapshot`, `experiment-20261219T144857Z-state-dependent-passive`) | Both devices through 2026-12-19 | Duplicate earlier successful internal snapshots plus repeated ARI transport-allowlist failures; no new successful paired internal observations beyond the 2026-12-16 ARI and 2026-12-17 Labor points above. | Raw/decoded/calculated frames, control audit, auxiliary exports for context. |
| Older pre-v0.6.4 backing snapshot | Dec 2026-12-11 to 2026-12-13 13:43 UTC | No `diagnostics_internal` snapshots. | Essential data only. |
| EMS normalized DB `ari-sofar-ems.sqlite` / preserved EMS frames | Labor historical normalization | No internal `0x06C4–0x06D0` fields (only `0x06CC` DC-bus value where acquired). | Used in existing Labor energy-balance analysis. |

Total unique successful paired internal observations after deduplication across
sources: **764** — **403 ARI** (2026-12-13 13:50–15:57, 2026-12-14
14:29–18:04, 2026-12-16 06:41–08:13 UTC) and **361 Labor** (2026-12-13
13:51–15:55, 2026-12-16 06:41–08:13, 2026-12-16 14:30–20:32, and one
context-less 2026-12-17 08:15 UTC snapshot). All raw words and decoded fields
were preserved; repeated identical rows were counted once.

### 2.2 Register verification summary against documentation and masks

All reviewed definitions match the 2021 PDF and V1.22 workbook for address,
type, scale, unit and signedness. Observed values are consistent with those
definitions:

* `U16` values `0x06CC`, `0x06CD`, `0x06CE`, `0x06CF` are non-negative
  ×0.1 V quantities; `0x06CD` and `0x06CE` sum to `0x06CC` within timing
  error, as documented for positive-to-ground and negative-to-ground
  magnitudes.
* `I16` values `0x06C5`, `0x06C6–0x06CB`, `0x06D0` decode two's-complement
  signed raw words (e.g. raw `65517` → `−19 mA`; raw `65522` → `−14 mA`).
* The mask declares `0x06C4–0x06D0` supported on both devices; all requested
  words returned successful FC03 responses on every successful snapshot.
* Firmware applicability remains documented-unverified: the protocol books do
  not map definitions to protocol 01.08/01.36, V112351 or V120005. Static ARM
  disassembly (§9.9) resolves the response path for the constant-zero registers
  as follows: `0x06CF` and `0x06D0` are unpopulated zero fields (never written
  in either build), whereas `0x06C5` is copied from an incoming telemetry-frame
  word that was zero in all captured frames. Their physical meaning/activity
  still cannot be inferred from the zero values alone.

### 2.3 Sampling, timestamp alignment and measurement uncertainty

* **Cadence:** `internal` is a 60 s diagnostic plan processed one block per
  completed electrical cycle with adaptive deferral; actual intervals include
  gaps and date-block boundaries (e.g. no internal snapshot during the
  2026-12-16 14:44–14:48 Labor EPS transition). Observations are
  low-frequency device diagnostics, not waveform captures. They cannot
  describe switching-frequency midpoint current, zero-sequence injection,
  harmonic ripple, active damping or PWM behavior.
* **Sequential reads:** `internal_a` (`0x06C4/8`) and `internal_b` (`0x06CD/4`)
  are separate FC03 requests about 1 s apart; `0x06CC` is acquired by a
  separate adaptive block (nominal 3–4 s interval). Nearest `0x06CC`
  alignment for paired samples had median absolute time difference 1.0 s
  (Labor) / 1.9 s (ARI), p95 4.9 / 3.0 s, with rare longer gaps (max 118 s
  Labor, 20 s ARI). The sum-vs-`0x06CC` residual includes real operating
  variation plus this timing difference.
* **Quantization:** `0x06CD/CE` resolution 0.1 V; observed imbalance
  quantized in 0.1 V steps. Essential power registers have 10 W LSB; battery
  voltage 0.1 V and current 0.01 A; battery power word is arithmetically
  derived from the same V×I words (existing analysis: ±1 LSB in
  103,066/103,068 Labor cycles). Internal diagnostics are not promoted into
  electrical/energy calculations.
* **Missing context:** 111/403 ARI paired observations lack a nearby essential
  battery/PCC context sample (mostly gaps between blocks); 125/403 lack a
  nearby `0x06CC` within ±6 s. For Labor, 1/361 (2026-12-17) lacks electrical
  context entirely, and 64/361 lack `0x06CC` within ±6 s. Context means quoted
  below are therefore only for aligned observations and are not a complete
  time-weighted energy integration.

### 2.4 Observed internal diagnostics — combined and per-device ranges

| Quantity | ARI (n=403) | Labor (n=361) | Combined / note |
|---|---:|---:|---|
| Leakage current `0x06C4` | mean 1.85 mA, range 1–2 mA | mean 1.01 mA, range 1–2 mA | 1–2 mA quantized; no charging correlation |
| Balance current `0x06C5` | **0.00 A in 403/403** | **0.00 A in 361/361** | Raw word 0 in 764/764; firmware copies this field from an incoming telemetry word (zero in every captured frame); upstream physical validity unresolved (§9.9) |
| Phase DC current R/S/T `0x06C6–C8` | means +0.05 / −1.04 / +1.36 mA; ranges −48…58 / −66…39 / −30…49 mA | means −8.30 / −8.39 / −8.21 mA; ranges −86…108 / −76…81 / −53…70 mA | Small signed phase-current DC components; not battery current |
| Phase DC voltage R/S/T `0x06C9–CB` | means 116.5 / 169.0 / 110.5 mV; ranges −548…197 / −417…233 / −122…212 mV | means 60.6 / 94.8 / 140.3 mV; ranges 46…207 / 82…143 / 121…211 mV | Signed phase-voltage DC components; physical point/calibration unverified |
| `0x06CC` total bus (nearest context) | mean 672.25 V (min 660.8, max 687.6, n=278) | mean 685.15 V (min 671.1, max 692.8, n=297) | Operating point/measurement timing; both in normal ~670–693 V range |
| `0x06CD` positive bus | mean 336.07 V (329.5–343.9) | mean 342.62 V (336.1–346.4) | Positive-to-ground magnitude |
| `0x06CE` negative bus | mean 336.07 V (329.4–343.8) | mean 342.62 V (336.1–346.4) | Negative-to-ground magnitude |
| Positive−negative imbalance | mean −0.003 V; abs mean 0.053 V; range −0.3…+0.3 V | mean +0.005 V; abs mean 0.080 V; range −0.3…+0.4 V | Combined abs mean 0.066 V; 362/764 exactly 0.0 V, 311 at 0.1 V, 84 at 0.2 V, 6 at 0.3 V, 1 at 0.4 V |
| Sum `Vp+Vn` vs `0x06CC` | mean difference +0.001 V, sd 2.56 V, range −16.8…+10.2 V (n=278) | mean +0.128 V, sd 1.80 V, range −11.1…+9.4 V (n=297) | Combined median 0.0 V, mean +0.07 V, sd 2.2 V (n=575); timing/quantization |
| LLC bus voltage `0x06CF` | **0.00 V in 403/403** | **0.00 V in 361/361** | Raw word 0 in 764/764; source field is never written by the ARM telemetry parser in either build (unpopulated in ARM, §9.9); not usable as evidence of LLC activity |
| Buck/boost current `0x06D0` | **0.00 A in 403/403** | **0.00 A in 361/361** | Raw word 0 in 764/764 despite 0.06–0.2 A battery current; source field is never written by the ARM telemetry parser in either build (unpopulated in ARM, §9.9); not usable as evidence of battery DC/DC activity |
| Half-bus vs battery voltage | half-bus mean ~336 V vs battery ~400 V (difference ~−63.6 V) | half-bus mean ~343 V vs battery ~406 V (difference ~−63.5 V) | Shows battery DC/DC stage/step-up relative to split bus; does not identify converter control |

The sum identity and the 0.1 V quantization support the documented
interpretation: `0x06CD` and `0x06CE` are the positive and negative halves of
the bus measured to ground, with `0x06CC` their total. The near-zero imbalance
on both devices is consistent with effective midpoint balancing by either the
dedicated `BUS Balanced Circuit` or inverter modulation/control (or both). It
does not distinguish which mechanism operates.

### 2.5 Relationship to battery charging, AC/PV/state and PCC sampling

Representative means from aligned internal observations (context values are
nearest-cycle means, not simultaneous energy integration):

| Device / period | n | Bus halves (Vp/Vn mean) | Abs imbalance mean | Balance/LLC/BuckBoost | Battery context | Inverter/PCC/PV context |
|---|---:|---|---:|---|---|---|
| ARI 2026-12-13 PV-supported charging | 113 | 335.09 / 335.10 V | 0.06 V | 0 / 0 / 0 | 398.2 V, 0.15 A, +58.2 W mean | Inv +72.2 W, PCC +4.1 W, PV1 +165.3 W |
| ARI 2026-12-14 converter/PV experiment | 198 | 335.73 / 335.73 V | 0.05 V | 0 / 0 / 0 | 400.4 V, 0.19 A, +75.5 W mean | Inv +77.5 W, PCC +2.6 W, PV1 +171.6 W |
| ARI 2026-12-16 06:41–08:13 PV-supported | 85 | 338.23 / 338.23 V | 0.05 V | 0 / 0 / 0 | 401.2 V, 0.22 A, +84.7 W mean | Inv +77.5 W, PCC +2.4 W, PV1 +180.8 W |
| Labor 2026-12-13 zero-PV low exchange | 70 | 342.37 / 342.37 V | 0.03 V | 0 / 0 / 0 | 405.7 V, 0.03 A, +9.0 W mean | Inv +3.4 W, PCC +0.9 W, PV1 0 W |
| Labor 2026-12-16 06:41–08:13 zero-PV | 61 | 341.79 / 341.78 V | 0.04 V | 0 / 0 / 0 | 406.0 V, 0.01 A, +2.5 W mean | Inv +5.4 W, PCC +1.0 W, PV1 0 W |
| **Labor sustained window 14:53:23–16:06:54** | 52 | 341.49 / 341.50 V | 0.10 V | 0 / 0 / 0 | 405.6 V, 0.08 A, +31.7 W (subset; window-wide existing analysis +39.2 W) | Inv −6.7 W, PCC ~0.0 W, PV1 0 W |
| **Labor sustained window 19:37:47–20:34:28** | 35 | 344.39 / 344.37 V | 0.12 V | 0 / 0 / 0 | 406.9 V, 0.09 A, +33.4 W (subset; window-wide existing analysis +30.0 W) | Inv −4.6 W, PCC ~0.0 W, PV1 0 W |

Observations:

* During Labor's sustained zero-PV charging windows the bus halves were
  balanced to within the 0.1 V quantization (largest observed difference 0.3
  V); no increase of balance current, LLC bus voltage or buck/boost current
  occurred. These registers were identically zero in charging and
  non-charging/near-zero-battery-current periods.
* ARI's internal observations were obtained during PV-supported charging, not
  during its zero-PV Passive charging intervals on 2026-12-19. In the latter,
  existing analysis shows ARI battery charging ~100 W was supported by PV1
  ~183–186 W, while zero-PV Passive charging drew ~377 W normalized PCC
  import; successful internal bus-half reads were unavailable because the
  gateway rejected the allowlist interval.
* Operating state was code `2` (grid-connected) in all 369 aligned state
  contexts; no internal diagnostic sample exists during the 2026-12-16
  Labor EPS/off-grid state-3 window (last sample 14:44:13 UTC, next 14:48:34
  UTC). No internal sample establishes grid-connected versus off-grid
  midpoint-control differences.
* Per-cycle phase DC current/voltage components show small mA/mV values that
  vary with operating point and phase; some ARI Dec-14 values are negative
  excursions (down to −548 mV on DCV_R) during the active converter
  experiment, and Labor values are small and relatively stable. They are not
  calibrated DC-bus measurements and do not correlate with the charging
  residual.
* `0x1060` raw readback remains ARI `[1]` vs Labor `[0]`, but static ARM
  disassembly (§9.9) does not support the earlier “meter vs not used” source-mode
  interpretation: V120005 returns a persisted boolean `PCC Meter Control` field
  (default repair 1; only 0/1 readable), while V112351 never writes the `0x1060`
  response word after zeroing its buffer and has no `0x1060` handler or
  `PCC Meter Control` label. `0x1062` CT ratio is `[40]` both; both have CHINT
  DTSU666 meters. The internal diagnostics do not identify which PCC source
  feeds either charge/discharge control or telemetry.

**Low-frequency limitation.** All internal evidence above is 60 s-class
snapshot data from registers whose averaging/filtering implementation is
undocumented. It cannot resolve switching-frequency midpoint current ripple,
zero-sequence injection, harmonic-notch state, active damping or battery
converter switching behavior, and it should not be interpreted as such.

---

## 3. ARI versus Labor diagnostic comparison

| Aspect | ARI (`inverter_home`) | Labor (`inverter_lab`) | Assessment / qualification |
|---|---|---|---|
| Model / firmware / protocol | HYD 10KTL-3PH, V120005, 01.36 | HYD 8KTL-3PH, V112351, 01.08 | Confirmed read-verified identity; different generation/model |
| Safety profile `0x2005` | `[1008]` | `[608]` | Confirmed profile difference; exact Labor 608 package absent locally; ARI 1008 matches V120005 Austria TOR-A cos phi header |
| `0x1060` readback (interpretation corrected in §9.9) | `[1]` from persisted boolean `PCC Meter Control` field; default repair 1; readback only 0/1 | `[0]` unwritten zero word after stack-buffer clear; no `0x1060` handler/field/label in V112351 | Raw difference confirmed; **not** a confirmed configured “meter vs not used” source-mode difference; V120 field's functional consumer not found in ARM; effective control-loop consequence unproven |
| Current internal coverage | 403 paired observations (Dec 13/14/16); current live internal attempts rejected by allowlist | 361 paired observations (Dec 13/16/17); no fresh internal after Dec 17 | Unequal time coverage; ARI zero-PV internal absent |
| Bus-half voltage `0x06CD/CE` | means 336.07/336.07 V; imbalance −0.3…+0.3 V | means 342.62/342.62 V; imbalance −0.3…+0.4 V | Both tightly balanced; total bus operating point differs (~672 vs ~685 V) |
| Bus balance current `0x06C5` | raw 0 in 403/403 | raw 0 in 361/361 | No observable difference; firmware copies from an incoming telemetry word that was zero in every captured frame (§9.9); physical validity unresolved |
| LLC voltage `0x06CF` / buck-boost `0x06D0` | raw 0 / 0 in 403/403 | raw 0 / 0 in 361/361 | No observable difference; both source fields are never written by the ARM telemetry parser in either build (unpopulated in ARM, §9.9) |
| Leakage current `0x06C4` | 1–2 mA (mean 1.85) | 1–2 mA (mean 1.01) | Tiny quantized difference; no charging association |
| Phase DC current components | Means near 0 mA (R +0.05, S −1.04, T +1.36) | Means ~−8 mA all phases (R −8.30, S −8.39, T −8.21) | Small phase-offset-like difference; physical point unverified |
| Phase DC voltage components | Means 116.5/169.0/110.5 mV; wider negative excursions Dec 14 | Means 60.6/94.8/140.3 mV; positive bounded | Uncalibrated phase voltage DC components; not bus halves |
| Battery/DC bus relation | Battery ~400 V; half bus ~336 V; sum ~672 V | Battery ~406 V; half bus ~343 V; sum ~685 V | Battery DC/DC step-up present on both; bus total differs ~13 V |
| Active excitation in aligned data | PV1 ~150–200 W; battery +58…+85 W mean; inverter positive; phase currents ~1.1–1.4 A | PV1 0 W; battery +9 W (Dec 13) / ~0 W (Dec 16 morning) / +30–50 W sustained windows; inverter near zero or slightly negative; PCC currents ~6.8–8.2 A | Operating/excitation confound persists; not a matched A/B |
| Zero-PV near-zero-PCC charging | Not observed with internal bus halves; existing data show PV-supported charging or zero-PV PCC import | Observed across many sustained windows; energy residual +24–27 W average (+30–45 W strong windows) | Same bus-balance state as noncharging; anomaly lies in AC/battery power accounting, not observed bus-half imbalance |

**Conclusion of comparison.** The new internal diagnostic comparison finds no
reported DC-bus midpoint imbalance or balance-current difference between ARI
and Labor, and no internal-bus signature that distinguishes Labor's sustained
charging from its noncharging intervals. The main confirmed differences remain
the earlier ones: model rating, firmware/protocol, safety profile, battery/BMS
configuration and firmware, and operating excitation/PV state. The raw
`0x1060` difference is a firmware-version/readback difference (V120005 boolean
`PCC Meter Control` field vs V112351 unwritten zero placeholder, §9.9), not a
confirmed configured PCC source mode. The internal registers that could in
principle expose the battery DC/DC or LLC stage are not informative: `0x06CF`
and `0x06D0` are never populated by the ARM telemetry parser, and `0x06C5`
copies an all-zero incoming telemetry word; none can discriminate converter
control mechanisms from these reads.

---

## 4. Firmware findings (Phase 2)

### 4.1 Original firmware archives inspected

All inspection was read-only (ZIP listing, hashes, headers, `strings`,
release-note text extraction); no firmware was executed, flashed, copied into
Git or modified.

| Archive | SHA-256 (archive) / key binaries | Contents / dates | Documented changes / limits |
|---|---|---|---|
| `HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich).zip` | `d614acb6c9875d5829f7e1139bbda2d35d46a23c5ca4b2a3f205eeba2aff597f`; ARM `b35c119b…`, DM `4fb592ba…`, DS `edc9b261…` | ESHV_ARM 450,560 B (ARM Cortex-M, build string `Apr 7 2024`, `V112351`), ESHV_DM 186,368 B, ESHV_DS 120,832 B; `safety/013-000-1051.txt` (`13,00,1051`); no release-note PDF; no BDU/BMS/PCU | No compatibility statement. Local Labor current read reports V112351/01.08, safety raw 608 (does not match package file 1051), BMS raw 10012. |
| `HYD 5-20KTL-3PH_Firmware_2025-04-14_V120005.zip` | `0212bf7ad75b08360fe0aacd97e79d6c50a49e0d49bd6dc9a1f37f07c3a98927`; ARM `71a34724…`, DM `0dc709d1…`, DS `470987de…`, SAFETY `5769523b…` | ESHV_ARM 467,968 B (build `Apr 14 2025`, `V120005`), DM 187,392 B, DS 120,832 B, `ESHV_SAFETY.bin` 336,896 B; release-note PDF dated 2025-04-16 | Release note lists feed-in priority, SOC auto-calibration every 30 days, battery high/low-temperature protection IDs, TOU/timing changes, BTS 5K parallel/sleep/wake fixes, EPS recovery buffer; compatibility names LSW3 logger ≥1.10, BTS 5K V010028, BDU V010010, Chint meter. No statement of a specific PCC/midpoint algorithm change. |
| `HYD 5-20KTL-3PH_Firmware_2026-05-07_V120005 (BDU-V010011 BMS+PCU-V010033).zip` | `366d65fe8efedfa1870c0aa1f63c06df7122dceb1cec6cd6adc0160014bbfcf8` | Same four ESHV binaries with **identical SHA-256** to the 2025 V120005 package; adds `BTS-5K_BDU_G2.bin` V010011 (17,408 B), `HYD3-6K-HV_BMS.bin` V010033 (132,096 B), `HYD3-6K-HV_PCU.bin` V010033 (81,920 B) and release notes | BDU note fixes EEPROM issue; BMS V010033 note adds cell-temperature protection/sleep and SOC-jump fix and pairs with HYD V120005; it does not establish V112351 compatibility. |

For context, the historical Labor-era `SOFAR_HYD_5-20KTL-3PH_Firmware_
V100013-13-10.zip` was also string-inspected: DM/DS `V100013`, ARM strings
include `V100010` etc., safety 0801; its 2023-02 build predates CN116032138B
(2023-03-29 filing) and is not the current Labor V112351 build.

### 4.2 Static string/binary findings and non-findings

* **ARM binaries (UI/communication/controller image):** V120005 has 7,552
  printable strings (≥4 chars) vs 7,425 in V112351; the DM/DS images are much
  smaller and contain mostly short/non-textual data (raw `strings -n 4`
  counts: V112351 DM 732 / DS 401; V120005 DM 902 / DS 372; historical
  V100013 DM 816 / DS 350) with no readable algorithm symbols. No symbol
  table, source paths or source-level function names were available to prove
  control-law implementation.
* **Shared menu/fault tokens in all three ARM generations:** `NeutralPoint
  Grounding` / `NeutralPointGrounding`, `N-PE fault`, `Unbalanced Support`,
  `Power Factor`, `EPS Mode` / `EPS Mode Control`, `LLCBus` / `LLCBusOVP` /
  `HwLLCBusOVP`, `BuckBost` / `HwBuckBoostOCP` / `SwBuckBoostOCP`, `GFCI`,
  `GFCIFault(AC/DC)`, `EPS GFCI`, `IslandFault`, `VbusUnbalance`,
  `IacUnbalance`, `IbalanceOCP`, `BatUnbalanced`, `BusOVP`, `BusUVP`,
  `BusZVP`. These prove user-visible/protection/UI concepts exist in the
  firmware family; they do **not** prove how midpoint current, zero-sequence
  injection or bus references are computed.
* **V120005-specific readable strings (absent from V112351):** `PCC Meter
  Control`, `Feed-in Priority`, `30 days SOC Calibration`, `E-Saving`,
  `Sleep`, `EPS RCMU`, `Recovery Discharge Buffer`, `BatChargeHTP`/
  `BatChargeLTP`/`BatDischargeHTP`/`BatDischargeLTP`, `Activate Battery`,
  `Charge Now`, additional languages/EV-charger strings. V112351-specific
  strings include `PCC Limit Scheme Config`, `PCC Limit bit`
  (`PCC Limit bit` also exists in V120005), `CT Calibration`/`Get CT
  Calibration Result` flow, `Off-grid Priorit(y)` wording, BDU/BMS/PCU update
  screens, etc. These are feature/UI/menu differences, not proof of a
  changed phase/PCC or midpoint algorithm.
* **No readable implementation labels found for:** DC-bus midpoint regulation
  algorithm, independent battery/PV/DC-AC bus-voltage references,
  zero-sequence voltage injection, harmonic notch/suppression, active
  damping, or battery DC/DC converter control law. String absence is not
  evidence of absence in stripped binary code. Targeted static disassembly of
  ARM register readback, configuration-field references and telemetry/response
  construction is reported in §9.9; no source/symbol binding to a specific
  patent control law was established there or elsewhere, so no firmware version
  can be said to implement a specific patent from this review alone.
* **Timeline:** Both current builds postdate publication of the three Chinese
  patents (CN114447993B 2022-07-29, CN115037178B 2022-11-08, CN116032138B
  2023-07-07), so implementation is chronologically possible. This is not
  evidence that it occurred.

### 4.3 Topic-by-topic firmware evidence classification

| Topic | Read-verified / documentation / firmware evidence | Assessment |
|---|---|---|
| DC-bus midpoint regulation | Protocol exposes `Voltage_Bus_P/N` and `Balance current`; manual block diagram shows dedicated `BUS Balanced Circuit`; firmware has `VbusUnbalance`/bus protection labels; both devices maintain halves within 0.1 V typical | Documented hardware + observed balanced halves; specific algorithm (e.g. CN115037178B) **not proven**; `0x06C5` copies an all-zero incoming telemetry word, while `0x06CF`/`0x06D0` are unpopulated in ARM (§9.9) |
| Independent DC-bus voltage references | CN114447993B describes per-module battery/PV references; no register or string exposes references; total bus differs by ~13 V between sites | Plausible firmware-family mechanism; **unproven** in either build |
| Zero-sequence voltage injection | CN115037178B and CN116032138B describe common-mode/zero-sequence injection; no telemetry or readable firmware label; bus halves balanced | Plausible modulation implementation; cannot be observed at 60 s Modbus rate; **unproven** |
| Harmonic suppression / active damping | CN116032138B links harmonic gain/notch to bus-half imbalance; firmware contains resonance/LLC/bus fault labels but no notch/damping algorithm strings; no harmonic telemetry | Patent concept documented; **no local firmware proof**; not observable in current registers |
| Neutral point grounding | Manual documents N-PE Relay4 / `NeutralPointGrounding`; firmware strings present in V112351, V120005, V100013; Labor 2026-12-16 EPS event shows relay/neutral reconfiguration dynamics only indirectly (currents shift PCC→inverter; no neutral/relay telemetry) | Hardware/menu documented in all builds; actual relay state and neutral current unmeasured; no evidence of 8K vs 10K topology difference |
| Battery DC/DC converter regulation | Block diagram shows Battery1/2 DC conversion to bus; CN114447993B describes battery module bus-reference control; `0x06D0` buck/boost current is never written by the ARM telemetry parser and reads 0 always (§9.9); battery ~400 V vs bus ~672–685 V; dynamic BMS limits differ (ARI 2.66 A charge vs Labor 13.33 A) | Converter exists in hardware family; actual regulation/threshold differences **unproven**; `0x06D0` is unpopulated in ARM and uninformative at these points |
| PCC feedback and compensation | `0x1060` raw difference is reinterpreted in §9.9: V120005 returns a persisted boolean `PCC Meter Control` field (readback 0/1; default repair 1; no ARM consumer found for meter communication/active-power feedback), while V112351 leaves the `0x1060` response word unwritten/zero and has no field/handler/string; both have `0x1062=40`, bias 0, purchase control raw disabled, `0x1023=0`; CN114447993B anti-backflow DC/AC limit; EP4266527A2 parallel single-phase PCC feedback/anti-countercurrent | Firmware-feature/UI difference confirmed, but **no confirmed configured PCC source-mode difference** and no proof that V112351's unwritten zero selects fallback or alters the active power loop |
| Reactive power regulation | Safety profile difference (1008 vs 608); both `0x1105=0` remote power control inactive, `0x1108=0`, `0x1109=100`; Q registers unsupported/raw 0; firmware has `Power Factor`, `Unbalanced Support`, `SVG` not found as algorithm label; manual documents feed-in/unbalanced support modes | Reactive/grid-support profile difference is real and could interact with the low-PF capacitive network; no direct mechanistic proof; Q measurement missing |
| Grid-connected vs EPS control | Framework menus/strings exist in all builds; V120005 adds EPS RCMU/recovery buffer strings; all stored states are code 2 grid-connected; Labor EPS event shows current shift and AC recovery charge ramp but no internal diagnostics during state 3 | Real state/EPS behavior differences documented, but not linked to sustained charging; no evidence of midpoint-control difference between grid/EPS in these builds |

---

## 5. Ranked hypotheses with confidence levels (Phase 3)

### 5.1 Independent energy-balance constraint

Before ranking causes, the complete stored energy balance from
[Labor sustained zero-PV charging and energy balance](labor-sustained-charging-energy-balance.md)
must be preserved: over 47 sustained near-zero-PCC windows covering 25.93 h
with reported PV1 = PV2 = 0 W, reported battery energy is +896.3 Wh (P word)
or +970.4 Wh (V×I), inverter AC energy is −270.3 Wh, raw PCC energy is
−1.8 Wh, and the unexplained `battery + inverter` residual is **+626.0 Wh
(+24.1 W average; +700.1 Wh / +27.0 W using V×I)**, with strong windows
around 30–45 W. Battery power is derived from the same voltage/current
interface (`P ≈ round(V_raw × I_raw / 10000)` in 10 W LSB; all charging
currents are only ~0.06–0.13 A = 6–13 current LSB). At face value the stored
AC channels do not supply this residual; simultaneously, no negative LOAD
exists and the delta capacitors are permanently connected (they can circulate
reactive/transient energy but cannot supply sustained real energy for 25 h
without a source). Reported near-zero PCC power coexists with ~6.8–8.2 A PCC
phase currents at very low power factor, where a ~1° phase/CT error at
~6 kvar is ~100 W, and reactive Q/S/PF are unavailable (raw zero,
mask-unsupported). The report's decisive missing evidence remains an
independent calibrated synchronized AC + DC measurement. The new DC-bus
diagnostics below do not change this balance and do not establish an
additional energy source.

### 5.2 Ranking table

| Rank | Hypothesis | Confidence for Labor reported charging | Confidence for ARI/Labor regulation difference | Short assessment |
|---:|---|---|---|---|
| 1 | **H7 — Measurement, calibration, timing or sign-convention differences** (battery V×I/derived P offset; low-PF PCC phase/CT error; 10 W quantization; sequential sampling; unavailable Q) | **High** as leading explanation/candidate; physical charging not excluded | **High** as a contributor | Sufficient scale to explain ~24–27 W residual (0.06–0.09 A offset or small phase-angle/CT error), and all battery evidence is same-sensor internal; no independent meter |
| 2 | **H4 — Different handling of capacitive loads and reactive power** (delta capacitors, ~6.8–8.2 A PCC current near zero P, unavailable Q, safety profile 1008 vs 608) | **Medium-high** as boundary/measurement and control-interaction contributor; cannot itself supply sustained energy | **High** relevance | Strongly supported physically and by measured phase currents/PF; no alternative uses stored energy; needs native CHINT Q/PF and capacitor branch currents |
| 3 | **H1 — Different PCC feedback configuration or regulation algorithms** (`0x1060` reinterpreted in §9.9: V120005 boolean `PCC Meter Control` field vs V112351 unwritten zero word; firmware V120005 vs V112351; PCC strings/features; PCC bias/purchase group) | **Low-medium** as sole cause; plausible if a firmware/feature difference changes battery setpoint, but no such link shown | **Medium** as a firmware-feature difference; no confirmed configured source-mode difference | V120005 has a persisted boolean `PCC Meter Control` field/menu/handler at `0x1060`, but no ARM consumer in meter communication or active-power feedback was found; V112351's raw `0` is an unwritten response word, not a “not used” mode. Other raw PCC settings are same; documented SOFAR PCC architecture exists but no control-loop implementation proof; matched Labor excitation absent |
| 4 | **H3 — Different battery converter control thresholds** (configured/dynamic BMS limits, BMS firmware/PCU, temperature/SOC, charge/temperature protections, E-saving/sleep) | **Low-medium** | **Medium** as confounder | Real differences (35/35 A vs 14/14 A configured; 2.66/13.33 A vs 13.33/13.33 A dynamic; BMS V010033 vs 10012), but observed currents far below limits and protection words zero; `0x06D0` is never populated by the ARM telemetry parser and cannot verify converter current (§9.9) |
| 5 | **H2 — Different DC-bus regulation strategies** (midpoint regulation, zero-sequence injection, independent bus references, harmonic/active damping) | **Low** for observed charging anomaly | **Medium-low** for a firmware/control difference | Patents and dedicated `BUS Balanced Circuit` make strategy differences plausible; both sites show tightly balanced bus halves (≤0.4 V), but `0x06CF`/`0x06D0` are unpopulated in ARM and `0x06C5` carries an all-zero telemetry source word, so zero diagnostics cannot establish inactivity; no firm patent/firmware binding exists |
| 6 | **H6 — Hardware differences between models/generations** (HYD 8K vs 10K, capability masks, battery/PCU hardware, board revision) | **Low-medium** | **Medium** as background confound | Real model/rating/capability/BMS differences, but same product family manual/block diagram and both known bus halves balanced; no direct causal link to charging; board revision unread |
| 7 | **H5 — Different neutral or midpoint topology** (N-PE neutral relay, `NeutralPointGrounding`, `BUS_N` topology, delta capacitors on LOAD/EPS) | **Low** | **Low-medium** | Family manual documents Relay4 N-PE and NeutralPointGrounding, and both have delta capacitors; but no stored neutral/relay state, neutral current or board topology difference; delta capacitors have no neutral connection |

### 5.3 Hypothesis details

#### H7 — Measurement, calibration, timing or sign-convention differences (Rank 1)

* **Supporting:** Battery power is derived from the same voltage/current
  sensor words (`P` arithmetically consistent with `V×I`); sustained Labor
  charging is ~0.06–0.13 A (6–13 current LSB), and explaining the 626–700 Wh
  residual by a constant current offset requires only 0.060–0.093 A (or
  24–27 W average across 25.93 h). PCC active power has 10 W LSB and near-zero
  total with ~6.8–8.2 A currents; a small phase-angle/CT error at low PF can
  hide tens of watts. Q/S/PF registers are raw zero and mask-unsupported;
  BMS scaling/sign is unresolved; no independent calibrated meter exists.
  New internal evidence shows normal bus regulation, so a sensor/derived
  artifact or under-reported PCC import is more plausible than a large
  internal DC-bus anomaly.
* **Contradictory:** Battery sign is validated by the EPS discharge event and
  recovery AC-charge ramp; battery charge/discharge counters advance in the
  same direction; an internal inverter AC draw is also present (negative
  inverter energy), so the residual is not only a zero-offset artifact; no
  battery current accuracy specification is available to prove or exclude an
  offset; external energy path is not excluded.
* **Missing:** Independent calibrated DC current/voltage (shunt or clamp) with
  validated scale; synchronized independent 3-phase AC P/I/Q at the PCC/CHINT
  boundary; capacitor branch current; native CHINT register capture; validated
  BMS current scaling.
* **Safest verification:** Measurement-only experiment in section 7; no
  writes, no setting changes, no firmware changes, no capacitor switching.

#### H4 — Different handling of capacitive loads and reactive power (Rank 2)

* **Supporting:** Both sites have permanently connected delta capacitors on
  the physical LOAD/EPS output and large PCC phase currents (~6.8–8.2 A
  Labor; ~7.4–8.0 A ARI current window) while reported PCC active power is
  near zero; historical ARI Emonio evidence shows ~−6.2 to −6.4 kvar at very
  low PF; inverter phase currents (~0.6–0.7 A on-grid at Labor) are far
  smaller than PCC currents, consistent with capacitor/reactive current
  shifting measurement points when grid disconnects (EPS event); safety
  profiles differ (ARI 1008 TOR-A cos phi vs Labor 608); Q is unavailable
  from SOFAR registers; raw `0x1060` readbacks differ (reinterpreted in §9.9
  as a V120005 boolean feature field vs V112351 unwritten zero placeholder,
  not a configured source mode). Labor sustained charging occurs with the same
  delta capacitors connected and near-zero reported PCC P.
* **Contradictory:** A passive capacitor network cannot supply sustained real
  energy; bus voltage and phase-current magnitudes are stable, not discharging
  an energy store; phase currents do not establish real-power import/export
  without phase angle; no independent reactive measurement at Labor; no
  evidence of a specific reactive-control algorithm in firmware.
* **Missing:** Native CHINT synchronized phase P/Q/S/PF; independent calibrated
  meter at PCC/LOAD boundary; capacitor branch current/voltage; phase-angle
  calibration; actual capacitor value/wiring (operator description only).
* **Safest verification:** Passive receive-only CHINT tap + independent
  synchronized meter/current clamps including capacitor legs (non-invasive);
  do not disconnect capacitors or alter wiring/settings.

#### H1 — PCC feedback configuration or regulation algorithms (Rank 3)

* **Supporting:** Firmware versions/features differ: V120005 contains a
  persisted boolean `PCC Meter Control` field/menu/handler (readback at
  `0x1060`, raw ARI `[1]`, default repair 1); V112351 lacks that string/field
  and returns an unwritten zero word for `0x1060` (raw Labor `[0]`). Static
  disassembly (§9.9) corrects the earlier “meter vs not used” interpretation.
  Both have CHINT meters and `0x1062=[40]`; V112351 contains `PCC Limit Scheme
  Config`; documented PCC bias/purchase limits are raw zero/disabled; CN114447993B
  and EP4266527A2 show SOFAR designs using PCC/anti-countercurrent feedback;
  existing ARI/Emonio/SOFAR discrepancies show source/scaling matters.
  Unbalanced Support/feed-in settings are same raw values but effective
  behavior unproven. A non-ARM/DM/DS effect of the V120005 `PCC Meter Control`
  field (or a V112351 source-selection/control difference elsewhere) could in
  principle bias battery/AC regulation, but this is not demonstrated.
* **Contradictory:** No ARM consumer of the V120005 `PCC Meter Control` field
  was found outside menu/readback/write/persistence (§9.9), and V112351's
  `0x1060=0` is a zero-unwritten placeholder, not a configured “not used” or
  meter-disable mode; Labor PCC registers still return plausible nonzero
  currents/P; both sites have Self-use `0x1110=0`, Unbalanced Support
  `0x1038=1`, feed-in limitation `0x1023=0`; no matched Labor active-converter
  data; EP4266527 is a single-phase parallel product; firmware string
  differences prove UI/feature differences, not control-law changes; protocol
  01.08/01.36 specifications specific to these builds are unavailable.
* **Missing:** Whether DM/DS or another subsystem consumes the persisted
  V120005 `PCC Meter Control` field; exact PCC measurement source/polling path
  in V112351; firmware control-loop implementation; native CHINT capture;
  passive measurement of which PCC values correspond to meter vs internal
  calculation; matched operating conditions without settings changes.
* **Safest verification:** Passive meter-bus capture and synchronized
  inverter/Emonio/native CHINT comparison during natural operation; do not
  write `0x1060` or any configuration register.

#### H3 — Battery converter control thresholds (Rank 4)

* **Supporting:** Confirmed differences in configured battery limits
  (ARI 35/35 A, Labor 14/14 A), dynamic pack limits (ARI 2.66/13.33 A,
  Labor 13.33/13.33 A), DOD/EOD (80/80% vs 90/90%), BMS firmware/PCU/BDU
  (ARI V010033/V010011 vs Labor 10012/older archive), BMS alarm bit 28 only
  on ARI, temperatures (~8 °C vs 23 °C) and SOC (current ~66% vs 80%);
  V120005 release notes add battery temperature protections, SOC calibration,
  E-Saving/sleep; CN114447993B describes independent battery bus reference.
  A different low-current threshold/floor or state-dependent offset could
  sustain a small reported battery current.
* **Contradictory:** Observed charging currents (~0.06–0.2 A) are far below
  both configured and dynamic limits (2.66 A and above); BMS protection words
  are zero; voltages ~400–407 V are normal mid-SOC; ARI also charges with PV;
  both run Self-use; `0x06D0` buck/boost current is never written by the ARM
  telemetry parser (§9.9) and cannot show converter threshold behavior; no
  register exposes a charge-current floor other than existing Passive `Blo` on
  ARI (not active at Labor; Labor Self-use).
* **Missing:** Independent DC current; PCU/DC-DC telemetry and raw battery
  converter current; continuous BMS limits/temperature/SOC with validated
  scales; evidence of any active current threshold at 0.06–0.13 A.
* **Safest verification:** Independent DC clamp/shunt synchronized with
  read-only BMS/PCU snapshots during natural operation; no battery/firmware
  setting changes.

#### H2 — DC-bus regulation strategies (Rank 5)

* **Supporting:** Manufacturer manual shows a dedicated `BUS Balanced
  Circuit` and `BUS_N` midpoint; protocol exposes bus halves and balance
  current; patents CN115037178B (modulation-ratio-limited midpoint balance
  with zero-sequence/common-mode coupling), CN116032138B (harmonic-notch/gain
  and zero-sequence adjustment based on bus-half difference), CN114447993B
  (independent module bus references), and ZL202222105370.4 (bus-midpoint
  balancing circuit) demonstrate SOFAR invests in both circuit and
  control-law solutions; firmware versions differ in age/features; SZSE says
  CN115037178B is integrated software+hardware in PV inverters. This makes a
  firmware-dependent regulation/strategy difference plausible.
* **Contradictory:** Both devices maintain bus halves extremely close
  (≤0.4 V difference; 47% exactly 0.0 V) with `0x06C5=0` in all 764 samples,
  including Labor charging windows; no imbalance or balance-current
  correlation with charging; total bus difference (~672 vs ~685 V) is
  explainable by operating point/battery/PV state; no readable firmware
  midpoint/zero-sequence algorithm labels; no patent/model/firmware binding;
  static ARM analysis (§9.9) shows `0x06CF`/`0x06D0` are unpopulated fields
  never written by the telemetry parser and `0x06C5` copies an all-zero
  incoming telemetry word, so these zero diagnostics carry no physical
  inactivity evidence; no low-frequency evidence of switching behavior.
  ARM writes `0x06CC = 0x06CD + 0x06CE` from two separate source words in
  that telemetry parser, not two halves derived from a single total.
* **Missing:** Whether the all-zero incoming `0x06C5` word is a true zero,
  upstream placeholder or unsupported channel; firmware control-loop/
  implementation evidence; sub-second/switching observability; matched
  operating conditions; manufacturer confirmation of algorithm presence in
  specific firmware/model.
* **Safest verification:** Read-only comparison of `0x06C4–0x06D0` across
  naturally occurring operating transitions (if allowlist authorized) and
  independent DC-bus/external energy measurements; no live internal
  high-voltage probing, no firmware modification. Patent presence alone is
  insufficient to assign causality.

#### H6 — Hardware differences between models/generations (Rank 6)

* **Supporting:** HYD 10KTL-3PH vs HYD 8KTL-3PH rated power/current; capability
  masks differ (ARI extra AC total-Q/phase-P bits, battery2 fields, basic
  config `0x1012`); battery BMS/PCU/BDU versions differ; hardware version
  `0x044D` returns coarse `V001` on both; different firmware generations.
  Different hardware/rating/board revision can affect losses, sensor scaling,
  thresholds and thermal derating.
* **Contradictory:** Same product-family manual/block diagram, same BMS
  manufacturer/protocol code, same CT ratio and CHINT meter model, both have
  dedicated `BUS Balanced Circuit` and DC/DC stages; both show nearly
  identical bus-half balance behavior; hardware `V001` identical; no evidence
  of a board/component fault; model rating does not obviously create a
  sustained zero-PV charging residual at ~30–50 W while PV/AC balance is
  near zero.
* **Missing:** Model/board-revision-specific schematics/BOM; `0x044D`
  decoding; service diagnostics/calibration data; independent measurements;
  matched operating points.
* **Safest verification:** Compare official model-specific manuals/parts
  lists and documented hardware differences; use external calibrated
  measurements; no internal high-voltage inspection or hardware modification.

#### H5 — Neutral or midpoint topology (Rank 7)

* **Supporting:** Manual documents Relay4 N-PE and two system neutral/PE
  arrangements (`NeutralPointGrounding` enable/disable), and firmware strings
  include `NeutralPointGrounding`/`N-PE fault` in all generations; both
  installations have delta capacitors on LOAD/EPS; neutral/grounding path can
  affect common-mode/zero-sequence currents and capacitor current distribution;
  safety/region profile differs (1008 vs 608); hardware family includes
  `BUS_N` midpoint and `BUS Balanced Circuit`.
* **Contradictory:** Delta capacitors are delta-connected (no neutral
  connection), so a neutral relay difference alone would not directly supply
  real charging energy; both bus halves are balanced; no neutral current,
  neutral voltage, relay state or PE current was acquired; product-family
  diagram applies to both models; no evidence of different `BUS_N` topology
  between 8K/10K boards.
* **Missing:** Actual relay/NeutralPointGrounding configuration readback or
  documented mapping; neutral/PE current and voltage measurements; exact
  wiring topology at both sites; board schematic comparison; capacitor
  connection point verification.
* **Safest verification:** Document existing wiring/topology and read allowed
  configuration states (no writes); external non-invasive clamp on neutral/
  PE/capacitor legs if authorized and safe; do not probe internal high
  voltage or switch neutral/grounding relays.

---

## 6. Missing evidence

1. **Independent calibrated AC measurements at Labor:** synchronized 3-phase
   voltage, current, signed active/reactive/apparent power and PF at the
   PCC/CHINT meter boundary and, if possible, at the LOAD/EPS/capacitor
   boundary. No native CHINT raw capture or independent Labor meter exists in
   the retained evidence; SOFAR PCC Q/S/PF registers are zero/mask-unsupported.
2. **Independent calibrated DC battery measurements at Labor:** validated
   battery string current/voltage (calibrated clamp/shunt) and validated BMS
   current scaling/sign; current evidence is the same inverter V/I sensor and
   derived 10 W power word.
3. **Capacitor branch evidence:** non-invasive capacitor leg currents/phase
   angles (and documented capacitor value/connection point) to test whether
   capacitor reactive current/CT boundary/phase-angle error accounts for
   hidden active exchange. Capacitor state must remain unchanged during the
   first experiment.
4. **Physical validity of internal zero registers:** static ARM disassembly
   (§9.9) shows `0x06CF` (`Voltage_Bus_LLC`) and `0x06D0`
   (`Current_BuckBoost`) are never written by the ARM telemetry parser or
   response builder in either build (unpopulated fields), while `0x06C5`
   (`Current_Bus_Balance`) is copied from an incoming telemetry-frame word
   that was zero in all 764 captured observations. Missing: whether that
   upstream word is a true zero, a placeholder, or an unsupported channel;
   manufacturer/DM/DS confirmation or authorized read-only comparison across
   transitions is still needed. Current ARI live internal reads are blocked by
   the gateway allowlist (`TransportConfigurationError`), and Labor has no
   fresh internal observations after 2026-12-17.
5. **Firmware/algorithm binding:** no firmware-specific register semantics
   for protocol 01.08/01.36; no release note for Labor 608 safety package; no
   proof of which of CN115037178B/CN114447993B/CN116032138B/ZL202222105370.4
   (if any) is active in each firmware/model. Static disassembly in §9.9
   establishes specific ARM register construction/field-reference facts but
   no source/symbol binding to a patent control law; static strings cannot
   prove implementation.
6. **ARI zero-PV internal-bus comparison:** successful internal diagnostics
   are absent during ARI's zero-PV Passive charging windows (gateway
   allowlist blocked internal ranges); ARI internal observations all had
   PV1 ~150–200 W. A direct ARI/Labor comparison at matched zero PV would
   require either unaffected operating conditions or separate authorized
   read-only acquisition; do not alter settings just to match.
7. **Neutral/grounding and EPS state evidence:** actual `NeutralPointGrounding`
   / N-PE relay state, neutral/PE currents, current ARI `0x1029` raw read
   after LCD enable (stored `[0]` is stale), and internal diagnostics during an
   EPS/off-grid transition (Labor's 14:44–14:48 event has no internal sample).
8. **Firmware/BMS identity details:** per-module BMS/PCU firmware, BDU
   version readback, BMS alarm bit 28 meaning, validated cross-version BMS
   capacity/temperature/current scales.
9. **Consumer of the V120005 `PCC Meter Control` field:** static ARM tracing
   finds no reader of `0x04001934` outside menu/readback/write/persistence.
   Whether DM/DS firmware, another subsystem, or an external meter-control
   path consumes it—and thus whether it affects meter communication or
   active-power feedback—is unresolved; similarly the PCC source/polling path
   in V112351 is not established from `0x1060=0`.

---

## 7. Recommended next controlled experiment

### 7.1 Objective and hypothesis discrimination

Conduct a **measurement-only, synchronized, independent energy-balance
audit at Labor during a naturally occurring sustained zero-PV battery-charging
window**, without touching its settings, firmware, wiring configuration or
delta capacitors. This single experiment can discriminate the leading
hypotheses:

* If calibrated DC battery power is materially below the inverter-reported
  ~30–50 W while calibrated AC measurements confirm near-zero net grid power,
  H7 (battery current offset/derived power artifact) becomes leading.
* If calibrated DC charging is real and calibrated AC input/import at the
  PCC/CHINT boundary is also ~25–45 W (hidden by low-PF phase/CT error or
  capacitor current), H4/H1 (measurement boundary/capacitive reactive
  interaction/PCC feedback) becomes leading and the energy source is external
  grid import.
* If calibrated DC charging is real, calibrated AC input is absent and an
  internal auxiliary/DC path is observable only indirectly (e.g. unexplained
  efficiency/boundary), H3/H2/H6 remain candidates requiring further
  manufacturer/internal evidence; do not infer a novel energy source.
* If calibrated AC and DC both match the inverter telemetry, the residual
  must be resolved by checking the full set of AC boundaries (LOAD/EPS,
  capacitor branches, CHINT vs independent meter) and auxiliary/standby
  consumption rather than assuming an additional source.

### 7.2 Minimum measurement set and procedure constraints

* **Independent AC meter/logger (calibrated):** 3-phase voltage and current
  with per-phase and total signed P/Q/S/PF and energy, synchronized UTC and
  raw sample logging, connected at a documented point common to the
  PCC/CHINT/inverter boundary. A second clamp/logger at the LOAD/EPS or
  capacitor boundary if safely accessible, to separate capacitor current.
* **Independent DC clamp/shunt (calibrated):** battery string voltage and
  current with documented polarity/scale, synchronized UTC, placed so it
  measures the actual battery current rather than inverter telemetry.
* **Optional non-invasive capacitor branch clamps:** one per delta leg (or
  equivalent safe clamp arrangement) to measure capacitor leg currents and
  phase angles; **do not disconnect/reconfigure capacitors**.
* **Optional passive CHINT RS485 tap:** galvanically isolated receive-only
  tap on the existing meter bus (no transmitter, no bus loading change, no
  second master), capturing requested addresses, raw words and native phase
  P/Q/S/PF if actually polled, synchronized with inverter timestamps; follow
  the existing [physical integration procedure](../chint-physical-integration.md).
* **Existing read-only inverter acquisition:** preserve current monitoring
  and timestamps; where possible include `0x06CC` and existing essential
  channels, but do not change acquisition scheduling or gateway/configuration
  for the experiment. If the operator separately authorizes restoring
  read-only `0x06C4–0x06D0` allowlist access, that can be recorded in the same
  window, but it is not required for the decisive AC+DC measurement.
* **Duration and selection:** capture naturally occurring sustained charging
  intervals (e.g. ≥15–30 min steady-state plus transition context), or all
  sustained intervals within a bounded window; log coverage, gaps, clock
  offsets and raw words. Do not wait for or create an artificial state by
  changing Labor.
* **Safety/authorization:** operator-approved safe access to external
  measurement points; no inverter writes, no firmware changes, no service
  restarts, no production config or scheduling changes, no changes to Labor;
  no live internal high-voltage probing.
* **ARI follow-up:** do not change ARI to force a match. Repeat equivalent
  independent AC/DC measurements at ARI under its existing PV-supported and
  naturally occurring zero-PV conditions, accounting explicitly for PV DC
  input and existing delta capacitors; only compare matched operating states
  and report differences in battery/converter telemetry, BMS state, firmware
  and PCC-source/`PCC Meter Control` behavior as confounders (without
  interpreting V112351's `0x1060=0` as a configured mode).

### 7.3 What would falsify each leading hypothesis

| Experiment outcome | Interpretation |
|---|---|
| Independent DC battery current ≈ 0 A while inverter reports +0.06–0.13 A sustained, and AC input ≈ 0 | Battery sensor/derived-power artifact (H7) strongly supported; no physical charging at that scale |
| Independent DC current confirms +0.06–0.13 A, independent AC PCC/CHINT shows ~+25–45 W grid import while SOFAR PCC reports ~0 | Physical charging from hidden/under-reported grid import; measurement boundary/low-PF phase-angle/CT or PCC-source issue (H4/H7/H1) |
| Independent DC confirms charging, AC meter at PCC shows near-zero, but capacitor/LOAD boundary shows significant real/reactive current or phase-angle discrepancy | Capacitor/reactive boundary or measurement-point discrepancy (H4) |
| Independent DC confirms charging with no AC import at any accessible boundary and normal conversion loss | Need review of auxiliary/DC paths, battery converter thresholds or control state (H3/H2/H6); cannot claim additional source without further evidence |
| `0x06C5/CF/D0` remain 0 across all operating states even with confirmed battery converter current | Static ARM analysis already shows `0x06CF`/`0x06D0` are never populated by the telemetry parser and `0x06C5` copies an all-zero incoming telemetry word; do not use these zeros to infer converter or midpoint behavior without upstream/DM/DS evidence |

---

## 8. Additional measurements genuinely required

| Measurement | Why genuinely needed | Priority / constraint |
|---|---|---|
| Independent calibrated 3-phase AC P/Q/S/PF/energy at Labor PCC/CHINT boundary during sustained zero-PV charging | Separates real import/export from low-PF phase-angle/CT error and 10 W quantization; decisive energy balance | **Required first**; external, read-only, no setting changes |
| Independent calibrated DC battery voltage/current (clamp/shunt) | Tests whether reported ~30–50 W charging is physical vs battery current offset/derived power artifact | **Required first**; external, read-only |
| Non-invasive delta capacitor leg currents/phase angles (documented connection point) | Tests capacitor-current ownership/CT boundary and reactive circulation; can explain large PCC currents at near-zero P without changing capacitor state | **High value**, non-invasive; do not disconnect capacitors |
| Passive receive-only CHINT RS485 capture (native phase P/Q/S/PF/current words) | Reveals what the inverter polls/uses vs SOFAR PCC registers and what PCC source/polling path V112351 uses (its `0x1060=0` is unpopulated, not a mode); detects native Q/PF sign/phase | **High value**, requires isolated receive-only tap and separate authorization; no second master/transmit |
| Read-only `0x06C4–0x06D0` across known natural transitions (if operator authorizes allowlist update) | Tests whether the all-zero `0x06C5` telemetry source changes and whether bus halves respond to PV/battery/load/grid changes; `0x06CF`/`0x06D0` are unpopulated in ARM and cannot resolve LLC/buckboost; cannot resolve switching behavior | **Medium**; no config change now; keep low priority relative to independent meter |
| Current ARI/Labor `0x1029` EPS raw read + NeutralPointGrounding/neutral relay/neutral current documentation | Resolves stale EPS snapshot and neutral/grounding confound; neutral current helps H5 | **Medium**; read-only or non-invasive clamp; no relay/settings changes |
| Validated BMS/PCU raw logging (raw words, scale/sign study) plus independent temperature/SOC context | Checks whether BMS/PCU limits or state explain battery converter/temperature-dependent charging | **Medium**; existing read-only acquisition, no writes |
| Firmware/model-specific manufacturer confirmation and, if available, non-ARM/DM/DS analysis: which patent/algorithm is implemented in V112351/V120005; upstream source of all-zero `0x06C5`, and meaning/behavior of `0x06CF`/`0x06D0`; whether any subsystem consumes the V120005 `PCC Meter Control` field; V112351 PCC source/polling path; safety 608 package; PCU/BDU compatibility | Register-path static analysis (§9.9) is established, but no source/symbol control-law binding or non-ARM consumer proof exists; required before attributing any hypothesis to firmware/patent | **Required for full mechanistic conclusion**; no firmware change/update |

---

## 9. Addendum (2026-12-20) — PCC configuration, PCC Meter Control, measurement fallback, direction switching and diagnostic-validity reassessment

Status: strictly read-only follow-up using existing persisted evidence,
public manufacturer/patent documents and read-only static ARM disassembly
(§9.9). No inverter writes or settings changes, gateway allowlist changes,
firmware changes, service restarts, Viewer changes, or Labor changes were
made. This addendum extends sections 1–8; **§9.6 updates the hypothesis ranking
in §5.2** where the evidence has changed, and **§9.9 supersedes earlier
interpretations of `0x1060` and clarifies the internal diagnostic zero
fields**.

### 9.1 Verified PCC configuration comparison

The following values are the latest successful stored readbacks found in the
existing production database and preserved snapshots. No unavailable value is
assumed to default to zero or disabled.

| Configuration item | ARI (`inverter_home`) | Labor (`inverter_lab`) | Verified status / qualification |
|---|---|---|---|
| `0x1060` readback / older “PCC sampling mode” interpretation | raw `[1]` (latest 2026-12-14 17:13:01 UTC; also 2026-12-12 16:50:41 UTC) | raw `[0]` (latest 2026-12-14 17:13:03 UTC; also 2026-12-12) | **Raw difference confirmed, but interpretation corrected by §9.9:** V120005 writes this response word from a persisted boolean `PCC Meter Control` field (`0x04001934`; invalid/uninitialized NVM repair default 1; readback only 0/1; writes 1–4 coerce to 1). V112351 never writes the `0x1060` response word after clearing its buffer and has no `0x1060` handler/field/label; its raw `0` is a zero placeholder, **not** the documented 0–4 “not used” selector. `config_battery_mask` declares `0x1060` unsupported on both; read was via reviewed mask exception. |
| PCC power bias `0x1069` | raw `[0]` = 0 W (bounded research read 2026-12-14 17:13:01 UTC); LCD 2026-12-11 `PCC power bias 000W` | raw `[0]` = 0 W (bounded research read 2026-12-14 17:13:03 UTC) | **Observed raw zero on both; ARI LCD corroborates 0 W.** V1.22 row 569: I16 ×1 W, range −300…+300; V1.39 row 10 `PCC bias power` ±300; manual V13.2 §7.4.3 item 13 documents ±300 W correction (example −100 W). Mask declares address unsupported on both; no independently acquired Labor LCD/status confirmation. No stored evidence of a nonzero bias. Static readback paths populate this word in both builds (§9.9). |
| PCC Meter Control | V120005 ARM has the menu string and a persisted boolean field at `0x04001934`; menu state and `0x1060` readback expose it; invalid/blank NVM repair default is raw `1`; write handler accepts 0–4 but stores 1 for any nonzero value | V112351 ARM lacks the string, field write/read assignment and `0x1060` handler; `0x1060` returns zero because its response buffer is never populated there | **ARI raw `1` is consistent with an enabled/default-repaired V120005 boolean setting; Labor has no equivalent exposed setting** (see §9.9). No reviewed protocol/manual names a `PCC Meter Control` Modbus register; the string is bound to `0x1060` only by static V120005 code. Static ARM reference tracing found **no consumer** of the field in meter communication or active-power feedback; downstream effect in DM/DS or another subsystem is unproven. ARI `Ele meter state: Identified Success` (2026-12-11 LCD photograph) remains separate meter-status evidence. |
| PCC Purchase Control enable `0x106A` | raw `[0]` = disabled/purchase limit off (bounded read 2026-12-14 17:13:01 UTC); LCD 2026-12-11 `PCC Buy Control Disable` | raw `[0]` = disabled/purchase limit off (bounded read 2026-12-14 17:13:03 UTC) | **Raw disabled on both; ARI LCD corroborates Disable.** Mask declares unsupported on both. V1.22 row 570 / V1.39 row 11 (`0` prohibit/prohibited, `1` enable); manual V13.2 §7.4.3 item 12 describes PCC Buy Control. |
| PCC Purchase Power Control limit `0x106B` | raw `[0]` = 0.0 kW under V1.22 ×100 W scaling (bounded read 2026-12-14 17:13:01 UTC), **but ARI LCD 2026-12-11 shows `PCC Buy Power Control 0003.0kW`** | raw `[0]` (bounded read 2026-12-14 17:13:03 UTC); no LCD/app confirmation | **Conflict / effective value not established.** The raw zero is mask-declared unsupported and cannot be promoted to “0.0 kW”. ARI LCD indicates 3.0 kW while purchase control is disabled; Labor effective limit is **unknown**. Do not assume defaults or write either value. |
| Feed-in limitation mode `0x1023` / power limit `0x1024` | `0x1023=[0]` disabled; `0x1024=[0]` raw 0 W (latest verified readback 2026-12-20 19:41:53 UTC after prior controlled test restoration; earlier 2026-12-14) | `0x1023=[0]` disabled; `0x1024=[0]` raw 0 W (latest 2026-12-18 16:39:09 UTC) | **Both disabled / 0 W raw.** Mask-supported both. V1.22/2021 enums differ for modes 1/2/3, but mode 0 = disabled is common to both; limit is inactive while disabled. No stored difference. |
| Unbalanced Support `0x1038` / Parallel Control `0x1035` | `0x1038=[1]` enabled (latest stored 2026-12-14 17:13 UTC; LCD 2026-12-19 Enable); `0x1035=[0]` disabled | `0x1038=[1]` enabled (latest 2026-12-18 16:39:09 UTC); `0x1035=[0]` disabled | **Both raw enabled; parallel prerequisite disabled.** Manual V13.2 §7.4.3 item 11 says Unbalanced Support requires the supplied three-phase smart meter and correct meter-phase correlation for independent per-phase output current; default is disabled. Stored raw `1` does not prove effective per-phase control; ARI app/LCD enable attempt had earlier failed per operator history while LCD later shows Enable. |
| Meter identification / communication status | LCD 2026-12-11 `Ele meter state: Identified Success`; stored supported fault words all zero in 2,981 fault-word blocks checked through 2026-12-20 20:45 UTC | No equivalent LCD/app meter-status observation in retained evidence; stored supported fault words all zero in 381 fault-word blocks checked through 2026-12-20 20:45 UTC | **ARI positive meter identification is operator-photograph evidence, not a Modbus status register; Labor meter identification/health is unknown.** Neither inverter exposes a positive meter model/communication-status register in the acquired map. Fault ID 105 `MeterCommFault` exists in the V1.22 map, but fault-map applicability and complete fault coverage are unverified; all-zero fault words are not proof of meter health. `0x1060=0` at Labor is not absence of the physical CHINT meter. |
| Phase assignment / CT calibration | `0x1062=[40]` (latest 2026-12-16 07:41:56 UTC; earlier 2026-12-14); manual CT Calibration menu available (directly connected CT systems); operator-reported physical phase-assignment check from prior ARI/home isolation research | `0x1062=[40]` (latest 2026-12-17 08:11:11 UTC; earlier 2026-12-14); no stored CT calibration result or phase-map evidence | **Configured CT ratio is identical `40`, not proof of physical CT ratio, direction or phase assignment.** Manual V13.2 §5.4 describes System A direct CTs (3000:1), System B smart meter + CTs (200 A/5 A default), System C directly connected smart meter (default; no additional meter configuration required); §7.4.3 item 9 CT Calibration corrects direction and grid-phase assignment only for directly connected CTs. No Modbus register exposes calibration success or per-phase mapping; Labor wiring/phase mapping is not digitally verified; operator ARI check is reference context only. `0x1011` input-channel configuration (`ARI [128,0,1,2]`, `Labor [128]` read) concerns PV/battery input channels, not AC meter phase assignment. |
| Other PCC-related configuration | `0x1061` resonance sensitivity and `0x1063` hard anti-back-flow switch: no stored readback found | same: unknown | Mark **unknown**; not in reviewed acquisition/plans; do not infer defaults. |

**Configuration conclusion.** The only observed raw PCC-related readback
difference is `0x1060` (`[1]` vs `[0]`), but after static verification (**§9.9**)
this is **not** a confirmed configured “meter vs not used” source-mode
difference: V120005 returns a persisted boolean `PCC Meter Control` field
(default repair 1; readback only 0/1), whereas V112351 returns an unwritten
zero word because that firmware has no field assignment, handler or label.
Static ARM analysis found no consumer of the V120005 boolean field in meter
communication or active-power feedback, so its functional effect is unproven;
V112351's zero cannot be treated as a selected source mode or disabled meter.
PCC power bias is observed zero on both (ARI also LCD-corroborated), purchase
control is raw-disabled on both (ARI LCD-corroborated), feed-in limitation is
disabled on both, Unbalanced Support is raw-enabled on both with parallel
disabled, and configured CT ratio is 40 on both. The purchase-power limit has
a real raw-vs-LCD conflict on ARI and is unknown effectively at Labor.
Therefore bias, purchase enable, feed-in limitation mode and stored Unbalanced
Support **do not** explain the ARI/Labor difference in the retained
configuration evidence. The remaining axes are a firmware-version/feature
difference (V120005 `PCC Meter Control` field/menu vs V112351 omission and the
different string/UI set), unverified consumption of the persisted V120005 field
outside the ARM image (DM/DS or other subsystem), V112351's actual PCC
source/polling path, and unverified physical CT/phase/meter wiring/status.

### 9.2 Manufacturer source findings: PCC source selection and fallback

#### HYD 3–6K-EP manual (different model family; explicit fallback documented)

The official
[HYD 3–6K-EP user manual](https://www.sofarsolar.com/upload/file/20250408/1744094231359020069.pdf)
(105 pages; file dated 2025-02-06) documents under **6.3.2 Advanced Settings
→ 10. Set PCC Meter** (PDF pages 73/79, printed pages 69/75):

* The user can enable/disable “Set PCC Meter” to switch the meter on/off.
* With **Enable**, if the PCC meter is not connected, fault `ID105` appears;
  with the meter connected but communication misconfigured, `ID105` occurs
  (requires protocol n.1/n.2 and address 1).
* With **Disable**, connecting the PCC meter produces no fault. **“If CT is
  connected, the PPC [PCC] power is the power calculated by the CT sampling
  current. If CT is not connected, the PCC power is the power output by the
  inverter to the grid.”**

This is explicit confirmation that SOFAR firmware in an EP-family inverter can
populate/report PCC power through a fallback path when the external meter is
disabled. It applies to HYD 3–6K-EP, not automatically to HYD 5–20KTL-3PH or
to V120005/V112351; in particular, V112351's `0x1060=0` is now known to be an
unwritten zero placeholder rather than that meter-disable control (§9.9), so
this EP fallback rule cannot be mapped onto V112351 through `0x1060=0`.

#### HYD 5–20KTL-3PH manual V13.2 and later revisions

The official
[HYD 5–20KTL-3PH V13.2 English manual (2025-07-31)](https://downloads.sofarsolar.eu/wp-content/uploads/sofar/Manuals/EN/HYD%205-20KTL-3PH_User%20Manual_with%20SH-20-digit%20SN_2025-07-31%20(Available%20from%202024)_V13.2_en-EU.pdf)
was reviewed at **§5.4 Smart Meter/CT** (printed pages 42–45) and **§7.4.3
Advanced Settings** (printed pages 91–97, especially items 9 and 11–13):

* §5.4 states: **“The inverter's generation and feed-in limit functions
  require the use of an external measurement device to obtain grid
  information.”** Three physical system configurations are documented:
  System A direct measurement with CTs (3000:1), System B measurement with
  smart meter + CTs (200 A/5 A default), System C directly connected smart
  meter (default configuration). It does not describe an internal fallback to
  CT or inverter output power when the meter is disabled; it also does not
  define V112351's unwritten `0x1060=0` word.
* §7.4.3 item 9 **CT Calibration** is for correcting direction and grid phase
  assignment of CTs directly connected to the inverter (battery and grid
  connected; load preferably off).
* Item 11 **Unbalanced Support**: default disabled; with the supplied
  three-phase smart meter and this option enabled, per-phase output current
  responds independently; the phase on the smart meter must correlate with
  the phase wired into the inverter; interacts with EPS startup.
* Item 12 **PCC Purchase Control**: PCC Buy Control enables/disables PCC power
  control; PCC Buy Power Control is the maximum purchase power from PCC.
* Item 13 **PCC power bias**: adjusts PCC power error; adjustment range
  **±300 W**; explicit example: if PCC target is 0 W but the customer meter
  shows 100 W feed-in, set bias to −100 W so PCC reaches 0 W.
* No menu item named **`PCC Meter Control`** and no source-selection enable/
  disable/fallback description appears in V13.2 §5.4 or §7.4.3. The same is
  true of the official 2024-10-14 manual and the 2026-03-12 HYD 5–20KTL-3PH
  manual (which still shows items 12 PCC Purchase Control and 13 PCC power
  bias but no PCC Meter Control/four-option selector).

The manufacturer protocol V1.39 (§5.3.3) likewise documents `0x1060` as
“PCC power acquisition device configuration” with options 1 Electricity
meter / 2 CT / 3 ARPC / 4 Logger, `0x1061` resonance detection sensitivity,
`0x1062` CT ratio, `0x1063` hard anti-back-flow switch, `0x1069` PCC bias
power (−300…+300), `0x106A` purchase total power limit enable and `0x106B`
total limit. It contains **no register named `PCC Meter Control`** and no
enable/disable fallback register beyond `0x1060`/`0x1063`. Static verification
(§9.9) shows that this documented 1–4 selector does **not** match either
installed firmware's `0x1060` behavior: V120005 reads/writes a boolean 0/1
`PCC Meter Control` field and coerces written values 1–4 to 1, while V112351
leaves `0x1060` as an unwritten zero response word. Documentation alone
therefore cannot supply the effective semantics for either installed build.

**Cross-family corroboration only.** Newer, different HYD-family manuals do
document user-facing PCC meter/CT enable/disable functions: the
[HYD-5-20K-LT1 manual (2026-09-04)](https://downloads.sofarsolar.eu/wp-content/uploads/sofar/Manuals/EN/HYD-5-20K-LT1_User%20Manual_2026-09-04_V1.2_en-EU.pdf)
documents `15. PCC Meter/CT` (“must be enabled” if a CT or energy meter is
used at PCC; “must be disabled” if neither is used; enabled by default;
incorrect configuration may cause abnormal operation or false fault alarms);
the HYD-14.9–30K-T1 manual documents `16. PCC Meter/CT` enable/disable. These
are different product families and do not establish the HYD 5–20KTL-3PH
V120005 register mapping, but they show that SOFAR treats PCC meter/CT
enablement as a real configuration function affecting operation/alarms.

### 9.3 Independent firmware string verification and PCC Meter Control assessment

Read-only raw byte-string search of the extracted official binaries
independently confirms the four-string table and extends it to DM/DS and the
historical archive:

| String | V112351 ARM | V120005-2025 ARM | V120005-2026 ARM | V112351 / V120005 DM & DS | V100013 ARM (historical) |
|---|---:|---:|---:|---:|---:|
| `PCC Purchase Control` | 1 (offset 0x660f4) | 1 (0x6af7c) | 1 | 0 / 0 | 0 |
| `PCC power bias` | 1 (0x66430) | 1 (0x6b308) | 1 | 0 / 0 | 0 |
| `Unbalanced Support` | 1 (0x66728) | 1 (0x6b618) | 1 | 0 / 0 | 1 (0x5f7f4) |
| `PCC Meter Control` | **0** | **1 (0x6af94)** | **1** | 0 / 0 | **0** |

The V120005-2026 package contains ESHV_ARM identical by SHA-256 to the
2025-04-14 package, so the string is present in both V120005 archives. In the
V120005 ARM string table it occurs once as a standalone English label,
directly adjacent to `PCC Purchase Control` and before `Dry Contact Control`.
Both V112351 and V120005 ARM images also contain `Ele meter state`,
`Identified Success`, `MeterCommFault` and `CT Calibration`/`Start CT
Calibration?`; V112351 contains `PCC Limit Scheme Config` and `PCC Limit bit`
whereas V120005 contains `PCC Limit bit` without the standalone `PCC Limit
Scheme Config` string. The DM/DS images contain none of these UI strings.

**What `PCC Meter Control` is — verified binding, unproven functional effect.**

* It is a **user-visible V120005 menu label bound by static code to a
  persisted boolean field** (`0x04001934`, readback word at register `0x1060`;
  see §9.9). V120005 menu handler `0x52DD0` reads that field into the toggle
  state, confirmation handler `0x52E9C` writes the selected value back and
  saves it, and register-write handler `0x56C8C` handles address `0x1060`,
  width 1, accepts 0–4 but stores boolean `1` for any nonzero value and `0` for
  zero, then saves. The load/validate routine `0x4BFD0` reads NVM offsets
  `0x9B0`/`0x29B0` and repairs invalid values (`>1`) to raw `1` via `0x4BE94`.
* **No reviewed protocol or HYD 5–20KTL-3PH manual maps the string to a
  documented register**, and static code shows its semantics differ from the
  V1.39 1–4 source-enum documentation: V120005 can only return 0/1, not 2–4.
  The label/menu and persisted field are consistent with a newer boolean
  PCC-meter control/enable feature, but **the ARM image contains no reader of
  this field outside menu/UI, Modbus readback/write and NVM persistence**
  (§9.9). Its effect on meter polling, meter communication, PCC measurement
  source or active-power feedback is therefore **not established**; any such
  effect would have to occur in DM/DS or another subsystem consuming the
  persisted setting, which was not proven here.
* **V112351 lacks the string, the field assignment, the `0x1060` handler and
  any read of a corresponding +0x34 field.** Its response builder clears an
  80-byte stack buffer and never stores to the `sp+0x40` word corresponding to
  `0x1060`; raw Labor `0` is therefore a zero-initialized placeholder, not the
  V1.22/V1.39 “0 not used” selection. Labor's actual PCC source/polling path
  cannot be inferred from `0x1060`.
* ARI's stored raw `[1]` is consistent with the V120005 boolean field being
  enabled (and with invalid/blank-NVM default repair to `1`); with n=1 per
  firmware and no consumer found in ARM, this does not prove control-law
  behavior. ARI's earlier `0x1060=[1] = meter` label and Labor's `0x1060=[0] =
  not used` label in §2.5/§3/§5 are superseded by §9.9.
* No V112351 or V120005 release note mentions `PCC Meter Control`; the
  V120005 release note lists feed-in priority, SOC calibration, battery
  temperature protections, TOU/timing, BTS/EPS changes, not a PCC-meter
  algorithm change.

### 9.4 PCC measurement-source and fallback assessment from historical data

#### What the documents do and do not establish

For HYD 3–6K-EP, disabling the meter explicitly falls back to CT-sampled power
if CT is present, otherwise to inverter grid-output power. For HYD 5–20KTL-3PH
V13.2, the manual only says generation/feed-in-limit functions require an
external measurement device and documents System A/B/C; it does **not**
describe what populates the Modbus PCC registers when a meter is disabled or
what V112351 does. Static analysis (§9.9) shows V112351 has no `0x1060` field
and always returns an unwritten zero there, so its raw `0x1060=0` (Labor) is
**not** a configured meter-disable or “not used” option. The V1.22/2021 option
“`0` not used” and the EP fallback rule cannot be stretched to V112351 without
evidence. Both installations have an operator-confirmed CHINT DTSU666; raw
`0x1060=0` does not mean the meter is physically absent.

#### Historical Labor measurements (canonical 103,108 cycles; 103,022 with AC block)

| Comparison / statistic | Result | Interpretation |
|---|---|---|
| PCC total active power | mean −0.001 W, median 0 W, sd 14.97 W, range −630…+860 W; **zero in 74.8% of cycles** | Near-zero quantized total, varying occasionally during transients/load events |
| All three PCC phases exactly zero | **76,896 / 103,022 = 74.6%** of AC cycles | Most cycles have no nonzero PCC phase word at all |
| PCC phase zero fractions | L1 90.0%, L2 89.6%, L3 87.2% | Phase words mostly 0 W with occasional ±10 W/step quantized excursions |
| Inverter AC total | mean −3.34 W, median −10 W, sd 29.19 W; zero 27.4% | Distinct distribution; phase patterns much more varied |
| PCC total == inverter AC total | **24.7%** (raw-word equality also 24.7%); Pearson r = **0.203** over all cycles; phase equality 45.8%/29.2%/29.1%, phase r = 0.234/0.130/0.063 | Not a duplicate of inverter AC telemetry; equality is largely joint zeros/quantization coincidence |
| PCC vs inverter lag correlation at −3…+3 cycles | peak at lag 0 (r=0.203); lag ±1 ≈ 0.108/0.098; lag ±2 ≈ −0.008/−0.002 | No delayed duplication or simple previous/next inverter-word copy |
| PCC total == sum of PCC phase words | **100.0%** (103,022/103,022; exact 0 W difference) | Firmware/telemetry total is arithmetically the phase sum; does not prove whether input source is meter/CT/internal |
| Inverter total == sum of inverter phase words | 55.3% exact; difference range −20…+20 W | Different aggregation/rounding behavior from PCC block; total is not simply the same arithmetic construction |
| PCC vs LOAD/EPS (`0x0504`, n=26,638 cycles with both) | equality 0%; Pearson r = **−0.037**; mean difference −204.8 W; LOAD total mean 204.7 W, median 200 W, sd 27.0 W | PCC is not LOAD/EPS and not derived from it |
| Inverter vs LOAD/EPS | equality ~0%; r = **0.634** total, L2 r = 0.797, L1 r = 0.144, L3 r = 0.229; mean difference −204.9 W | Inverter AC tracks L2/load steps; PCC does not |
| PCC vs `active_power_load_system_reported` `0x04AF` | mean 8.8 W, zero 73.1%; PCC vs system load r ≈ 0.30 | Weak association; neither is a substitute for PCC |
| Arithmetic combinations (`pcc = inv`, `pcc = inv − load`, `pcc = inv + load`, `pcc = load − inv`, etc.) | 0% exact equality for all combinations involving LOAD; residuals ~200 W total / 50–80 W per phase | No simple arithmetic derivation from inverter AC and LOAD/EPS words |
| PCC current vs inverter current | PCC currents ~6.84/6.65/6.75 A mean vs inverter currents ~0.66/0.62/0.66 A; ratio ~10–11× (matched 2026-12-19 window: 10.4/10.8/10.2×; full canonical phases current ratios median ~10.6–11.7×) | PCC current is not inverter current; incompatible with a pure “inverter output power” replication unless separate scaling/boundary exists |
| Apparent-power proxy (using inverter AC voltage × PCC current; PCC phase voltage unavailable) | mean sum V·I ≈ **5,092 VA**; mean \|P_pcc\| ≈ **3.69 W**; median \|P\|/S = 0; p95 = 0.0036; max = 0.157 (n=90,849 cycles) | Large apparent/circulating current at nearly zero reported active power; at ~5 kVA a 1° phase/CT error is ~89 W active, the scale of the unexplained residual |

Ari contrast from the preserved 2026-12-19 09:09–15:11 UTC snapshot (13,513
cycles with AC block; includes PV-supported Self-use and Passive phases):
PCC total mean −49.4 W, median −50 W, sd 78.6 W; PCC vs inverter total
equality 1.0%, phase equality 0.2–9.3%, mean difference −73.5 W total;
PCC total vs LOAD total mean difference −222.4 W, equality 0%; PCC vs
inverter current ratio ~5.5–6.7×. Thus ARI's PCC registers are also not
duplicates of inverter AC or LOAD; ARI's phase pattern is often all-negative
(7,624/13,513 cycles) while inverter phases are mixed-sign, consistent with a
different PCC measurement/regulation boundary plus active PV/converter
excitation.

**Assessment.** Existing data **reject** the simple hypotheses that Labor's
PCC values are duplicated from inverter AC telemetry, copied from LOAD/EPS, or
a simple delayed/arithmetic combination of those words. Labor's PCC values
behave like a **separate PCC-boundary measurement or calculation** with
10 W quantization at near-zero active power and ~6.8 A reactive/capacitive
current (P/S near zero). Static analysis (§9.9) shows V112351's `0x1060=0` is
an unwritten response word, not a source-selection mode, so it cannot
distinguish the mechanism. The data cannot distinguish: (a) native CHINT
meter polling used for telemetry, (b) direct CT-sampled PCC calculation like
the EP manual's disabled-meter CT fallback, or (c) another internal/fallback
calculation using grid/CT samples. They also cannot rule out
phase-angle/CT/scaling bias at low PF, which is exactly why an independent PCC
meter and native CHINT capture are needed. Correlation alone does not prove
derivation; the negative evidence here (non-equality, different phase sign
patterns, 10× current ratio, weak correlation, different total-vs-phase
aggregation) is stronger than correlation for rejecting direct duplication.

### 9.5 Active-current direction switching — CN115241926B and CN108039715A

#### CN115241926B — bus voltage control and direction-dependent bus balance

[CN115241926B](https://patents.google.com/patent/CN115241926B/en) (“Bus voltage
control method, bus balance control method and system”; Shenzhen SOFARSOLAR;
filed 2022-09-16, granted 2023-02-28; application CN202211130410.9) describes a
three-level PV-storage inverter (PV Boost, battery DC/DC, split bus
capacitors, three-level inverter, output LCL filter). Key concepts:

* **Total bus voltage command:** obtain a first minimum bus voltage required
  by the grid = grid-required bus voltage + a bus voltage compensation amount;
  second = maximum PV input voltage; third = maximum battery voltage; take the
  maximum of the three plus a preset margin (claim 7: 20 V) as the bus voltage
  command. The **grid-required bus voltage** can be based on maximum grid
  phase-voltage RMS and actual line-voltage peak, or on grid phase voltage +
  grid-voltage increment (claim 8: 40 V) + grid-current increment (set to
  inverter-side inductor current). The **bus voltage compensation amount** is
  based on positive-minus-negative bus voltage difference over a grid period
  (claim 9: one grid cycle or one-third of a grid cycle); claim 4 says the
  compensation amount is the maximum absolute value of that difference. The
  specification explicitly notes that half-bus fluctuation increases at
  higher power/lower power factor and is more severe with small bus
  capacitance or DPWM/low power-factor angle, requiring midpoint-fluctuation
  compensation.
* **Direction-dependent midpoint balancing:** calculate a voltage error from
  positive bus voltage, negative bus voltage and **D-axis current**; claim 11
  states the error is obtained by multiplying the sum of positive and
  negative bus voltages by the sign function of the D-axis current. The D-axis
  current is obtained from sampled inverter-side inductor current via
  Clarke/Park transforms (claim 12). The power-flow direction is determined
  from the sign of the D-axis current and divided into **reverse-flow mode**
  and **rectification mode**; different calculation methods are selected for
  the positive/negative bus error in each mode (claim 16). A PI controller
  converts the voltage error to a **zero-sequence component** used to offset
  the three-phase modulation waves (claim 15/16).
* **Switching around zero active current / hysteresis:** paragraph [0138]
  explicitly notes that measured D-axis current `ID` is easily disturbed and
  changes sharply, causing frequent switching of `Sgn(ID)` around zero; it
  therefore proposes using the more stable D-axis current reference `IDref`
  (`Err = (VbusP + VbusN) * Sgn(IDref)`) **or hysteresis control** to obtain
  the voltage error. The symbol function is defined with `Sgn=0` at
  `ID=0`, `+1` for `ID>0`, `−1` for `ID<0`; the patent does not specify a
  numeric hysteresis band.

**Comparison with local observations.**

* The direction variable is **inverter-side converter/inductor active
  current**, not PCC active power. These are distinct quantities because PV,
  battery, LOAD/EPS, capacitor current and grid exchanges are separate
  branches. In ARI's monitored Self-use/Passive intervals the inverter AC
  power was +65…+85 W (converter output) while PCC remained near 0 W because
  PV1 supplied ~177–191 W; in Labor's sustained zero-PV charging windows the
  inverter AC was slightly **negative** (−2.7 … −16.7 W mean; converter
  AC-side draw) while battery was +30–50 W, PV was 0 W, LOAD/EPS was
  ~190–200 W and PCC was ~0 W. During Labor's ~44 W load episodes inverter
  AC/L2 crossed from negative to +43 W while PCC stayed near 0 W. Thus Labor
  sustained charging sits near zero converter active current, where sign
  reversal/chatter of D-axis current and choice of `IDref`/hysteresis could
  matter for midpoint balancing; ARI's active observations were mostly
  positive converter current with PV support.
* A direction-dependent midpoint-balance difference could affect zero-sequence
  injection, harmonic/current distortion, half-bus voltage ripple and voltage
  stress at low power factor. It **cannot create sustained real energy** to
  explain the +24–27 W average DC/AC residual; it also would not by itself
  reconcile the energy balance. Existing 60 s-class `0x06CD/CE` diagnostics
  show bus halves balanced within 0.4 V on both devices and cannot resolve
  switching-frequency sign chatter, zero-sequence injection or hysteresis.
  No telemetry exposes `ID`, `IDref`, sign state, hysteresis, zero-sequence
  offset or PWM. Implementation in either V112351 or V120005 is **unproven**;
  CN115241926A was published 2022-10-25 and CN115241926B granted 2023-02-28.
  The old V100013 build (February 2023) slightly postdates the application
  publication but predates the grant; V112351 (2024 build) and V120005 (2025
  build) postdate both, so chronology permits but does not establish
  implementation.
* CN115241926B also proposes adaptive total-bus voltage adjustment based on
  max grid/PV/battery minimum and half-bus imbalance. Observed total bus
  differ (~672 V ARI vs ~685 V Labor); both sites have large apparent
  reactive current/low PF, yet bus halves remain balanced and no bus-half
  compensation signature is observable. Operating points (ARI PV ~150–230 V
  input/battery ~400 V vs Labor PV inactive/battery ~406 V) already predict
  different bus requirements, so the ~13 V bus difference cannot be assigned
  to this patent.

#### CN108039715A — historical direct PCC-current zero-power application

[CN108039715A](https://patents.google.com/patent/CN108039715A/en) (“PCC point
zero energy control method, system and device”; Shenzhen SOFARSOLAR; filed
2017-11-30, published 2018-05-15; application CN201711240033.3; legal status
later ceased/rejected) describes collecting the **PCC current signal directly
via an external current transformer**, judging PCC power-flow direction,
switching the energy-storage device between charge and discharge modes, and
using a PID controller/duty ratio on the AC/DC conversion unit to compensate
PCC power in real time toward zero. It is background evidence that SOFAR has
long considered direct PCC current measurement and fast zero-PCC compensation
rather than only slow external meter communication; it does **not** prove
implementation in V112351/V120005 or tell us which Labor source/fallback path
is active.

### 9.6 Updated ranked hypotheses (supersedes §5.2)

| Rank | Hypothesis | Updated confidence | Effect of new evidence |
|---:|---|---|---|
| 1 | **H7 — Measurement, calibration, timing or sign-convention differences** (battery V×I/derived P offset; low-PF PCC phase/CT error; 10 W quantization; sequential reads) | **High** for Labor reported-charging anomaly; still requires independent measurement | New Labor data: reported PCC total is zero in 74.8% of cycles with ~5 kVA apparent proxy and mean \|P\| ~3.7 W; 1° error at ~5 kVA ≈ 89 W; no independent meter. Battery power remains derived from V×I. |
| 2 | **H4 — Different handling of capacitive loads/reactive power and PCC boundary** | **High** relevance / medium-high confidence contributor | Labor's ~6.8 A PCC current at P/S ≈ 0, delta capacitors on LOAD/EPS, unavailable Q/PF and phase-angle sensitivity all remain; PCC values are not LOAD/inverter duplicates, so a separate PCC/CT/meter boundary is involved. Still cannot supply real energy by itself. |
| 3 | **H1 — PCC feedback configuration/regulation algorithms** | **Medium** for a firmware-version/feature difference; **low-medium** as sole cause of Labor charging | Corrected by §9.9: `0x1060` is **not** a confirmed configured “meter vs not used” difference. V120005 writes a persisted boolean `PCC Meter Control` field (default repair 1; readback 0/1; writes 1–4 coerce to 1); V112351 never writes the `0x1060` word after buffer zeroing and has no field/handler/label, so Labor's raw `0` is a zero placeholder. No ARM consumer of the V120005 field was found in meter communication/active-power feedback; DM/DS effect unproven. Bias=0, purchase disabled, feed-in disabled, Unbalanced Support enabled and CT ratio 40 are **not** raw differences; `0x106B` conflict remains. |
| 4 | **H3 — Different battery converter control thresholds** | **Low-medium** | No new evidence; BMS firmware/limits/temperature/SOC differ, but measured currents are far below limits and `0x06D0` is never populated by the ARM telemetry parser (§9.9), so it cannot verify converter current. |
| 5 | **H2 — Different DC-bus regulation strategies, including direction-dependent midpoint balance/hysteresis and independent bus references** | **Low** for charging anomaly; **medium-low** as hidden firmware-difference axis | CN115241926B makes direction-dependent balance/hysteresis around converter zero active current a concrete plausible mechanism; Labor's converter AC current sits near zero and crosses sign with load steps, while ARI's observed converter current is mostly positive with PV. Bus halves stay balanced ≤0.4 V, no zero-sequence/D-axis/PWM telemetry exists; static analysis (§9.9) shows `0x06CF`/`0x06D0` are unpopulated in ARM and `0x06C5` copies an all-zero telemetry word, so zeros cannot establish inactivity; no implementation proof. |
| 6 | **H6 — Hardware differences between models/generations** | **Low-medium** background confound | Unchanged: 8K vs 10K, capability masks, BMS/PCU/BDU; no direct causal link established. |
| 7 | **H5 — Different neutral or midpoint topology** | **Low** | Unchanged: same family block diagram; no neutral/relay/current evidence; delta capacitors have no neutral connection. |

**Direct answer to the primary objective.** Firmware-version/feature
differences in PCC handling are confirmed (V120005 has a persisted boolean
`PCC Meter Control` field/menu/readback at `0x1060`; V112351 lacks the
string/field/handler and returns an unwritten zero word there; string sets and
protocol versions differ), but **a configured PCC source-mode difference is no
longer confirmed** and no ARM-side meter-communication or active-power-feedback
consumer of the V120005 field was found (§9.9). An effect in DM/DS or another
subsystem remains unproven. The evidence does **not** show that any PCC
difference explains Labor's sustained charging. PCC power bias (0 W), purchase
control (disabled), feed-in limitation (disabled), Unbalanced Support (enabled
both) and configured CT ratio (40 both) do not differ in the stored evidence;
Labor PCC values are not duplicated inverter/LOAD words and behave like a
separate low-PF PCC measurement; the energy balance remains independently
unresolved. The ranking therefore keeps H7/H4 ahead of H1 for the charging
anomaly, and H1's confidence for a site-configuration/control-loop cause is
reduced relative to earlier wording.

### 9.7 Reassessment of internal diagnostic validity

* **Unpopulated vs true zero — resolved at the ARM firmware level (§9.9):**
  Capability-mask bits are not a population proof. On both devices mask bits for
  `0x06C4–0x06D0` are set, and all requested words returned successful FC03
  responses; `0x06C4` (1–2 mA), `0x06C6–CB` (varying signed values) and
  `0x06CC–CE` (varying bus values) are populated. Static ARM disassembly now
  resolves the three constant-zero registers:
  * `0x06CF` (LLC bus) and `0x06D0` (buck/boost) are **never written** into the
    telemetry RAM structure (`0x04001818` V120 / `0x20016F98` V112) by the
    telemetry-frame parser in either build; the response builder simply copies
    the unwritten fields (observed raw zero in 764/764). They are unpopulated
    fields in ARM and cannot be interpreted as measurements of zero converter
    or LLC activity.
  * `0x06C5` (balance current) **is assigned** by the telemetry-frame parser in
    both builds from an incoming 16-bit frame word (corrected §9.10.2/§9.11.1:
    the DS type-1 frame word at offset `0x4C`, source `page0x3BC[0x2C]`), and
    the response builder copies that field. Raw zero in all 764 observations
    therefore means the incoming telemetry word was zero in every captured
    frame (or upstream DS sent a zero/placeholder value); unlike
    `0x06CF`/`0x06D0`, ARM did not omit the assignment. Whether that upstream
    word is a true zero, unimplemented channel or unsupported value remains
    unverified.
  The mask itself is not a reliable truth oracle: V120005 `0x1060` is a boolean
  field, V112351 `0x1060` is an unwritten zero response word, while
  `0x06CF`/`0x06D0` are mask-supported but never populated in ARM. Do not use
  their zero values as proof of no battery converter/LLC/balancing action.
* **Positive/negative bus-voltage independence and total construction:** Both
  halves are read in one `0x06CD/4` response. Across all 764 observations Vp−Vn
  is mean 0.0009 V, sd ~0.097 V, absolute mean 0.066 V, range −0.3…+0.4 V; Vp
  and Vn correlate at **0.999** (ARI 0.99944, Labor 0.99851), with common-mode
  (sum) sd ~4.1–4.9 V vs differential sd ~0.08–0.11 V (differential/total
  variance ratio ~0.0003–0.0007). Crucially, 91/764 differences (12%) are
  ≥0.2 V (up to 0.4 V = 4 LSB), which cannot be produced by exact
  `round(total/2)`/complement splitting of one total word (that would yield
  only 0 or 0.1 V differences). Static ARM analysis (§9.9) confirms the
  direction of construction: the telemetry parser writes `0x06CD` and `0x06CE`
  from two separate source words in the incoming frame, then writes
  `0x06CC` as their **sum**. It does not derive the halves from a total or
  from an imbalance term. This matches the earlier sum identity and allows
  independent quantization of the two source words; it still does not prove
  whether the upstream two words originate from physically independent ADC
  channels. Register comments in V1.22 explicitly describe `0x06CD` as `bus+`
  voltage to ground positive and `0x06CE` as `bus−` voltage to ground negative;
  the sum matches `0x06CC` (575 aligned pairs, median residual 0 V, sd 2.2 V
  including non-simultaneous timing). No internal reference or raw
  ADC/calibration data is exposed.
* **Acquisition interval sufficiency:** `internal` runs at a nominal 60 s
  diagnostic plan; observed median intervals were ~61.5 s on ARI and ~72.5 s
  on Labor (p95 ~69 s / ~192 s), with deferrals/gaps up to 216–282 s within
  blocks and long multi-hour gaps between dates. Essential AC/PV/battery are
  ~1 s, `0x06CC` adaptive ~3–4 s. This is sufficient to see gross steady
  bus-half imbalance but **insufficient** for switching-frequency midpoint
  current/zero-sequence/PWM/harmonic/active-damping behavior and can miss
  sub-minute transients (for example, Labor's internal sequence has a gap
  from 14:44:13 to 14:48:34 UTC across the 2026-12-16 EPS/off-grid event,
  so no internal bus data exist during state 3). Current ARI live internal
  reads are also blocked by the gateway allowlist, and Labor has no fresh
  internal reads after 2026-12-17. Zero readings from slow snapshots must not
  be interpreted as continuous physical inactivity.

### 9.8 Concise recommendation for the next physical measurement or controlled ARI experiment

**First and decisive step — measurement-only Labor energy-balance audit
during a naturally occurring sustained zero-PV charging interval:** add a
synchronized, independent calibrated 3-phase AC power/energy meter with
per-phase P/Q/S/PF and phase angle at a documented PCC/CHINT boundary, plus an
independent calibrated DC battery clamp/shunt; optionally add non-invasive
delta-capacitor leg current clamps and a passive receive-only CHINT RS485 tap.
Keep Labor autonomous and untouched: no writes, settings changes, firmware
changes, gateway changes, service restarts or capacitor changes. The
measurement must resolve per-phase active power to a few watts/phase at low
PF and preserve UTC timestamps/raw samples. It discriminates H7 (reported
battery current is sensor/derived-power artifact), H4/H7/H1 (real AC import
hidden by low-PF phase/CT or PCC-source error) and physical charging with no
AC import (would require revisiting H3/H2/H6 with manufacturer data).

**ARI:** no controlled setting-change experiment is justified under the
current read-only constraints. If separately authorized later, perform
matched measurement-only comparison at naturally occurring ARI operating
points using independent Emonio/native CHINT reference versus SOFAR PCC,
especially across converter active-current sign reversals/load steps and
zero-PV states, while leaving `0x1060`, PCC bias/purchase, firmware,
Unbalanced Support, gateway and capacitors unchanged. Static ARM analysis
(§9.9) found no consumer of the V120005 `PCC Meter Control` field outside
UI/readback/persistence, so do not change settings to test it before an
independent measurement establishes whether any discrepancy is
measurement/source-related.

### 9.9 Independent static ARM disassembly verification (2026-12-20)

Method: read-only Capstone Thumb-2 disassembly of the extracted official
`ESHV_ARM.bin` images for V120005 and V112351, using mapped address = file
offset + `0x8000`. All file offsets below are relative to the start of each
binary. No firmware was executed, flashed, copied into Git or modified; no
device/gateway/service action was taken. Static code evidence establishes the
register-construction and field-reference facts below; it is not a hardware
validation or a source-symbol-level reconstruction of the control algorithms.

#### Complete `0x1040–0x107F` response-buffer construction and `0x1060`

* **Dispatcher and block mapping.** V120005 file offset `0x2A768` implements the
  request-address dispatcher; for any request starting in `0x1040–0x107F` it
  rejects overrun past `0x1080` and tail-branches at file `0x2A7BA` to the
  response builder at file `0x285F8` (mapped address `0x305F8`). V112351 does
  the same at file `0x29CF4`, tail-branching at file `0x29D46` to the builder at
  file `0x27C44` (mapped `0x2FC44`). `0x1060` is therefore always handled by
  these builders for this block.
* **Buffer clearing and slicing.** Both builders allocate a 0x80-byte stack
  buffer (V120 `sub sp,#0x84`, V112 same), clear it with the zero-fill routine
  at mapped address `0x880E`, extract the requested start address and quantity,
  subtract the block base `0x1040`, and pass `sp + 2*(start-0x1040)` and the
  quantity to the response transmit routine `0x5D36C`/`0x58EEC`. Thus stack
  byte offset `0x40` is word offset `0x20`, i.e. register `0x1060`.
* **Field-by-field common construction:**

  | Register | Buffer offset | V120005 source (file offset) | V112351 source (file offset) |
  |---|---|---|---|
  | `0x1060` | `sp+0x40` | loads `[0x04001900+0x34]` and stores to `sp+0x40` at `0x28672–0x28674` | **no store to `sp+0x40` anywhere in the builder** |
  | `0x1062` | `sp+0x44` | `[0x04001900+0x28]` (`0x28664–0x28666`) | `[0x04002F28+0x28]` (`0x27CA6–0x27CA8`) |
  | `0x1064` | `sp+0x48` | `[0x2000162A]` (`0x2866A–0x2866E`) | `[0x2000139E]` (`0x27CAC–0x27CB0`) |
  | `0x1069` | `sp+0x52` | `[0x04001900+0x2A]` (`0x28678–0x2867A`) | `[0x04002F28+0x2A]` (`0x27CB4–0x27CB6`) |
  | `0x106A` | `sp+0x54` | byte `[0x04001900+0x2E]` (`0x2867E–0x28682`) | byte `[0x04002F28+0x2E]` (`0x27CBA–0x27CBE`) |
  | `0x106B` | `sp+0x56` | `[0x04001900+0x30]` (`0x28686–0x28688`) | `[0x04002F28+0x30]` (`0x27CC2–0x27CC4`) |

* **Completeness check for `0x1060`.** In V120005 the common region is followed
  by the two mode branches (main path ending at file `0x2876C`, alternate path
  at `0x28776–0x2881A`); the only stack write to offset `0x40` is the
  `strh.w r0,[sp,#0x40]` at file `0x28674` fed by the field load at `0x28672`.
  In V112351 all stack stores in both builder branches (29 stores enumerated
  from file `0x27C44` through the final `pop.w` at `0x27D4A`/`0x27DEE`) were
  checked: none targets `sp+0x40`, and the only block copies into the stack are
  into `sp+0xA..0x25` (`0x1C` bytes) and fixed word stores at other offsets.
  There is no alias/indirect fill of the `sp+0x40` word. Therefore V112351
  returns raw `0` for `0x1060` because the cleared buffer word is never
  populated, **not** because a configuration register stores “0 = not used”.
* **V112351 absence corroborated.** V112351 has no `0x1060` immediate compare
  in its ARM code, no literal pointer to a field at `0x04002F5C`
  (`0x04002F28+0x34`), no `PCC Meter Control` string/resource row, and no
  equivalent of the V120005 field write handler. Its readback of `0x1060` is a
  constant zero placeholder.

#### V120005 `PCC Meter Control` field behavior, persistence and consumers

* **Menu binding.** The V120005 menu handler at file `0x4ADD0` reads
  `[0x04001900+0x34]` at file `0x4AE42–0x4AE46` into the toggle menu state;
  the label comes from the `PCC Meter Control` multilingual resource row (file
  `0x5FF44`, English string at file `0x6AF94`). The confirmation callback at
  file `0x4AE9C` copies the selected value from `[0x04002300+8]` into
  `[0x04001900+0x34]` at file `0x4AEA4`, calls persistence routine `0x4C154`,
  and displays a message.
* **Register write handler.** File `0x4EC8C` (called from the configuration
  dispatch at file `0x3698C`) implements the write at address `0x1060`:
  requires width `1` (else error 3), parses one word via `0x5D36C`, rejects
  values `>=5` (error 4), then stores boolean `1` if the parsed word is nonzero
  (values 1–4 all become 1) or `0` if zero into `[0x04001900+0x34]`, calls
  `0x4C154`, and returns 0. Thus both menu and Modbus/write paths expose only
  a boolean 0/1 readback; the documented V1.39 values 2–4 are not preserved.
* **Persistence and default repair.** File `0x44154` (`0x4C154`) writes the
  2-byte field to NVM offsets `0x9B0` and `0x29B0` through `0x13680`. File
  `0x43FD0` (`0x4BFD0`) loads the field from `0x9B0`; if the value is `>1` it
  tries backup offset `0x29B0`; if still `>1` it tail-calls file `0x43E94`
  (`0x4BE94`), which writes raw `1` to the field and calls `0x4C154` to persist
  it. The parameter-initialization table at file `0x597C4` contains
  `{4, 0x4BFD1, 0x4BE95}` (load/validate and default-setter Thumb pointers).
  Persisted values `>1` (including erased/blank `0xFFFF`) therefore repair to
  raw `1`; ARI's observed stored `[1]` is consistent with the enabled or
  default-repaired state.
* **No ARM-side functional consumer found.** A full scan of literal pointers and
  base-relative accesses to `0x04001900` found direct in-code accesses to
  `0x04001934` only in the load/validate routine (`0x4BFD0` at file `0x43FD0`;
  field-pointer literal at file `0x44008`) and save routine (`0x4C154` at file
  `0x44154`; field-pointer literal at file `0x44174`), plus base `+0x34`
  accesses in the menu handler, confirmation handler, register write handler
  and response builder listed above. No read of `+0x34` occurs in
  the ARM meter-communication, PCC calculation, active-power/feed-in control or
  other control paths. By contrast, other PCC fields are consumed elsewhere in
  the ARM image (`+0x28` CT ratio, `+0x2A` bias, `+0x2E` purchase enable,
  `+0x30` purchase limit). The persistence routine `0x4C154` only writes NVM;
  it performs no notice/push to another task. Therefore the static ARM evidence
  does **not** show this field gating meter polling/communication or
  active-power feedback. The separate DM/DS images were not decoded in this
  review; any consumer there or through persisted configuration remains
  unproven, and this field cannot be treated as a proven PCC source selector.

#### Internal diagnostic registers `0x06C4–0x06D0`: populated vs unpopulated

* **Response builder.** V120005 request dispatcher file `0x2A232` calls the
  internal diagnostic builder at file `0x1FCFC` (mapped `0x27CFC`); V112351
  dispatcher file `0x297C2` calls its builder at file `0x1E8F8` (mapped
  `0x268F8`). Both clear a 0x80-byte buffer and copy 13 consecutive 16-bit
  words from RAM structure base `0x04001818` (V120) or `0x20016F98` (V112) to
  response offsets `sp+0x0C..0x24`, i.e. registers `0x06C4..0x06D0`. The
  response builder copies fields verbatim; it does not substitute or mask the
  zero-valued ones.
* **Source-field writers.** The incoming internal telemetry-frame parser is at
  V120 file `0x25CC8` (mapped `0x2DCC8`) and V112 file `0x24824` (mapped
  `0x2C824`). Both use a structure pointer `W` located 8 bytes before the read
  base (`W = 0x04001810` V120; `W = 0x20016F90` V112; read base `S = W+8`). Its
  writes to `S+0x00..S+0x18` are:

  | Register | Read-struct offset | V120 write site(s) (file) | V112 write site(s) (file) | Firmware finding |
  |---|---|---|---|---|
  | `0x06C4` | `S+0x00` | `W+0x08` at `0x25F0C` | `W+0x08` at `0x24AC4` | populated from telemetry frame |
  | `0x06C5` | `S+0x02` | `W+0x0A` at `0x267A4` | `W+0x0A` at `0x255D6` | **populated from an incoming telemetry-frame word** in the ARM **type-1** branch; observed zero means source word zero in all captured frames. Corrected §9.10/§9.11 trace the source to DS type-1 frame offset `0x4C`, DS page `0x3BC[0x2C]` (not an unused frame slot, and not DM page `0x3B7[0x12]`); true-zero vs scaling/upstream limitation unresolved |
  | `0x06C6–0x06CB` | `S+0x04..0x0E` | `W+0x0C..0x16` at `0x25E94..0x25EF8` | `W+0x0C..0x16` at `0x24A4C..0x24AB0` | populated from telemetry frame |
  | `0x06CC` | `S+0x10` | `W+0x18` at `0x2654E`; computed as `r1=r1+r2` immediately before at `0x2654C` | `W+0x18` at `0x253A2`; computed as `r1=r1+r2` at `0x253A0` | **computed as sum of `0x06CD` + `0x06CE` source words** |
  | `0x06CD` | `S+0x12` | `W+0x1A` at `0x26534` | `W+0x1A` at `0x25386` | populated from first of two separate source words |
  | `0x06CE` | `S+0x14` | `W+0x1C` at `0x26546` | `W+0x1C` at `0x2539A` | populated from second separate source word |
  | `0x06CF` | `S+0x16` | **no write to `W+0x1E` in either build** | **no write to `W+0x1E`** | unpopulated in ARM; never assigned a measurement |
  | `0x06D0` | `S+0x18` | **no write to `W+0x20` in either build** | **no write to `W+0x20`** | unpopulated in ARM; never assigned a measurement |

* **Completeness check.** A scan of every code reference to the `W` base
  (`0x04001810` in V120, `0x20016F90` in V112) and to the `S` read base found
  other writers only to a status word at `W+0x4C` (flag bits), never to
  `W+0x1E`/`W+0x20`. No direct pointer to the read fields `S+0x16`/`S+0x18`
  exists in either binary. Thus `0x06CF` and `0x06D0` are unpopulated
  zero-forever fields in the ARM response path, while `0x06C5` is
  structurally populated from a telemetry word that is zero in all captured
  observations. These conclusions apply identically to V120005 and V112351.
  They do not establish the physical activity of the LLC/BuckBoost stage or
  bus-balancing circuit; they explain why these particular zero readings
  cannot be used to infer it.

### 9.10 Static C28x/C2000 DM/DS disassembly and CLA analysis (2026-12-20)

Method: strictly read-only static decoding of the extracted official
`ESHV_DM.bin` and `ESHV_DS.bin` images for V120005 and V112351, using
Capstone plus a local C28x/CLA decode table. No firmware was executed,
flashed, copied into Git or modified; no device/gateway/service/configuration
action was taken. DSP addresses below are 16-bit C28x word addresses (not byte
addresses); flash-mapped words follow `file_offset = 2 * (word_addr - 0x86000)`
with big-endian 16-bit words in the file. Static code evidence establishes
instruction structure, constants, memory references and state flow; it is not
a hardware validation or a source-symbol-level proof of any physical control
law. Private disassembly scripts/outputs remained in `/tmp/opencode` and are
not reproduced with binaries or device details.

#### 9.10.1 C28x architecture, memory setup and DM CLA tasks

* **Architecture and mapping — VERIFIED static.** Both DM and DS images decode
  consistently as TI TMS320C28x/C2000 code (FPU32 instructions, C28x direct-DP
  addressing, CLA `MMOV/MADDF` instructions and ePWM peripheral map), with
  flash mapping beginning at DSP word address `0x86000`. This confirms the
  supplied architecture/mapping finding. ePWM peripheral layout was verified
  against the F2837x-style register map: modules 1–12 at
  `0x4000 + 0x100*(n-1)`, `TBPRD=0x63`, 32-bit `CMPA=0x6A–0x6B` (upper word
  `0x6B`), 32-bit `CMPB=0x6C–0x6D` (upper word `0x6D`) and 32-bit
  `TBPHS=0x60–0x61`. The ePWM hardware assignment to physical converter legs is
  not established by this map alone.
* **DM boot/memory setup — VERIFIED static.** Both DM images copy a flash
  table into CLA-mapped RAM at `0xA800` and then execute `EALLOW`/MemCfg
  register setup at `0x5F400`; `0xA800` is LS5 mapped as CLA memory:
  V120005 copies from flash word `0x9437C` length `0x3A2` words; V112351 copies
  from `0x93A80` length `0x380` words. No equivalent `0xA800` table copy or
  `0x5F400` MemCfg setup was detected in the static DS scans; this is a static
  non-finding, not proof that DS has no other initialization path.
* **CLA decode and task layout — VERIFIED static (task numbering corrected).**
  The CLA decoder mapped LSW/MSW correctly and decoded all `465` V120005 and
  `448` V112351 DM CLA instructions with no unknown opcodes. The `Cla1Regs`
  vector initializer writes `MVECT1..8` (`0x1400–0x1407`) with
  `{0xAB7A, 0xAB82, 0xAB8A, 0xAB92, 0xA800, 0xAAEA, 0xAB9A, 0xAB56}` in
  V120005 at `0x931F5` (V112351 analogous at `0x929B1` with
  `MVECT5=0xA800`, `MVECT6=0xAAD0`, `MVECT8=0xAB3C`), sets `MCTL`
  (`0x1410`) bit 2 (`IACKE=1`), and writes `MIER` (`0x1425`) `=0xFF`.
  `IACK` is therefore software-forced by the CPU, not selected by the DMA
  CLA source-select block (`DmaClaSrcSelRegs`, base `0x7980`, has no detected
  writes in the DM scans). The decoded active CLA tasks are tasks 5, 6 and 8
  (the earlier “task 1/task 2/reset task” labels were aliases for these vector
  slots and are corrected here):

  | CLA task / vector | V120005 DM | V112351 DM | Verified operation |
  |---|---|---|---|
  | task 5 / `MVECT5` | `0xA800–0xAAE8` | `0xA800–0xAACE` | window-accumulator measurement/observer loop |
  | task 6 / `MVECT6` | `0xAAEA–0xAB54` | `0xAAD0–0xAB3A` | snapshots/clears working accumulators |
  | task 8 / `MVECT8` | `0xAB56–0xAB78` | `0xAB3C–0xAB56` | reset/initialization task |
  | `MVECT1–4`, `MVECT7` | empty `MNOP`/`MSTOP` stubs `0xAB7A–0xABA0` | empty stubs through `0xAB7E` | no further decoded task code |

  V120005 task 5 is triggered by `IACK #0x10` at `0x99F2A` inside CPU routine
  `0x99F06`; task 6 is triggered conditionally by `IACK #0x20` at `0x99F30`
  only when `page0x18[0x36]` bit 9 is set (set on the PLL phase-wrap event at
  `0x98C3B`, cleared just after the `IACK` at `0x99F32`); task 8 is forced by
  `IACK #0x80` at `0x8A579` and `0x91658`. V120005 task 6 copies `0xD0`
  words (208) from state page `0xA0C0` to snapshot/output page `0xA1C0`,
  clears `0xA0C0`, and sets status word `0xA291=1`. V112351 task 6 copies
  `0xCA` words (202) from `0xA1C0` to `0xA0C0`, clears `0xA1C0`, and sets
  status word `0xA28B=1`. The working and snapshot page roles are therefore
  swapped between generations, and the V112 state layout is 202 words versus
  208 words in V120 (including absence of a 32-bit field at state offset
  `0x38` and two later fields).
* **CPU scaling of CLA output — VERIFIED static.** V120005 scaling routine at
  `0x89121` reads the snapshot at page `0x287` (`0xA1C0`), computes a
  reciprocal scale `1/max(field,1)` from page `0x28A[0x0E]` (`0xA28E`), and
  writes scaled values into page `0x15` (`0x540+`) plus pages `0x16`/`0x17`.
  V112351 has the analogous routine at `0x89B93` reading snapshot page `0x283`
  (`0xA0C0`). Verified V120 field examples: state offsets `0x12`/`0x14`
  (`A1D2`/`A1D4`, window averages of instantaneous inputs `A068`/`A06A`) map
  to page `0x15` addresses `0x552`/`0x554`; offsets `0x0A`/`0x0C`/`0x0E`
  (averages of `A074`/`A076`/`A078`) map to `0x54A`/`0x54C`/`0x54E`; offset
  `0x10` maps to `0x550`; state offset `0x36` (`A0F6`→snapshot `A1F6`) maps to
  `page0x15@0x36` (`0x576`) with bias `0x3BA3D70A` (≈0.005), and V120 state
  offset `0x38` (`A0F8`→snapshot `A1F8`) maps to `page0x15@0x38` (`0x578`)
  with the same bias. V112351 has only state offset `0x36` (`A1F6`→snapshot
  `A0F6`); its scaling routine writes `page0x15@0x36` and then copies that
  same value to `page0x15@0x38` at `0x89DE3`. These are static
  scaled/window-derived values, not direct instantaneous Modbus readings.
* **V120 CLA filter block — VERIFIED static difference.** V120005 task 5
  contains an extra two-stage filter block on input `A06C` using constant
  `0x3BF3CB3E` (exactly ≈`0.00744`), state words `A3A8`/`A3AA` and
  accumulators `A0F6`/`A0F8`. V112351 task 5 omits this block and directly
  accumulates `A06C` into state word `A1F6`. The revised interpretation and
  equations are in §9.11.2: `A06C` is a CPU-computed PLL grid-frequency signal
  (strong static inference, not a symbol/hardware proof), and the two-stage
  filter updates `A3A8`/`A3AA` with `α=0.00744` while accumulating raw and
  filtered values into `A0F6`/`A0F8`.

#### 9.10.2 DM telemetry-frame builder and ARM parser byte alignment

This subsection resolves the earlier frame-offset ambiguity between the DM
builder and the ARM parser.

* **V120005 DM builder — VERIFIED static.** The frame builder at
  `0x88174–0x88600` writes a type-2 frame into `0xFD40` from source `0xFE00`
  (V112351 DM has the source/output buffers swapped: output `0xFE00`, source
  `0xFD40`). Header builder `0x92DEA` writes sync bytes `0x55 0xAA`, type
  `0x02`, length byte `0x5E`, and source header bytes; checksum routine
  `0x93C83` sums frame bytes `2..0x61` (`0x60` bytes) and header stores the
  16-bit checksum at frame offsets `0x62–0x63`; transmit path is `0x9306D`.
  The complete V120 type-2 frame is `0x64` bytes including the two sync bytes.
* **ARM parser pointer convention — VERIFIED static.** The V120005 parser at
  file `0x25CC8` and V112351 parser at `0x24824` receive the frame length
  after sync as `r1` (`0x62` V120 / `0x74` V112 for type 2) and point `r4` at
  the frame **type byte** (frame byte 2), not at the sync bytes. Therefore
  parser `r4 + k` corresponds to builder frame absolute offset `k + 2`. Earlier
  apparent discrepancy (`0x552`/`0x554` at frame `0x36`/`0x38` versus parser
  `r4+0x38`) is thus resolved: frame `0x3A` is parser `r4+0x38`, while frame
  `0x36`/`0x38` are parser `r4+0x34`/`r4+0x36`.
* **Parser branch classification — CORRECTED / VERIFIED static.** The ARM
  diagnostic-frame parser has two frame-type branches and they write different
  `W` fields. The earlier table conflated the DM type-2 branch with the type-1
  short-frame branch. ARM destination base is `W=0x04001810` (V112
  `W=0x20016F90`), read-structure base `S=W+8`; the diagnostic-response
  builder copies 13 words from `S` (`0x06C4–0x06D0`).
  * **Type-2 branch** (V120 `0x25CFC`, accepts `r1=0x62`; V112 `0x2486C`,
    accepts `r1=0x74`) is fed by the DM type-2 builder. It writes
    `W+0x0C..W+0x16` (`0x06C6–0x06CB`) from DM frame offsets
    `0x2E..0x39`, and `W+0x08` (`0x06C4`) from DM frame offset `0x3A`. It
    does **not** write `W+0x0A` (`0x06C5`), `W+0x18` (`0x06CC`),
    `W+0x1A` (`0x06CD`), or `W+0x1C` (`0x06CE`). The remaining DM type-2
    frame bytes (including `0x3E..0x63`) are written to other ARM RAM
    structures, not to `S`.
  * **Type-1 branch** (V120 dispatch `0x25CF8`→`0x25DF8`→`0x2602A`,
    accepts `r1=0x58`; V112 dispatch `0x24868`→`0x24966`→`0x24C8C`,
    accepts `r1=0x5C`) is the **only** branch reaching the half-bus decode
    block. It uses a temporary frame-pointer offset (`r4+=9` at V120
    `0x26034`, reversed by `subs r4,#9` at `0x2628C`; V112 `r4+=5` via
    `ldrb r1,[r4,#5]!` at `0x24C96`, reversed by `subs r4,r4,#5` at
    `0x24E78`) before reading the half-bus words at frame offsets `0x3E` and
    `0x40` (`sp+0x20`/`sp+0x24` is set to `0x3C` at V120 `0x262AA` / V112
    `0x24E92–0x24E94`).
  * `0x06CC` is computed by the type-1 parser as `0x06CD + 0x06CE` (V120
    `0x2654C`/`0x2654E`; V112 `0x253A0`/`0x253A2`). The half-bus block offsets
    are V120 file `0x26524` and V112 file `0x25376`; `W+0x1A`/`W+0x1C`/
    `W+0x18` writes are at V120 `0x26534`/`0x26546`/`0x2654E` and V112
    `0x25386`/`0x2539A`/`0x253A2`.

  **Corrected type-1 builder-to-register map (V120005 unless stated).** The
  type-1 frame is produced by the DS builder at `0x868AF–0x86CD3` (V112 DS
  `0x868AF–0x86CD6`) writing output `0x11340` from source `0x11240`; the header
  builder `0x8F856` (V112 DS `0x8F56A`) hardcodes sync `55 AA` and type byte
  `0x01` at output byte 2. The DS type-1 frame length accepted by the parser is
  `0x58` bytes after sync (V120) / `0x5C` (V112), consistent with the V112 DS
  builder carrying larger 32-bit fields near `0x4E–0x59`.

  | DS builder source field (V120 DS; V112 unless stated) | Frame byte offset | Parser `r4` offset | ARM field | Register |
  |---|---:|---:|---|---|
  | page `0x3BC[0x10]` ×10.0 → U16 | `0x3E–0x3F` | `+0x3C` | `W+0x1A` | `0x06CD` |
  | page `0x3BC[0x12]` ×10.0 → U16 | `0x40–0x41` | `+0x3E` | `W+0x1C` | `0x06CE` |
  | status/flag word (AR2 V120 / AR3 V112) | `0x42–0x43` | byte at `+0x40` | parser flags | — |
  | page `0x3BC[0x2C]`, `f32toui16` (no ×10) | `0x4C–0x4D` | `+0x4A` | `W+0x0A` | `0x06C5` |
  | parser computed sum | — | — | `W+0x18` | `0x06CC` |

  * **V112 shared offsets:** V112 DS writes the same `[0x3BC]` source fields at
    frame `0x3E`, `0x40` and `0x4C` (V112 `0x86B8D`, `0x86B9F`, `0x86C14`);
    intermediate source fields differ (e.g. frame `0x44–0x45` is V120
    `page0x3E5[0x1E]` versus V112 `page0x3E4[0x28]`), but both write those
    intermediate values into another ARM RAM structure at `0x04001760`/other
    pages, not into `S`. V112 adds three 32-bit fields after `0x4E`, explaining
    the `0x5C` parser length.
  * **`0x06C4` source `0x8C38D`** writes page `0x16[0x3C]` as one result of a
    multi-channel square-root/scaling routine; matching it to documented
    leakage current is by protocol-register linkage, not source symbols.
  * **`0x06CD`/`0x06CE` source chain (DS):** `page0x3BC[0x10]` and
    `page0x3BC[0x12]` are written by DS scaling routine `0x8A502` (V112
    analogous at `0x8A40F`, same code shape) from `page0x3C0[0x10]`/`[0x12]`
    using reciprocal `1/max(page0x3C1[0x20],1)`. They are scaled by ×10 in
    the DS builder and summed by the ARM type-1 parser into `0x06CC`.
  * **`0x06C5` source chain (DS, CORRECTED):** frame offset `0x4C` is written
    by the DS builder from `page0x3BC[0x2C]` via `f32toui16` without ×10
    (V120 DS `0x86C3C–0x86C46`; V112 DS `0x86C14–0x86C1E`). `page0x3BC[0x2C]`
    is scaled in DS routine `0x8A502` (V120 `0x8A5A9–0x8A5B9`) / `0x8A40F`
    (V112) from `page0x3C0[0x2C]` by the same reciprocal scale. The earlier DM
    attribution to page `0x3B7[0x12]`/`0x8D0DE` is withdrawn: that field is
    not the `0x06C5` source. `0x06C5` remains a structurally populated DS
    telemetry word; its all-zero observed value means that the DS
    `page0x3BC[0x2C]` field read zero in all captured frames (or was below
    resolution/affected by upstream calibration). True physical balance-current
    zero versus scaling or upstream limitation remains unproven.
  * **`0x06CF` (`W+0x1E`) and `0x06D0` (`W+0x20`)** remain never written by
    the ARM parser; they are unpopulated zero fields in the response path, as
    in §9.9. The DS/DM builders carry other diagnostic/summary fields, but no
    ARM write path maps any of them to these two registers.

#### 9.10.3 DM modulation, zero-sequence and ePWM output chain

* **Three-phase command/modulation chain — VERIFIED static.** In the
  previously CFG-missing DM control region (V120 around `0x987xx–0x989D1`;
  analogous V112 code in the corresponding region), the code computes
  per-phase commands in page `0xE[0x08]`/`[0x0A]`/`[0x0C]`, adds a common-mode
  term page `0xE[0x14]` derived from min/max and optional terms
  page `0xE[0x0E]`/`[0x1C]`/`[0x1E]`/`[0x20]`, subtracts the zero-sequence
  term page `0xE[0x28]` equally from all phases, clamps the result to ±1500,
  and writes final commands to page `0xE[0x16]`/`[0x18]`/`[0x1A]`. The final
  commands feed ePWM6–11 compare upper words `0x6B`/`0x6D` for module base
  pairs `(0x4500,0x4600)`, `(0x4700,0x4800)`, `(0x4900,0x4A00)`, selected by
  command sign; unused module registers of the pair are cleared. This
  establishes a concrete three-phase common-mode/modulation arithmetic path
  and its ePWM6–11 output register path, but not a specific patent law or
  power-device wiring.
* **Zero-sequence calculation — VERIFIED static.** V120005
  `0x99D56`/`0x99D91–0x99DCB` (V112351 `0x99B7B`/`0x99BB6–0x99BEE`) loads
  three phase-current pointers from DP page `0x11` offsets 0/2/4
  (`0x440`/`0x442`/`0x444`; phase order swapped by a configuration bit),
  computes `(sum/3) * page0xE[0x26]`, clamps to ±30 (`0xC1F0`/`0x41F0`), and
  stores the result at page `0xE[0x28]` (`0x3A8`). The constants are identical
  in V120005 and V112351. This is a verified zero-sequence/common-mode term
  feeding the modulation chain; its exact physical gain, sign convention and
  relationship to a specific patent are unproven.
* **Mode-dependent parameter function — VERIFIED structure, partial semantic
  differences.** V120005 `0x88601–0x88A66` (V112 `0x88684–0x88AC9`) switches
  on mode/status values in page `0x19[0x03]` (observed cases
  `0x20`, `0x15`, `0x10`, `0x8`, `0x6`, `0x5`, etc.), writing gains/limits
  into page `0xE[0x22]`/`[0x24]`/`[0x26]` and page `0x1B` fields. Page
  `0xE[0x26]` receives 15.0 (`0x4170`) or 30.0 (`0x41F0`) in different modes.
  The functions share most numeric constants and control structure but are not
  instruction-identical (see §9.10.4).
* **Optional ±35.016 pattern function — VERIFIED static, meaning unproven.**
  V120005 routine `0x99EAA` (analogous V112 routine) computes three patterns
  using ±35.016 literals (`0x420C1062`/`0xC20C1062`) from page
  `0xB[0x32]`/`[0x34]` and page `0x7[0x28]`/`[0x2E]`, writes
  page `0xE[0x1C]`/`[0x1E]`/`[0x20]`, and is gated by a configuration word
  bit (bit 5). The physical meaning of this injection/pattern term is not
  established.
* **Phase-order adaptation — VERIFIED static.** `0x8FDD0` rebuilds the pointer
  table at `0x440..0x468` from configuration word page `0x18[0x38]` bit 2,
  swapping phase B/C order; `0x93A4B` swaps pointer slots `0x398`/`0x39A`;
  `0x91D76` uses `0x92D10` and toggles bit 2 after 30 counts unless
  configuration bit 5 is set, then calls `0x8FDD0`/`0x93A4B`; `0x9318D`
  updates bits 2–4 from an input byte when enabled. This is verified
  phase-sequence/order adaptation code; the exact upstream trigger or physical
  wiring consequence is unproven.

#### 9.10.4 Verified V120005 versus V112351 DM differences

1. **CLA filter/state difference (verified static; task numbering corrected):**
   V120 task 5 (`A800`) has the extra `A06C` two-stage filter using
   `0x3BF3CB3E` (≈0.00744), state `A3A8`/`A3AA`, accumulators `A0F6`/`A0F8`
   (snapshot `A1F6`/`A1F8`); V112 task 5 omits it and accumulates `A06C`
   directly into `A1F6` (snapshot `A0F6`). State layout is 208 vs 202 words and
   the working/snapshot page roles are swapped; task 6 copy lengths are `0xD0`
   vs `0xCA` words. §9.11.2 shows the filter updates only the auxiliary
   frequency/filter accumulator path, not the direct modulation command path.
2. **Mode-parameter branch/divisor difference (verified static; equations in
   §9.11.3):** V120005 performs two `tbit` tests of page `0x19[0x0B]` bit 0
   (at `0x88991` and `0x889CB`) selecting `P_rated` versus `1.112*P_rated` in
   the rated-current calculation and selecting between `96.61836` and
   `107.43962` scale constants with conditional ×`0.89928`; V112351 has no
   corresponding config-bit tests in this function and always follows the
   ×`1.112`, `107.43962`, `0.9`, `0.89928` path. In addition, V120005 computes
   `page0xD[0x36]` using literal divisor `0.33` (`0x3EA8F5C3`) whereas
   V112351 loads the divisor from dynamic `page0xD[0x34]` at `0x88AA6`
   (`0x88AAE` division). These are concrete arithmetic differences in the DM
   grid-side parameter/limit function; see §9.11.3 for verified equations and
   downstream consumers, and the still-unproven behavioral consequence.
3. **ePWM reference-count difference (verified static count):** in full
   linear decoding of the DM images, every non-zero ePWM DP-page reference
   count is identical between generations except ePWM11:
   `V120 ePWM11=47` vs `V112 ePWM11=45` (difference of 2 references); other
   modules match exactly. The single differing count was not assigned a
   behavioral effect here.
4. **Parser/protocol length differences:** V120 type-2 parser expects `0x62`
   bytes after sync versus `0x74` for V112; type-1 short path checks `0x58`
   (V120) vs `0x5C` (V112). DS builders hardcode frame type 1 (V120 header
   `0x8F856`; V112 header `0x8F56A`); the type-1 path carries the bus-half and
   balance-current fields (`0x06CC`/`0x06CD`/`0x06CE`/`0x06C5`), while the DM
   type-2 path carries `0x06C4` and `0x06C6–0x06CB` only (see corrected
   §9.10.2).

#### 9.10.5 ePWM reference counts, DS observations and role inference

Full linear-scan counts of direct ePWM DP-page references (not CFG-only
counts, which undercount due to previously missing regions):

| Image | ePWM1 | ePWM2 | ePWM3 | ePWM4 | ePWM5 | ePWM6 | ePWM7 | ePWM8 | ePWM9 | ePWM10 | ePWM11 | total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| V120005 DM | 0 | 0 | 0 | 12 | 6 | 48 | 41 | 44 | 42 | 44 | 47 | 284 |
| V112351 DM | 0 | 0 | 0 | 12 | 6 | 48 | 41 | 44 | 42 | 44 | 45 | 282 |
| V120005 DS | 41 | 24 | 26 | 58 | 54 | 0 | 7 | 0 | 0 | 0 | 0 | 210 |
| V112351 DS | 41 | 24 | 26 | 58 | 54 | 0 | 7 | 0 | 0 | 0 | 0 | 210 |

* The supplied finding is essentially **VERIFIED static** with one precision:
  DS counts are identical between V120005 and V112351; DM counts are identical
  except ePWM11 (`47` vs `45`, difference 2). DM is predominantly ePWM6–11
  (`266`/`264` references) with sparse ePWM4/5; DS is ePWM1–5 plus sparse
  ePWM7 (`210` references), with no ePWM6.
* **DS static observations:** DS configures interleaved PWM (e.g. ePWM1
  `TBPRD=0x4E2` = 1250 and ePWM2 `TBPHS=0x271` = 625), uses only one
  `sinpuf32`/`cospuf32` pair in its code versus the DM's richer trigonometric/
  Park/Clarke code, and has no detected `0xA800` table copy/MemCfg setup.
  DS builder frame type is 1 (V120 DS `0x8F856`). These are verified static
  differences; they do not by themselves identify a particular power-stage
  topology.
* **Role inference (PROBABLE, not hardware-proven):** DM's three-phase command,
  zero-sequence term and ePWM6–11 compare writes are consistent with
  grid/three-phase inverter control; DS's interleaved timer/phase-shift setup
  and ePWM1–5/7 usage are consistent with a DC/DC, PV/battery-side or other
  interleaved converter stage. **Physical converter assignments, which ePWM
  drives which switches, and whether DS owns the battery DC/DC/LLC/BuckBoost
  stage remain UNPROVEN.** No datasheet pinout, schematic netlist or hardware
  measurement was available; register references are static code facts only.

#### 9.10.6 Evidence classification and effect on ranking

* **Verified static:** C28x/C2000 decode and flash/CLA memory map; complete
  CLA decode and active task 5/6/8 boundaries; `MVECT` mapping and software
  `IACK` triggering; V120/V112 CLA filter/state-layout/page-swap differences;
  DM type-2 builder/header/checksum layout and parser `r4=frame+2` alignment;
  mapping of `0x06C4` and `0x06C6–0x06CB` to the DM type-2 branch; DS type-1
  builder/header and mapping of `0x06CD`/`0x06CE` to DS frame `0x3E`/`0x40`
  and `0x06C5` to DS frame `0x4C` (`page0x3BC[0x2C]`); `0x06CC=0x06CD+0x06CE`;
  `0x06CF`/`0x06D0` unwritten in ARM; DM zero-sequence/common-mode/modulation/
  ePWM6–11 output chain; phase-order pointer adaptation; V120/V112
  mode-function branch and divisor differences; A06C PLL/ADC chain and filter
  equations; ePWM counts above; DS interleaved PWM setup and type-1 frame path.
* **Probable (inference from static code + documentation/observations):**
  DM is the grid/three-phase inverter controller and DS is an interleaved
  DC/DC/PV/battery-side controller; page `0x15`/`0x16`/`0x17` fields feed the
  documented internal diagnostic meanings; `A06C` is an estimated grid
  frequency in Hz derived from ADC voltage/current samples via the PLL;
  `0x06C5` is the DS balance-current telemetry path and its zero reflects an
  actual computed zero or sub-resolution/in-calibration term rather than an
  unused frame byte; page `0x1B`/`0xE` fields are grid-side current/power/
  thermal/bus/zero-sequence limits or gains.
* **Unproven / not established:** exact physical board pin identities of ADC
  channels/`A06C` without schematic or symbols; exact filter implementation
  system-level time constant/cutoff and whether V120's filtered-frequency
  protection path changes trip timing on hardware; exact semantics of
  `page0xE@0x22`/`[0x24]`, page `0xE` gains and ±35.016 pattern terms;
  assignment of ePWM modules to physical switches/converters or which image
  controls the battery DC/DC stage; implementation of CN115241926B
  direction/hysteresis midpoint balancing (no verified active-current
  sign/hysteresis code found), or any other specific patent control law;
  causal link between the verified V120/V112 DM code differences and Labor's
  sustained-charging anomaly or observed bus balance; whether `0x06C5=0` is
  true zero current or a scaling/upstream limitation; exact caller/cadence of
  CPU routine `0x99F06` (no direct literal branch/call/pointer to `0x99F06`
  found in flash).
* **Ranking effect (preserves §9.6 order):** H7 (measurement/calibration/
  timing/sign) and H4 (capacitive-load/PCC boundary handling) remain ranks 1–2
  for the charging anomaly; H1 (PCC feedback/configuration) remains rank 3
  (medium firmware-feature difference, low-medium sole cause); H2 remains rank
  5 (low for the charging anomaly, medium-low as hidden firmware-difference
  axis) but now has **stronger verified static evidence of real DM
  firmware-version differences** (CLA filter, mode-parameter branches/divisor)
  alongside distinct frame/parser lengths; this does not establish a causal
  role because both devices keep bus halves balanced within 0.4 V and no
  direction/hysteresis or zero-sequence telemetry is available. H3, H6 and H5
  remain unchanged. The independent energy-balance constraint and the need
  for independent calibrated AC/DC measurements remain mandatory; static
  firmware evidence does not close or alter the unresolved residual.

### 9.11 Independent resolution of the §9.10 open questions (2026-12-20)

Method remains strictly read-only static decoding of the same official
V120005 and V112351 `ESHV_ARM.bin`, `ESHV_DM.bin` and `ESHV_DS.bin`
archives; no device communication, execution, flashing, configuration,
service, gateway, Viewer or repository setting was changed. ARM file offsets
retain the +`0x8000` mapped-address convention; C28x/CLA addresses are
16-bit word addresses in the flash-mapped image. No symbols or hardware
validation were available.

#### 9.11.1 ARM parser versus DM/DS telemetry producer (resolved)

The apparent contradiction in §9.10 is resolved by the parser's two
frame-type branches; the earlier §9.10.2 table mixed fields from both.

* **DM type-2 producer and parser fields — VERIFIED static.**
  * V120005 DM frame builder `0x88174–0x88600` builds the type-2 frame into
    `0xFD40` from source `0xFE00` (V112351 swaps source/output). The ARM
    type-2 branch (`0x25CFC`, `r1=0x62`; V112 `0x2486C`, `r1=0x74`) writes:
    * `W+0x0C..W+0x16` = `0x06C6..0x06CB` from DM frame offsets
      `0x2E..0x39` (six 16-bit fields from page `0x15[0x0A..0x14]`).
    * `W+0x08` = `0x06C4` from DM frame offset `0x3A` (page
      `0x16[0x3C]`, `f32toi16`).
    * It does not write `W+0x0A`, `W+0x18`, `W+0x1A` or `W+0x1C`; its later
      reads of DM frame bytes `0x44..0x63` fill other ARM structures.
* **DS type-1 producer and parser fields — VERIFIED static (corrects §9.10.2).**
  * V120005 DS builder `0x868AF–0x86CD3` (V112 DS `0x868AF–0x86CD6`) writes
    output `0x11340` from source `0x11240`; header builder V120 `0x8F856`
    (V112 `0x8F56A`) writes sync `55 AA`, type `0x01` at byte 2, length and
    checksum. The ARM type-1 branch (`0x25CF8`→`0x25DF8`→`0x2602A`, accepts
    `r1=0x58`; V112 `0x24868`→`0x24966`→`0x24C8C`, `r1=0x5C`) is the only
    branch that reaches the half-bus decode block.
  * The temporary frame-pointer shifts are verified: V120 `r4 += 9` at
    `0x26034`, restored by `subs r4, #9` at `0x2628C`; V112 `ldrb r1,[r4,#5]!`
    at `0x24C96`, restored by `subs r4, r4, #5` at `0x24E78`. The half-bus
    offset is initialized to `0x3C` (V120 `0x262AA`, V112 `0x24E92/0x24E94`).
  * Corrected field mapping (frame offset includes the 2-byte sync prefix;
    `r4 = frame + 2`):

    | DS source field | Builder site | Frame offset | Parser `r4` offset | ARM field / register |
    |---|---|---:|---:|---|
    | `page0x3BC[0x10]` ×10 → U16 | V120 `0x86BB5–0x86BC6`; V112 `0x86B8D–0x86B9E` | `0x3E–0x3F` | `+0x3C` | `W+0x1A` = `0x06CD` |
    | `page0x3BC[0x12]` ×10 → U16 | V120 `0x86BC7–0x86BD8`; V112 `0x86B9F–0x86BB0` | `0x40–0x41` | `+0x3E` | `W+0x1C` = `0x06CE` |
    | status/flags AR2/AR3 | V120 `0x86BDB–0x86BFB`; V112 `0x86BB3–0x86BD3` | `0x42–0x43` | byte `+0x40` | parser flags |
    | `page0x3BC[0x2C]` `f32toui16` | V120 `0x86C3C–0x86C46`; V112 `0x86C14–0x86C1E` | `0x4C–0x4D` | `+0x4A` | `W+0x0A` = `0x06C5` |
    | computed sum | V120 `0x2654C/0x2654E`; V112 `0x253A0/0x253A2` | — | — | `W+0x18` = `0x06CC` |

  * `page0x3BC[0x2C]` (V120 DS `0x86C3C`; V112 DS `0x86C14`) is scaled by DS
    routine `0x8A502` (V112 `0x8A40F`) from `page0x3C0[0x2C]` by reciprocal
    `1/max(page0x3C1[0x20],1)` (V120 `0x8A5A9–0x8A5B9`; V112 analogous). The
    earlier attribution to DM page `0x3B7[0x12]`/routine `0x8D0DE` is withdrawn
    and was caused by mixing the type-2 and type-1 parser branches.
  * V112 DS writes different intermediate source pages at frame `0x44–0x4B`
    (`0x3E4[0x28]` vs V120 `0x3E5[0x1E]` at `0x44`, etc.), but those fields
    go to another ARM structure, not to `S`; the shared `0x3E/0x40/0x4C`
    fields and `0x06CD/0x06CE/0x06C5/0x06CC` mapping are identical in both
    generations. V112's extra 32-bit fields after `0x4E` account for the
    longer `r1=0x5C` type-1 frame.

#### 9.11.2 `A06C`: physical signal, ADC/calibration chain, CLA filter and effect

* **Signal identity — STRONG static inference (not symbol/hardware-proven).**
  V120 DM `0x991C1` and V112 DM `0x98F21` are the only direct writers of
  `A06C`:
  `A06C = 3183.099121 * (page0xB[0x1A] + page0xB[0x28])`,
  where `0x4546F196 = 3183.099121 = 20000/(2π)` and
  `page0xB[0x28] = 0x3C80ADFC = 0.015707962 = 2π*50/20000`.
  `page0xB[0x1A]` is the PLL frequency-correction term. Thus `A06C` is a
  **CPU-computed PLL estimated grid frequency in Hz** for the nominal 50 Hz
  case, not a direct ADC sample. The factor 20000 implies a 20 kHz nominal
  PLL/control-update model. No symbol name, hardware pin or live measurement
  proves the physical board signal, and the fixed nominal frequency/pole
  identity remains inferred from the arithmetic.
* **ADC/Clarke/PLL upstream chain — VERIFIED static addresses.**
  * ADC initialization `0x8C68E` configures ADCA/B/D (`0x7400`/`0x7480`/
    `0x7580`, result bases `0xB00`/`0xB20`/`0xB60`). SOC1 uses `CHSEL=1`
    (`RESULT1`), SOC4 uses `CHSEL=2` (`RESULT4`), SOC0 uses `CHSEL=0`
    (`RESULT0`); `TRIGSEL=0x0F` selects ePWM6 SOCA and `ACQPS=0x2D` or `0x64`.
  * Scaling routine `0x99953` writes:
    * `A040/A042/A044` = `cal[page0x3B2@0/2/4]*(0x800 - ADCA/B/D_RESULT1) - off[page0x13@0/2/4]`
      for the three PLL/Clarke inputs;
    * `A046/A048/A04A` = `bias[page0xF@0x3A/3C/3E] + cal[page0x3B2@6/8/A]*(ADCx_RESULT4 - 0x800) - off[page0x13@6/8/A]`
      (the three phase-current group consumed by zero-sequence routine
      `0x99D56`/`0x99B7B`);
    * `A052/A054/A056` from `ADCx_RESULT0` with calibration/offset
      `page0x3B2/page0x13 @0x12/0x14/0x16`.
  * `0x99A3E` computes Clarke alpha/beta from the three input pointers
    (`page0x11` slots `0x6/0x8/0xA` → `A040/A042/A044`; phase order selected
    by `0x8FDD0` using page `0x18[0x38]` bit 2) and writes `page0xB[0]/[2]`;
    PLL routine `0x989D2` updates phase/frequency (`page0xB[0x1A]`, sin/cos
    `page0xB[0x24]/[0x26]`) and the `A06C` writer `0x991C1` converts the sum to
    Hz. `page0xB[0x28]` is the fixed nominal angular step `2π*50/20000`.
  * Exact physical pin names (A1/B1/D1 etc.), physical converter/power-stage
    assignment and factory calibration origin remain inferred/unproven; the
    calibration equations and RAM/ADC addresses are verified static facts.
* **CLA task 5 filter equations — VERIFIED static (V120005; V112 differs).**
  Task 5 is `MVECT5 = 0xA800` (not task 1). V120005 at `0xA800–0xA826`:
  * `MR1 = u = A06C` (`@0xA06C`).
  * `MR3 = α = 0x3BF3CB3E = 0.00743999984` (≈0.00744).
  * `s1_new = s1 + α*(u - s1)`, stored to `A3A8`:
    `0xA80C–0xA818`.
  * `s2_new = s2 + α*(s1_new - s2)`, stored to `A3AA`:
    `0xA816–0xA824`.
  * `A0F6 += u` (`0xA81E/0xA820`); `A0F8 += s2_new` (`0xA822–0xA826`);
    counter `A18E += 1` (`0xA800–0xA80A`).
  * Task 8 (`MVECT8=0xAB56`) clears `A3A8/A3AA` at `0xAB6C/0xAB70`; task 6
    (`MVECT6=0xAAEA`) snapshots/clears the working page including `A0F6/A0F8`
    (`0xD0` words). V112351 task 5 (`0xA800–0xA80C`) has no filter and
    directly does `A1F6 += A06C` (plus counter `A288`); its task 6 copies/swaps
    the 202-word state layout.
* **CPU scaling and downstream consumers — VERIFIED static.**
  * V120 scaling `0x89121` computes `scale = 1/max(page0x28A[0x0E],1)`,
    then writes `page0x15@0x36 = scale*A1F6 + 0.005` (bias `0x3BA3D70A`) and
    `page0x15@0x38 = scale*A1F8 + 0.005`. V112 scaling `0x89B93` writes only
    `page0x15@0x36 = scale*A0F6 + 0.005` and copies the same value to
    `page0x15@0x38` at `0x89DE3`; V112 has no filtered accumulator.
  * V120 unfiltered average `page0x15@0x36` is read by telemetry/frame builder
    `0x88274`, scaling relay `0x893CC`, grid/power-control and protection/
    derating code at `0x8A22D`, `0x8C963`, `0x8ECBC`, `0x8ECDE`, `0x8F090`,
    `0x9001D`, `0x90025`, `0x91347`, `0x9135C`, `0x92856`, `0x92F6A`,
    `0x92F91`, `0x9363D` (including frequency-threshold/overfrequency logic).
  * V120 filtered average `page0x15@0x38` is read **only** in the
    protection/state routine containing `0x8C941`, at `0x8C99E`, `0x8C9E9`,
    `0x8CA3F` and `0x8CA68`, where it is fed
    to threshold/comparison helpers and drives state/protection flags and
    debounce counters (`page0x18@0x38` bit 0x100, `page0x40C@0x21` bits 4/8,
    `page0x256` counters, `page0x18@0x23=0xB4`), not direct PWM/modulation
    command arithmetic. V112 has the same value in both `0x36`/`0x38`, so its
    corresponding protection path sees the unfiltered average. Therefore the
    V120 extra filter affects **frequency protection/state/telemetry
    conditioning** (and potentially trip/flag timing), not the direct
    three-phase modulation loop; the exact runtime effect remains unproven.
* **Execution cadence — PARTIAL static / not fully proven.**
  * `IACK #0x10` in CPU routine `0x99F06` at `0x99F2A` software-forces task 5
    once per execution of `0x99F06`; `IACK #0x20` at `0x99F30` conditionally
    forces task 6 when the PLL phase-wrap flag `page0x18[0x36]` bit 9 is set,
    and the flag is cleared at `0x99F32`; task 8 is forced at `0x8A579` and
    `0x91658`. No DMA `DmaClaSrcSelRegs` writes were found; `MCTL.IACKE=1`
    makes `IACK` software-trigger the tasks.
  * The `A06C` formula (`20000/(2π)`), nominal angular step `2π*50/20000`,
    and ePWM3–11 `TBPRD=0x5DC` (1500) plus ADC SOC `TRIGSEL=0x0F` (ePWM6
    SOCA) are all consistent with a PWM-synchronous 20 kHz-class sample model,
    but the exact TBCLK/switch rate depends on clock-divider settings and was
    not proven. No direct `lcr`/literal branch or pointer to `0x99F06` was
    found in the flashed DM image (searched both word-aligned pointers and
    branch/literal targets), so its caller and exact invocation cadence remain
    unresolved statically; this is recorded as a non-finding, not a hardware
    rate claim.

#### 9.11.3 V120005 vs V112351 mode-parameter function: semantic diff

The branch descriptor table on `page0x19[0x03]` is **identical** in V120005
and V112351. Branch writes (`page0x1B`, `page0xE` and the page0x3B2/3B4 gain
rescaling coefficients) are the same; the verified differences are in the
common post-processing. Define `P` = branch power/descriptor values
(`default=1000`, `0x05=5000`, `0x06=6000`, `0x08=8000`, `0x10=10000`,
`0x15=15000`, `0x20=20000`; mode byte uses BCD-like values and these values
numerically match W ratings, but no symbol proves units); `Vnom = 230.0`
default from `page0x24F[0x18]` (`0x8B91E`), `Fnom=50.0` default from
`page0x250[0x00]` (`0x8B923`).

Branch-only outputs (identical V120/V112, mode-dependent):

| Mode `page0x19[0x03]` | `1B@0A`,`@0C` | `1B@12` | `1B@16` | `1B@18` | `1B@24` | `1B@26` | `E@22` | `E@24` | `E@26` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| default | 1000 | 2000 | 10.87 | 14.5 | 87 | 960 | 7.1295 | 6.64125 | 15 |
| 0x05 | 5000 | 16000 | 10.87 | 14.5 | 87 | 960 | 14.259 | 13.2825 | 30 |
| 0x06 | 6000 | 16000 | 13.04 | 17.4 | 87 | 960 | 14.259 | 13.2825 | 30 |
| 0x08 | 8000 | 16000 | 17.39 | 21.7 | 87 | 960 | 10.69425 | 9.96187 | 30 |
| 0x10 | 10000 | 40000 | 21.74 | 29.0 | 75 | 930 | 10.69425 | 9.96187 | 15 |
| 0x15 | 15000 | 40000 | 32.61 | 43.5 | 75 | 880 | 7.1295 | 6.64125 | 15 |
| 0x20 | 20000 | 40000 | 37.68 | 43.5 | 75 | 850 | 7.1295 | 6.64125 | 15 |

(The mode branch also stores `page0x1B@0x1E=0.06`, `@0x23` etc. from common
code; `page0x1B@0x14` receives the computed `X` below. The earlier summary's
`E@26` mode assignment is confirmed by branch stores: 15/30 as shown.)

Common post-processing: let flag `b = page0x19[0x0B] bit0` (V120 only).
* V120005:
  * `P_eff = P` if `b=1`, else `P_eff = 1.112*P`.
  * `X = min((1/3)*(P_eff/Vnom), 35.8132057)` → `page0x1B@0x00` and
    `page0x1B@0x14`; `page0x1B@0x02 = √2*X`; `@0x04 = @0x02 = √2*X`;
    `@0x06 = ratio(@0x10)*√2*X`; `@0x08 = max(√2*Vnom,10)`; `@0x10` =
    ratio of branch `@0x0A/@0x0C` (1.0 for all branch descriptors).
  * If `b=1`: final `1B@0x0E = 1B@0x0C = 0.9*96.6183624*Vnom`;
    if `b=0`: `r0 = 0.9*107.439621*Vnom`; `1B@0x0E = r0`;
    `1B@0x0C = 0.899280608*r0 = 0.9*96.6183624*Vnom`;
    then `1B@0x0A = @0x10 * new_1B@0x0C` (branch ratio `@0x10=1`, so
    `@0x0A=@0x0C`).
  * `page0x7@0x0C = 0.0014701071/E@0x24` and
    `page0x7@0x0E = 0.0013524240/E@0x24` (`0x8897D/0x8897E`).
  * `page0xA@0x20 = min(0.7071068*1B@0x0C/Vnom, 61.5)`.
  * `page0x257@0x38 = min(82.8796, 1944.65002 * previous scale page0x3B4@0x06)`
    (V112 writes the corresponding value to `page0x1F@0x28` at `0x88A9C–0x88AB4`).
  * `page0xD@0x36 = (0.05 * 1B@0x02) / 0.33` (literal divisor `0x3EA8F5C3`).
  * Rescaling of `page0x3B2` fields by `page0x3B4` ratios uses the branch
    coefficients (`0.0244284/0.0238037/0.465244` or
    `0.0193865/0.0195915/0.369241` for default/5/6/8; fixed
    `0.0407127/0.0380859/0.775406` for 10/15/20), with V120 page roles
    `page0x3B2=work`, `page0x3B4=scale`.
* V112351:
  * No `page0x19[0x0B]` bit tests in the mode function; it always uses the
    `1.112` path: `P_eff = 1.112*P`, and final
    `1B@0x0E = 0.9*107.439621*Vnom`,
    `1B@0x0C = 0.899280608*1B@0x0E = 0.9*96.6183624*Vnom`.
  * Same final `@0x0C/@0x0A` as V120, but `@0x0E` differs by 11.2%; `X`,
    `@0x02`, `@0x04`, `@0x06`, `@0x14`, `@0x1A` and `1C@0x0E` differ by
    11.2% versus V120 `b=1` (and match V120 `b=0`). The same `@0x04=@0x02`
    copy is present in V112 (`0x88A83`).
  * `page0x7@0x12/0x14` receive the same two constants divided by `E@0x24`
    (field addresses shifted from V120 `0x0C/0x0E`).
  * Rescale gain fields/page roles are swapped (`V112 page0x3B4=work`,
    `page0x3B2=scale`).
  * `page0xD@0x36 = (0.05 * 1B@0x02) / page0xD@0x34`
    (`page0xD@0x34` read at `0x88AA6`, division at `0x88AAE`).

**Downstream mapping to operating domains — verified addresses, physical
labels inferred where stated.**
* **PCC/active-power feedback and grid-side current/power control:** V120
  function `0x8A0F7` (consumers at `0x8A1C2`, `0x8A233`, `0x8A269`, `0x8A28A`)
  reads `1B@0x0A`/`@0x0C` and scaled `page0x3B2` fields to compute
  current/power-reference limiting (including a sqrt of
  `1B@0x02² - page0x7@0x28²`); function `0x8DE70` uses
  `1B@0x0C`/`@0x0E` for its current/reference terms; function `0x934D7`
  clamps a power/current term using `1B@0x12`, `1B@0x0A` and the sum
  `page0x17@0x1C+0x1E+0x20` (the exact physical names of those page `0x17`
  quantities are not symbol-proven). The mode-function inputs `page0x19@0x03`
  and V120 `page0x19@0x0B` are loaded from incoming DM/ARM frame bytes
  (`0x881A6` for mode, `0x8819F` for `0x0B` at V120; V112 `0x87836`/analogous
  frame path), not from the verified ARM `0x1060` PCC Meter Control field;
  no direct static path from `0x1060`, PCC CT ratio/bias/purchase settings to
  this DM mode function was found. Thus the mode arithmetic differences are
  **grid-side current/power-limit/control parameter differences**, not proven
  to be controlled by a user-exposed PCC setting.
* **Low-PF/reactive and zero-sequence compensation (labels partly inferred):**
  `E@0x26` is the
  zero-sequence gain consumed by `0x99D56` (V120) / `0x99B7B` (V112):
  `(phase-current sum/3)*E@0x26`, clamped ±30, stored `E@0x28` and subtracted
  equally from phase commands. Its mode table is identical V120/V112 (15/30),
  so no version-specific zero-sequence gain difference exists. `E@0x22` and
  `E@0x24` enter the grid-control loop `0x98004` (state `page0x18@0x11==2`
  and configuration bit `page0x18@0x38` bit 5 path; also `0x981E2`/`0x98093`
  for the alternate `page0xA@0x30/0x32` values). Their mode branch values are
  identical V120/V112; the version difference is in the common-code scaling
  and divisor/limit behavior described above. The dynamic `page0xD@0x34`
  (produced by `0x8D338`/equivalent, written from `page0x6@0xA` clamped
  0..0.33) is read by `0x980FA`/`0x9815E` in `0x98004` and by V112 `0x88AA6`
  in its mode function. This places the changed branch/divisor in the
  grid-voltage/current-control state machine; a specific low-PF patent
  control law is not proven, but the verified differences directly alter
  V120/V112 control gains/limits in this domain.
* **Overload/thermal/DC-bus derating and overfrequency:** `1B@0x14` (rated
  current `X`) or `@0x1A` (bus-derated `X`) and `@0x16/@0x18` are compared
  against phase RMS `page0x16@0x2A/2C/2E` in `0x8BFD3–0x8C07D` with
  debounce counters (3000/500/50 counts) and `0x257@0x16/0x40C@0x27`
  flags; `@0x26` is used at `0x927D4` to form
  `max(0, page0x15@0x00 - 1B@0x26)*0.005`, `1 - that` clamped to 0.1..1.0,
  scaling `1B@0x00` into `1B@0x1A` and `1C@0x0E = Vnom*3*1B@0x1A` (bus-voltage
  derating; slope constant `0x3BA3D70A=0.005`, clamp `0x3DCCCCCD=0.1`). `@0x24` (87/75) and `@0x1E=0.06` are used in the thermal
  derating function `0x8F098`; `@0x0A` and `page0x15@0x36` are used in
  `0x9133A` frequency/overfrequency scaling. These map the mode table values
  to current/overload, thermal, DC-bus and frequency derating, and show where
  the 11.2% scaling difference and dynamic-vs-0.33 divisor can affect
  limits/derating; the causal link to observed ARI/Labor behavior is still
  unproven.
* **Battery charging:** no verified static path was found from the changed
  DM mode-function fields to DS battery DC/DC current/power control or to the
  DS `0x06C5` balance-current source. The DS image has its own control/ADC
  path and shares the ARM telemetry protocol; attributing Labor's
  sustained-charging anomaly to the DM mode-function difference is therefore
  not supported by these static facts.
* **Manufacturer-supported settings:** the branch mode byte
  `page0x19[0x03]` and V120 flag `page0x19[0x0B]` bit 0 are runtime DM frame
  inputs (source bytes at `0x881A6` and `0x8819F` for V120; V112 analogous
  mode path at `0x87836`), not hardcoded in the mode function. `Vnom`/`Fnom`
  (`page0x24F@0x18`, `page0x250@0`; initialized to 230.0/50.0 at `0x8B9DD`
  and loaded/copied via the table at `0x97C0` in `0x86ABF`/`0x8BAB3`) enter
  the common equations above. The exact manufacturer menu/Modbus/grid-code
  mapping that writes each incoming frame byte and `0x97C0` row is not
  proven from the static DM image; the V120 `page0x19@0x0B` bit 0 behavior
  is absent from V112, so V112 appears hardcoded to the `1.112` path while
  V120 honors the runtime flag. No new static link was found between a
  user-facing PCC Meter Control setting and these DM calculations.

**Evidence classification for §9.11.**

* **Verified static:** corrected branch attribution and DS frame mappings;
  `0x06C5` source `page0x3BC[0x2C]` at frame `0x4C`; `0x06CD/CE` source
  `page0x3BC[0x10/0x12]` at frame `0x3E/0x40`; `0x06CC` sum; CLA task 5/6/8
  `MVECT` and software `IACK`; V120/V112 task 5 filter/accumulator equations
  and state layout; `A06C` writer arithmetic, ADC/calibration/Clarke/PLL
  chain, scaling to `page0x15@0x36/@0x38` and exact consumer lists; mode
  branch table values and common equations; V120 `page0x19@0x0B` bit 0 and
  divisor `0.33` differences; V112 dynamic `page0xD@0x34` input and
  `page0x15@0x38` copy; downstream consumer addresses and debounce/limit
  behavior.
* **Probable inference:** `A06C` is grid-frequency in Hz; `page0x1B`/`0xE`
  fields are grid-side current/power/thermal/zero-sequence control or limit
  quantities; the V120/V112 mode-function arithmetic differences affect
  grid-side control/derating (including possible protection timing via the
  filtered `page0x15@0x38`), not direct PWM carrier generation or a proven
  battery loop.
* **Unproven / not established:** exact board pin identities and physical
  converter/power-stage assignment; exact `0x99F06` caller/cadence and TBCLK
  divider; exact runtime behavioral effect/causality of the arithmetic
  differences on ARI/Labor; specific patent implementation; whether
  `0x06C5=0` reflects true zero balance current or upstream calibration/
  scaling; exact menu/Modbus mapping of the incoming DM config-frame bytes
  and `0x97C0` settings.

This resolution preserves the §9.6 ranking order and the independent
energy-balance constraint; it strengthens the static evidence for real
V120/V112 differences in the DM grid-control parameter/filter paths while
leaving the observed charging residual and causal attribution unresolved.

### 9.12 Active-power measurement chain and V112 `absf32` sign loss (2026-12-21)

Method: continued strictly read-only static decoding of the same official
V120005 and V112351 `ESHV_DM.bin`, `ESHV_DS.bin` and `ESHV_ARM.bin`
archives, plus offline arithmetic simulation of the decoded equations. No
device was contacted; no firmware, register, configuration, service, gateway,
Viewer or repository operational data was changed. As before, C28x/CLA
addresses are 16-bit word addresses in the flash-mapped image and ARM file
offsets carry the +`0x8000` mapped-address convention. No symbol table or
hardware pin-level confirmation is available.

#### 9.12.1 ADC/CLA measurement groups and active-power products

The DM measurement update can now be split into verified arithmetic groups.
All statements about the **dimension** of a group follow from the decoded
RMS/telemetry conversion factors and the product equations; exact board
channel names and the physical measurement points remain inferences.

| DM RAM group | Producer / calibration | CPU RMS field | Builder factor and destination | Inferred dimension |
|---|---|---|---|---|
| `A040/A042/A044` | `0x99953` from ADC result1 (`0x800-raw`), cal `page0x3B2[0/2/4]`, offset `page0x13[0/2/4]`; also Clarke/PLL input | `page0x16[0x0C/0E/10]` | ×10 (`0x4120`) → frame `0x08/0A/0C` → ARM `0x048D/0498/04A3` (`V_L1/2/3`) | phase voltage |
| `A046/A048/A04A` | `0x99953` from ADC result4, bias `page0xF[0x3A/3C/3E]`, cal `page0x3B2[6/8/A]`, offset `page0x13[6/8/A]` | `page0x16[0x24/26/28]` | ×100 (`0x42C8`) → frame `0x1E/20/22` → ARM `0x048E/0499/04A4` (`I_L1/2/3`) | phase current |
| `A052/A054/A056` | `0x99953` from ADC result0, cal `page0x3B2[0x12/14/16]`, offset `page0x13[0x12/14/16]` | `page0x16[0x18/1A/1C]` | ×10 → frame `0x10/12/14` → ARM `0x04001760+0x14/+0x24/+0x34` | phase voltage |
| `A058/A05A/A05C` | `0x98FB8` state 0/1/2 from ADCA/B result3 (and calibration `page0x3B2[0x18/1A/1C]`, offset `page0x13[0x18/1A/1C]`) | `page0x16[0x1E/20/22]` | ×10 from `page3B8[0x06/08/0A]` | phase voltage |
| `A06E/A070/A072` | `0x98FB8` state 0/1/2 from ADCA result3, cal `page0x3B2[0x2E/30/32]`, offset `page0x13[0x2E/30/32]` | `page0x16[0x2A/2C/2E]` | ×100 from `page3B8[0x1A/1C/1E]` → frame `0x26/28/2A` → ARM `0x04001760+0x16/+0x26/+0x36` | phase current |
| `A066/A068/A06A`, `A074/A076/A078` | `0x98FB8` states 0/1/2 from ADCA/B result5, cal `page0x3B2[0x26/28/2A]` and `[0x34/36/38]`; `A074/76/78` additionally subtracts one third of the previous three-value sum | sums only: `A1D0/D2/D4` and `A1CA/CC/CE` → `page0x15[0x10/12/14]` and `[0x0A/0C/0E]` | averaged DC/slow values; no square or product accumulator found | unresolved auxiliary groups; not in the active-power product path |

The `0x98FB8` routine advances a 4-state index in `page0xF[0x03]`
(0→1→2→3→0), filling slot 0/1/2 of the phase groups and writing the
scalar auxiliary values `A07C/A086/A088` in slot 3 (`case0` at `0x9914D`,
`case1` at `0x990EB`, `case2` at `0x99085`, `case3` at `0x9903D`). The
decoded state equations include:
* `A05E = A050 + A052 - A058`, `A060`, `A062` (squared into
  `A130/A132/A134`);
* `A07E = A07C + A058 - A040`, `A080`, `A082` (squared into
  `A14A/A14C/A14E`);
* `A08A = A086 + A052 - A058`, `A08C`, `A08E` (squared into
  `A150/A152/A154`).
These equations are consistent with `A058` being a voltage group, but they
do not by themselves prove the board net name (e.g. grid-side filter
capacitor voltage, internal bridge voltage or external PCC sample).

V120 CLA task 5 (`0xAA6E–0xAAB0`) forms two independent three-phase
active-power product sets, plus the reactive/negative-sequence term:
* `P1_i` accumulators `A156/A158/A15A` add
  `A046*A052`, `A048*A054`, `A04A*A056`;
* `P2_i` accumulators `A15C/A15E/A160` add
  `A06E*A058`, `A070*A05A`, `A072*A05C`;
* `A164` adds `(1/sqrt(3)) * [ A04A*(A040-A042) +
  A048*(A044-A040) + A046*(A042-A044) ]`, with constant
  `0x3F13CD36 = 0.5773500204`.

Task 6 snapshots the working page to the CPU snapshot page (V120
`A1C0` base, 0xD0 words). The CPU scaling routine multiplies the snapshot
products by `1/max(window_count,1)` (`0x8912D–0x8913A`, count at
`page0x28A[0x0E]`; V112 analog `0x89B9C`, count at `page0x286[0x08]`):
* V120 `page0x17[0x16/18/1A]` = signed scaled `P1_L1/L2/L3`
  (`A256/A258/A25A`); `page0x17[0x22]` = their sum (total P1);
  builder `0x882DD–0x882FB` converts total P1 (plus `page0x25A@0x18`,
  ×0.1) to frame `0x16/17` → ARM `0x0485`; per-phase P1 is builder
  `0x884C9–0x88506` (frame `0x44/46/48`, ×0.1) → ARM
  `0x048F/049A/04A5`.
* `page0x17[0x1C/1E/20]` = signed scaled `P2_L1/L2/L3`
  (`A25C/A25E/A260`) in V120; V112 stores the same three products at
  `page0x17[0x1A/1C/1E]`.
* `page0x17[0x24]` = total reactive/filter term: V120 `0x89261–0x89280`
  takes signed `page0x17[0x24]` from scaled `A264`, applies `negf32`
  only when `page0x18@0x38` bit 2 is set (at `0x89265–0x89269`; when bit 2
  is clear the positive path at `0x89271–0x89278` is used), and adds
  `sum(page0x16[0x0C/0E/10]^2) * page0xB@0x3A`. V112 has the equivalent
  structure with the relocated bit `page0x40C@0x2C` bit 2
  (`0x89CC9–0x89CE6`). Builder `0x88392–0x883AA` sends `page0x17[0x24]`
  (×0.1) to frame `0x24/25` → ARM `0x0486` total reactive power.
* V120 also low-pass filters the four P1 values `page0x17[0x16/18/1A/22]`
  into `page0x18[0x02/04/06/08]` with coefficient
  `0x3D71A9FC = 0.0590000004` (`0x892A7–0x892E7`); V112 has the same
  coefficient at `0x89C1C` and its relocated filter chain.

#### 9.12.2 Verified semantic difference: V112 applies `absf32` before scaling `P2_i`

The only substantive sign-handling difference found in the active-power
measurement update is unambiguous in the CPU code:

* **V120005 — signed.** At `0x89230–0x89242`, the CPU loads
  `A25C/A25E/A260` (`page0x289[0x1C/1E/20]`) and stores
  `scale*r2/r1/r0` directly to `page0x17[0x1C/1E/20]`; there is no
  `absf32` instruction in this block.
* **V112351 — absolute value.** At `0x89C92–0x89CA8`, the CPU loads
  `A15A/A15C/A15E` (`page0x285[0x1A/1C/1E]`, the V112 layout-shifted
  equivalents of the same three window product sums), executes
  `absf32` on **each** of the three values (`0x89C9A`, `0x89C9C`,
  `0x89C9E`), scales each by the same reciprocal count, and stores the
  non-negative results to `page0x17[0x1A/1C/1E]`.

This is an absolute value of the **window-accumulated sum**, not a
per-sample full-wave rectifier:
`P2_i(V112) = |sum_k p_i(k)| / N`, whereas V120 retains
`sum_k p_i(k) / N`. Near zero or with a negative/low-power-factor phase
trajectory, a negative or oscillating-signed phase average is therefore
converted into a positive energy-like value in V112. There is no later
negation of these fields in any traced DM consumer.

Downstream propagation (all verified static):

1. **Measurement correction path.** V120 `0x8930D–0x89359` loads the
   signed `page0x17[0x1C/1E/20]` and combines them with the
   `page0x25A` correction fields (`call942A4/A9/AE/B3/B8/BD`, i.e.
   `page0x25A@0x1A/1C/1E/20/22/24`) and the P1 fields before calling
   `0x90663`/`0x89952`. V112's corresponding block
   (`0x89D5D–0x89DAE`) loads `page0x17[0x1A/1C/1E]` — already
   absolute-valued at `0x89CA4–0x89CA8` — so the correction arithmetic
   receives a different sign distribution.
2. **Window averaging and ARM frame.** V120 `0x8BB44/0x8BB5A/0x8BB6E`
   accumulate `page0x17[0x1C/1E/20]` into `page0x3B6`, then `0x8D0DE`
   publishes their 500-sample averages to `page0x3B7[0x18/1A/1C]`.
   Builder `0x882FC–0x8834E` adds the corresponding `page0x25A` terms
   (`page0x3B7[0x1E/20/22]`), clamps with `max(0, ...)`, multiplies by
   `0.1`, and writes frame `0x18/1A/1C`. The ARM type-2 parser writes
   those fields to `0x04001760+0x18/+0x28/+0x38` (`0x25DD8`, `0x25DE6`,
   `0x25DFC`). V112 accumulates the already-absolute `P2_i` at
   `0x8BAED/0x8BB03/0x8BB17`; therefore V112's frame/ARM fields differ
   whenever any `P2_i` phase average is negative. The exact consumer of
   the ARM `0x04001760` structure is only partly resolved (format/output
   routines at `0x7CBA` and `0x9466` read +0x14/+0x24/+0x34 and
   +0x18/+0x28/+0x38 respectively); it is not assumed to be a CHINT
   register path.
3. **DM grid-control limit helper.** V120 `0x934D7–0x934F3` (called from
   `0x8A1B8`) and V112 `0x92C51–0x92C6D` (called from `0x89795`) are the
   same arithmetic helper. With `d = page0x1B@0x0A`,
   `m = page0x1B@0x12`, and `S` the sum of the three phase fields, it
   returns
   `L = min(1.100110054*d, max(m - S, 0))`
   (constant `0x3F8CD068 = 1.100110054`; `S` is
   `page0x17[0x1C]+[0x1E]+[0x20]` in V120 and
   `page0x17[0x1A]+[0x1C]+[0x1E]` in V112). The result is saved in
   `XAR3`, negated (`0x8A1E2` V120, `0x897C3` V112) and used as a
   negative-direction lower clamp in the grid-side power/current
   reference computation. Because V112's `S` is
   `|P2_L1|+|P2_L2|+|P2_L3|` instead of the signed phase sum, the
   available headroom is systematically reduced whenever any phase
   average is negative (and also for an all-negative total, where V120
   `m-S = m+|S|` while V112 uses `m-|S|`).

**Correction to the runtime values of `d` and `m`.** The branch descriptor
table in §9.11.3 initially writes `page0x1B@0x0A`/`@0x0C = P` and
`page0x1B@0x12 = m` (`default=1000/2000`, `0x05=5000/16000`,
`0x06=6000/16000`, `0x08=8000/16000`, `0x10=10000/40000`,
`0x15=15000/40000`, `0x20=20000/40000`), but the common post-processing in
the **same** mode function overwrites `@0x0C` and then `@0x0A` before the
limit helper runs. In V120005 the overwrite is at `0x889E1–0x889FD`
(`@0x0E`, `@0x0C`, then `@0x0A = @0x10 * @0x0C`); V112351 has the
relocated identical sequence at `0x88A5F–0x88A68`. The reset routine
(`0x8E533` V120; `0x8DDF0` V112) already initializes
`page0x1B@0x0A = @0x0C = 20000.0`, `@0x12 = 40000.0`.

Consequently the runtime values consumed by the limit helper are:
* **`d = page0x1B@0x0A = 0.9 * 96.6183624 * Vnom * (@0x10/@0x0C branch
  ratio) = 0.9 * 96.6183624 * Vnom`**. `@0x10` is the branch ratio
  `@0x0A/@0x0C = 1.0` for every descriptor row, so at the default
  `Vnom = 230.0 V` this is **`d = 20000.0010`** for every mode. The
  `1.100110054*d` cap is therefore **`22002.202`** in the same power
  units, not a mode-dependent 1100/5500/… value. `V120/V112` share this
  post-processing and `d` is not a mode selector.
* **`m = page0x1B@0x12` remains the branch-mode-dependent value**
  (`2000/16000/16000/16000/40000/40000/40000` for
  default/`0x05`/`0x06`/`0x08`/`0x10`/`0x15`/`0x20`). It is written only
  by the branch table and the reset default (`40000.0`) and its only
  decoded reader in both DM builds is the limit helper (`0x934E5` V120;
  `0x92C5F` V112). Its numeric scale is consistent with watts and a
  mode-dependent power headroom/limit, but no symbol/label proves the
  physical parameter name.

Thus this difference is not a manufacturer mode setting; it is an
unconditional code-semantic difference between V120 and V112 on the same
runtime descriptor table, while `m` (and other mode fields) remain common
to both builds.

#### 9.12.3 Offline numerical quantification (arithmetic model)

The following small simulation uses only the decoded constants and
formulas (units are the numeric units of the `page0x1B` descriptor table;
they are not independently proven to be watts). With the corrected runtime
`d = 20000.0010` (`cap = 1.100110054*d = 22002.202` at `Vnom = 230 V`), let
`L_signed(p) = min(cap, max(m - (p1+p2+p3),0))` and
`L_abs(p) = min(cap, max(m - (|p1|+|p2|+|p3|),0))`.

| mode, `m` | `P2` phase vector `(p1,p2,p3)` | signed sum | abs sum | V120 `L_signed` | V112 `L_abs` | reduction |
|---|---:|---:|---:|---:|---:|---:|
| default, `m=2000` | `(-500,-500,-500)` | `-1500` | `1500` | `3500.000` | `500.000` | `3000.000` |
| default, `m=2000` | `(-1000,-1000,-1000)` | `-3000` | `3000` | `5000.000` | `0.000` | `5000.000` |
| default, `m=2000` | `(1600,-300,-200)` | `1100` | `2100` | `900.000` | `0.000` | `900.000` |
| default, `m=2000` | `(60,-25,-15)` | `20` | `100` | `1980.000` | `1900.000` | `80.000` |
| default, `m=2000` | `(800,800,800)` | `2400` | `2400` | `0` | `0` | `0` |
| `0x05`, `m=16000` | `(9000,-500,-500)` | `8000` | `10000` | `8000.000` | `6000.000` | `2000.000` |
| `0x05`, `m=16000` | `(12000,-3000,-2000)` | `7000` | `17000` | `9000.000` | `0.000` | `9000.000` |
| `0x05`, `m=16000` | `(15000,-500,-500)` | `14000` | `16000` | `2000.000` | `0.000` | `2000.000` |
| `0x20`, `m=40000` | `(10000,5000,5000)` | `20000` | `20000` | `20000.000` | `20000.000` | `0` |
| `0x20`, `m=40000` | `(-20000,-5000,-5000)` | `-30000` | `30000` | `22002.202` (cap) | `10000.000` | `12002.202` |
| `0x20`, `m=40000` | `(25000,-5000,-5000)` | `15000` | `35000` | `22002.202` (cap) | `5000.000` | `17002.202` |

In the unsaturated regime, the raw headroom reduction is
`sum(|pi|) - |sum(pi)| = 2 * sum(max(-pi,0))`; the table shows how the
`min(1.100110054*d, ...)` cap and `max(0, ...)` floor convert that into
actual returned-limit changes. Note that for modes with `m <= 16000` the
cap is never reached (`m - S <= m < cap`), while for the `m=40000` modes
the cap can bind when the signed headroom exceeds `22002.202`. For the frame field in §9.12.2, a V120
average `p=-300` with zero `page0x25A` correction produces
`max(0,-300)=0`; V112 produces `max(0,|p|=300)=300`, and after ×0.1 and
integer conversion the frame field differs by `+30` raw counts (telemetry
scaling is separate and unchanged at this step).

The frequency path difference from §9.11.2 can also be quantified in
sample-index units without asserting a hardware rate. For the V120
double EMA with `alpha = 0x3BF3CB3E = 0.00743999984`, a unit step in
`A06C` gives:
* filtered output at `n=1, 10, 50, 100, 269, 500` samples:
  `5.54e-5, 2.91e-3, 0.0555, 0.1735, 0.5974, 0.8872`;
* 63.2% of the step at `n=287`, 90% at `n=521`, 95% at `n=635`.
V112 has no such filter and copies the unfiltered average directly into
both `page0x15@0x36` and `page0x15@0x38`; the V120 difference reaches the
protection/state path (not the direct PWM carrier), as detailed in
§9.11.2.

#### 9.12.4 PCC/inverter telemetry routing clarification and scope limits

A useful routing clarification emerged while tracing the active-power
consumers (without changing the CHINT conclusion):

* In V120 ARM, the **DM type-2** frame supplies the inverter-side
  telemetry fields already mapped in §9.11.1 (`0x0484`, `0x0485`,
  `0x0486`, `0x048D/8E/8F`, …).
* The **DS type-1** frame is not only the half-bus source. Its later frame
  fields at offsets `0x4E/4F`, `0x50/51`, `0x52/53` are parsed as signed
  16-bit values into `P+0x26`, `P+0x3C`, `P+0x52` — i.e. ARM telemetry
  registers `0x0493`, `0x049E`, `0x04A9`, the **PCC active-power phase
  registers** — and their signed sum is written to `P+0x10` = `0x0488`
  PCC active-power total (`0x267B6–0x26810`). The V120 DS type-1 builder
  sources those three fields from `page0x45A[0x34/0x36/0x38]`
  (`0x86C62–0x86CA6`, ×0.1 then `f32toi16`), and the V112 DS builder
  retains the same source addresses (`0x86C5E–0x86CA6`). The upstream
  physical origin of `page0x45A` was not proven; it may be a shared or
  received calculation and must not be labelled CHINT without further
  tracing.
* The V120/V112 DS source changes at frame `0x44–0x4B` (e.g. V120
  `page0x3E5[0x1E]` vs V112 `page0x3E4[0x28]` at offset `0x44`) feed
  the separate ARM structure at `0x200179EC+0x26/+0x04/+0x00/+0x10`
  (`0x26754–0x26794`), **not** the telemetry PCC power registers above
  and not `S` (`0x04000340`); their physical meaning remains unresolved.
* `page0x25A` correction floats are updated from the memory-mapped
  peripheral block `0x48000/0x48120/0x48128/0x48130/0x48134` via
  `0x893E1`/`0x920D8` in V120; V112 uses the same `page0x25A` correction
  terms in its relocated measurement path (`0x942A4/A9/AE/B3/B8/BD`
  equivalents). Neither the peripheral identity nor any CHINT link is
  proven by this trace.
* The V120/V112 **mode descriptor** fields (`page0x1B@0x0A`, `@0x12`,
  `1B/V112` and `page0x7` ratios) are unchanged and are consumed both by
  this limit helper and by the grid-side reference/thermal/overload
  functions. The `absf32` difference changes how the same mode values
  act on negative/mixed-sign `P2` measurements; no new static path from
  the user-facing `0x1060` PCC Meter Control setting to this DM code was
  found.
* No verified static path was found from the DM `absf32`/`P2` difference
  to the DS battery-charging current/power command. Any effect on battery
  charging would have to pass through the grid-side reference/limit
  cascade; that dynamic coupling is unproven and remains subject to the
  independent energy-balance requirement.

**Evidence classification for §9.12.**

* **Verified static:** `0x98FB8` state machine and calibration/offset
  addresses; `A058`/`A06E` group scaling and their RMS/product roles;
  CLA task 5 equations for `P1`, `P2` and `A164`; V120 signed versus V112
  per-phase `absf32` at `0x89232–0x89242` vs `0x89C92–0x89CA8` (including
  operation on the window sum before scaling); all listed downstream
  consumer addresses in both DM builds; exact V120/V112 limit helper
  formula and call/negation/clamp sites; V120/V112 equal `page1B` mode
  inputs and equal `0.059` P1 low-pass coefficient; V120/V112 frequency
  filter difference and step-response arithmetic; V120 DS→ARM type-1 PCC
  active-power routing and DS builder source addresses; V120/V112 DS
  `page0x45A` source equality; `page0x25A` peripheral write path; V112
  ARM telemetry-base relocation (`0x04002DF8` vs V120 `0x040016E8`).
* **Probable inference:** `P1_i` is the inverter-side active power
  reported in `0x0485`/per-phase `0x048F/049A/04A5`; `P2_i` is a second
  three-phase active-power measurement (most plausibly grid/PCC/load-side,
  but the exact measurement point is not symbol-proven); `page0x17[0x24]`
  is total reactive/filter compensation; the limit helper output bounds a
  negative-direction grid-side power/current reference.
* **Unproven / not established:** exact physical sensor/net names for
  `A052/A058/A06E` groups and the two auxiliary groups; identity of the
  `0x48000` peripheral / `page0x25A` correction source and any CHINT
  relationship; physical meaning of the ARM `0x04001760` and
  `0x200179EC` structures; upstream origin of DS `page0x45A`; whether the
  V112 `absf32` sign loss causes or materially contributes to Labor's
  observed sustained-charging residual; absolute hardware timing of the
  CLA/task cadence; and any menu/Modbus mapping to the changed path.

#### 9.12.5 Follow-up 1 — exact physical boundary of the `P2` phase products

The static boundary can be stated more precisely, but the board-level net
name cannot:

* Both active-power product sets are computed from **internal converter ADC
  samples**, not from an external Modbus/CHINT register. `0x99953` produces
  the `P1` inputs from ADC result registers (`0xB00/0xB20/0xB60` group
  result 0 for `A052/A054/A056`; result 4 for `A046/A048/A04A`; result 1
  feeds the Clarke/PLL `A040/A042/A044` group). The separate `0x98FB8`
  four-state routine produces the `P2` inputs `A058/A05A/A05C` (voltage)
  and `A06E/A070/A072` (current) by subtracting `0x800` from its selected
  ADC result words, applying the separate calibration/offset groups
  `page0x3B2[0x18/1A/1C, 0x2E/30/32]` and
  `page0x13[0x18/1A/1C, 0x2E/30/32]`, and writing them into the CPU RMS
  fields `page0x16[0x1E/20/22]` and `page0x16[0x2A/2C/2E]`. Those fields
  are then multiplied in CLA task 5 as
  `P2_i = A06E_i * A058_i` (per phase, window-averaged).
* `P1` and `P2` are therefore **two distinct three-phase voltage/current
  measurement acquisition sets inside the DM image**, with distinct ADC
  result channels, calibration tables and offsets. This rules out a
  CHINT/external-register origin for the raw `P2` products themselves.
  The `P1` outputs are the values that map to inverter-side telemetry
  (`0x0485` and per-phase `0x048F/049A/04A5`), so `P2` is most plausibly a
  second AC-side sensing set (e.g., grid/relay or filter/AC-terminal
  side), but the stripped image contains no symbol, schematic net name or
  ADC pinout binding. Exact board sensor location remains **UNPROVEN**;
  terms such as "grid side", "PCC CT" or "filter capacitor side" must not
  be treated as established for `A058/A06E`.

#### 9.12.6 Follow-up 2 — identities, units and sources of `m` and `d`

* **`m = page0x1B@0x12`**: a branch-table float written by the mode
  function (`0x886D4/0x88736/0x88775/0x887B0/0x88801/0x8885F/0x888B2`
  V120; equivalent stores in V112 `0x8875B–0x88937`) with values
  `default=2000`, `0x05/0x06/0x08=16000`, `0x10/0x15/0x20=40000`;
  reset routine writes `40000.0` (`0x8E54B` V120, `0x8DE07` V112). It is
  read only by the limit helper (`0x934E5` V120; `0x92C5F` V112). Its
  numerical scale matches W-class power values, but no symbol proves the
  manufacturer label/unit. It is best described as the **mode-selected
  headroom/limit parameter in the same numerical power units as the
  `page0x17` products**.
* **`d = page0x1B@0x0A`**: after branch writes, common post-processing
  overwrites it (`0x889F4/0x889F7/0x889FD` V120; `0x88A5F–0x88A68` V112)
  to `0.9 * 96.6183624 * Vnom * (@0x10 branch ratio)`. The branch ratio is
  `1.0` for all mode rows, so at `Vnom=230.0 V` the helper sees
  **`d = 20000.0010` in every mode** (reset default `20000.0`). Its
  physical interpretation is a nominal AC power ceiling (`~20 kW` at
  230 V, `1.100110054*d = 22002.202`), not the branch `P` descriptor
  table values; the branch `P` values affect other mode fields (rated
  current/derating) instead. This corrects the earlier draft statement
  that `d` followed the branch mode table.
* Both values are shared between V120005 and V112351 (same branch table
  and post-processing); the version difference is not caused by `m`/`d`
  values themselves.

#### 9.12.7 Follow-up 3 — full downstream chain and non-path to battery/DC-bus regulation

Verified static chain from the helper to the three-phase gate commands
(V120 addresses shown; V112 has the relocated equivalents):

1. `0x934D7` returns `L` (`r0h`), stored to `xar3` and negated at
   `0x8A1E2`. In `0x8A0F7`, `-L` enters the maximum/lower-bound
   arithmetic that produces `page0x1C@0x14` (one side) and
   `page0x1C@0x16` (other side; `-L` participates in the `0x16` lower
   bound). `page0x1C@0x14/@0x16` have **no other readers** in the DM image
   except the power-to-current conversion function (`0x8E11D` V120;
   `0x8DAAD` V112).
2. `0x8E11D` (`0x8DAAD` V112) computes
   `I_bound = (sqrt(2)/3) * P_bound / V_denom` with
   `0x3EF15B57 = 0.471399993 = sqrt(2)/3`. `V_denom` is
   `max(phase voltages)` if `page0x18@0x39` bit 8 is set, else their
   average (`0x3EAAAAAB = 1/3`), then floored at `50.0 V`. Conversion is
   bypassed (`I_bound = 0`) when `page0x1D@0x30 == 0` and
   `page0xB@0x04 < 50.0`. It writes V120 `page0x7@0x2A` (upper) and
   `@0x2C` (lower, containing `-L`); V112 writes the relocated
   `@0x2C/@0x2E` (`0x8DB78/0x8DB7E`). State/flag clamps using
   `page0x18@0x11 == 2`, `page0x15@0x00` (DC-bus voltage) versus
   `page0x6@0x2A`, `page0x1B@0x06` and `page0x18@0x39` bit 15 refine the
   lower bound.
3. `0x98E57–0x98E75` add a common offset `r3` and clamp
   `page0x7@0x22` and `@0x24` between `page0x7@0x2C + r3` and
   `page0x7@0x2A + r3`. These are the active current-command references;
   the lower bound derived from `-L` is one of their clamp limits.
4. In `page0x18@0x11 == 2` (`0x98E67–0x98E77`), `0x98E79–0x98F84`
   runs the current-control update and writes `page0x7@0x28`, `@0x2E`,
   `@0x30` (and updates `@0x22/@0x24`). In every other state the routine
   branches to `0x98F88` and zeroes these state/current fields. The
   `0x984C3/0x984CF/0x984D7` block then clamps `page0x7@0x28/@0x2E`
   against `±page0x7@0x22`.
5. Within the function at `0x98004–0x989D1`, the clamped `page0x7`
   references feed `page0xD` current-control states (`0x984F0–0x98538`),
   then `0x987DA/0x987F2/0x98809` compute three-phase commands
   `page0xE@0x08/0x0A/0x0C`; `0x98818–0x989C5` add common-mode/zero-
   sequence terms, clamp to ±1500 and write ePWM6–11 compare register
   blocks (`0x4500/0x4600`, `0x4700/0x4800`, `0x4900/0x4A00`, offsets
   `0x6B/0x6D`) with sign-selected upper/lower pairs.
6. **Additional parallel consumers of `P2` (partly unresolved):** the
   signed/absolute `page0x17@0x1C/1E/20` fields also feed (a) the 500-
   sample averaging/telemetry builder (`0x8BB44/0x8BB5A/0x8BB6E`, then
   `0x8D0DE`/frame fields) and (b) `0x8930D` → `0x90663`/`0x89952`
   corrected-power fields `page0x17@0x26/28/2A/2C`, which are consumed by
   `0x8ADF2` and other power-control/status code (and V112’s relocated
   equivalents, e.g. `0x8B44D`/`0x8C1CC`/`0x92652`). Those fields also
   reach `page0x1C@0x18/0x1A/0x1C` and telemetry/frame bytes. The exact
   physical meaning of these corrected-power terms is not proven; they
   are a second possible route by which the V112 `absf32` difference can
   perturb grid-side control, not only the `L` clamp.
7. **Battery charging and DC-bus regulation:** no direct static path was
   found from `page0x1C@0x14/@0x16` or `page0x7@0x2A/2C` into the DS
   image’s battery DC/DC command path. The DS is a separate C28x firmware
   image with its own control/ADC/PWM program; no DM-write of the limit
   into a DS address or into a verified battery-charge frame field was
   found. `page0x15@0x00` (total DC-bus voltage) is an **input** to the
   DM grid-control/conversion logic (e.g., `0x8E171`, plus the DC-bus
   derating path in §9.11.3), but no path from the DM `P2` limit back into
   the DC-bus setpoint, battery-charge current command, or DS `0x06C5`
   source was found. Any effect on battery charging would therefore be an
   indirect physical/closed-loop AC-power perturbation (grid current
   limit → AC power balance → DC-bus voltage → DS/battery controller),
   which is **UNPROVEN**, not a static firmware command path.

#### 9.12.8 Follow-ups 4 & 5 — activation conditions and manufacturer-setting influence

Verified call/branch conditions in V120 (V112 equivalent structure
relocated):

* `0x8A0F7` is called unconditionally in the main control-state pass
  (`0x8F086` → `lcr 0x8A0F7`; V112 `0x8ED16` → `0x896C8`), immediately
  followed by `0x8E11D` (`0x8DAAD` counterpart). The helper `0x934D7` is
  called unconditionally inside `0x8A0F7` at `0x8A1B8`.
* However, its effective output is used only through downstream gates:
  * `0x8E11D` conversion requires
    `(page0x1D@0x30 != 0) OR (page0xB@0x04 >= 50.0)`; otherwise the
    current bound is zero.
  * The normal current-control update in `0x98DF0` runs only when
    `page0x18@0x11 == 2`; all other states take the zero/reset branch at
    `0x98F88`. In the state machine, value `2` is the normal
    grid-connected operating state (historical aligned state code `2` in
    all 369 contexts); value `3` is the EPS/off-grid path. `page0x18@0x11`
    is written at state transitions (`0x8CF78`, `0x8EE92` for 2;
    `0x8EF1F`/`0x8EFE7` for 3; etc.).
  * Several exact flag branches also alter the limit/current path:
    `page0x18@0x39` bit 8 selects max-versus-average phase voltage in
    `0x8E11D`; bit 15 changes the sign/switching clamp and gates the
    `0x9133A` frequency scaling of `page0x1C@0x16`; `page0x1D@0x24`
    counters are tested at `>=100`, `>=300`, `>=400`, `>=500` in the
    associated control/modulation functions; `page0x18@0x38` bit 5
    enables optional modulation terms in `0x98004`/related paths. The
    semantic names of these flags/counters are not symbol-proven.
* **Manufacturer/mode-setting influence:** `m` is selected only by the
  incoming mode byte `page0x19@0x03` (loaded from frame byte at
  `0x881A6` V120 / `0x87836` V112); the branch values in §9.12.6 span all
  seven descriptor rows. `Vnom`/`Fnom` are runtime configuration-table
  values (`page0x24F@0x18`/`page0x250@0x00`; defaults 230/50 V/Hz) and
  `Vnom` scales `d` in the post-processing. V120’s
  `page0x19@0x0B` bit 0 affects other mode outputs (rated-current scaling
  and `0x0E/0x0C` ratio) but does **not** alter the helper formula or the
  `absf32` location; V112 always uses the `1.112` path there (§9.11.3).
  No verified static path connects the user-facing `0x1060`/PCC Meter
  Control or other menu register to `page0x19@0x03`, `page0x1B@0x12`, or
  the `P2` scaling path. Exact menu/grid-code/model mapping of the mode
  byte and flags remains unproven.

#### 9.12.9 Follow-up 6 — historical ARI/Labor replay: what is and is not reconstructable

A replay of the internal helper **cannot be made from the existing
historical telemetry alone without inventing inputs**. The available and
missing inputs are:

| Input needed by the V120/V112 difference | Historical availability | Status |
|---|---|---|
| Per-phase internal `P2_i` (`page0x17@0x1C/1E/20` V120; `[0x1A/1C/1E]` V112) | Not exposed in the reviewed Modbus telemetry; historical PCC frames come from DS `page0x45A`, and inverter frames are `P1`/DS-derived | **Unavailable** (must not substitute reported PCC phase words as if they were internal `P2_i`) |
| Runtime mode byte `page0x19@0x03` / selected `m` / `Vnom`, flags `page0x18@0x39` bits 8/15, `page0x1D@0x30/@0x24` | Not present in retained essential telemetry or historical internal snapshots | **Unavailable** (model identities are HYD 10K V120005 vs HYD 8K V112351; mapping to branch code is only a hypothesis) |
| State `page0x18@0x11` | Historical aligned operating state code was `2` in all 369 aligned contexts | Available as telemetry state code; mapping to DM byte is strongly inferred, not symbol-proven |
| Voltage/current RMS phase inputs and DC-bus context | Available in prior means/snapshots; not synchronized to the fast DM loop | Partially available, low-rate |
| Limit output `L`, `page0x1C` bounds, `page0x7` current commands, PWM states | Not exposed in telemetry | **Unavailable** |
| Historical energy/AC/DC observations | Existing reports: ARI PV-supported charging windows; Labor sustained zero-PV windows with reported PCC ~0 W, inverter −4.6/−6.7 W, battery +31.7/+33.4 W mean and ~6.8–8.2 A PCC current; independent energy-balance residual +626 Wh/+24.1 W | Available for boundary/constraint checks, not for direct `P2` replay |

Conditional arithmetic replay (explicitly conditional, not a measurement
claim): at `Vnom=230 V`, `d=20000.001`, `cap=22002.202`. If the mode bytes
corresponded to the ARI/Labor model ratings (`0x10` ARI with `m=40000`;
`0x08` Labor with `m=16000`), zero-headroom limits would convert to
`I_bound=45.1 A` peak (ARI, capped) and `32.8 A` peak (Labor). Even
allowing for the RMS-versus-peak ambiguity of the historical `~6.8 A`
PCC current (`~9.6 A` peak), a limit would fall to that current level only
if the per-phase sum magnitude reached roughly `11–13k` power units for
Labor (well over an order of magnitude above a 30–50 W residual), or
roughly `17998` units before the `20 kW` cap is undercut for ARI. A
±50 W per-phase `P2` excursion (even with sign loss) changes `L` by at
most ~200 units, corresponding to ~0.4 A at the 32.8 A bound—far from
active in the low-power sustained windows. If instead the runtime mode
were the `default m=2000` row, the bound would be ~4.1 A and could engage
near 6.8 A; therefore the missing runtime mode byte is decisive. The
historical ~6.8 A PCC current is
stored at a PCC boundary that cannot be equated to the internal `P2`
sensor set; no replay can determine whether `P2_i` had large negative
phase components. The independent energy balance remains unchanged: the
+626 Wh (+24.1 W; +700 Wh/+27 W V×I) sustained-window residual and
Labor’s 30–45 W strong-window charging are not supplied by any firmware
limit calculation and still require independent calibrated AC/DC
measurement.

#### 9.12.10 Follow-up 7 — causal assessment and falsification evidence

* **What is established:** V112351 converts each window-averaged `P2`
  phase product to its absolute value before scaling; V120005 keeps the
  signed value. The same limit helper and mode table consume these fields,
  and the limit result can propagate to the grid-side current command and
  ePWM6–11 compare path. The difference is real and reproducible from the
  binaries.
* **What remains unproven:** that this difference actually controls
  `page0x7`/PWM in the historical ARI/Labor operating points, that it
  changes battery charging or DC-bus regulation, or that it causes the
  observed sustained-charging residual/anomaly. The low-power historical
  windows, high `m` values under the plausible 8K/10K modes, and the
  absence of a direct DM→DS/battery command path make the simple
  limit-clamp mechanism unlikely to explain a 24–27 W average / 626 Wh
  energy residual without additional measured evidence. The independent
  energy-balance constraint therefore remains intact; no energy is created
  by the sign change.
* **Falsification evidence (read-only/measurement only; no writes or
  firmware changes):**
  1. Read the actual runtime mode byte/model configuration (or infer it
     from read-only model/register data) and show `m` and `L` for ARI and
     Labor. If `|S| << m` and the `L`-derived current bound stays far
     above observed grid current during all sustained windows, the
     direct limit-clamp explanation is falsified for those windows.
  2. Obtain internal per-phase `P2_i` or an independent calibrated
     phase-active-power measurement at the actual second sensing boundary.
     If all phase averages are non-negative (or `sum(|P_i|) ==
     |sum(P_i)|`) in the relevant windows, the V112/V120 `absf32`
     difference is inactive at that point.
  3. If a read-only experiment/snapshot shows `page0x7` current commands
     and PWM compare values are not at the `-L` lower bound during the
     Labor sustained windows, the limit-clamp path is falsified as the
     mechanism (even if the corrected-power path still differs).
  4. Independent synchronized calibrated 3-phase AC plus calibrated DC
     battery measurement during a naturally occurring Labor sustained
     zero-PV charging window: if physical DC charging matches measured AC
     import and internal telemetry, the residual is measurement/accounting
     rather than a firmware control limit; if physical charging is real
     without measured AC import, a hidden AC/DC source or sensor error
     must be found, and the sign-loss limit path alone is insufficient.
  5. Compare the signed vs absolute helper output on the same captured
     mode/state/P2 inputs (offline arithmetic): if both produce the same
     `page0x7` clamp/PWM outcome because the clamp is inactive, the
     difference cannot cause the observed control change. If they ask for
     a firmware change, that is outside this read-only investigation.
  6. A read-only cross-check of V120005 and V112351 behavior at identical
     synthetic/measured `P2` inputs where one phase is negative, while
     monitoring only externally accessible/PWM-observable behavior, would
     test sufficiency; without internal `P2`/PWM observability, only
     falsification of the boundary conditions (items 1–4) is possible.

**Updated evidence classification for §9.12 follow-up.**

* **Verified static:** ADC result/calibration channel separation between
  `P1` and `P2` internal acquisition sets; `P2` products are internal ADC
  products, not external meter registers; exact `m`/`d` writes, reset
  values, post-processing overwrite of `d`, and `d(Vnom)` formula;
  V120/V112 limit helper and mode-table equality; verified
  `L → page0x1C@0x14/0x16 → 0x8E11D → page0x7@0x2A/2C → 0x98E57–0x98E75
  → 0x98E79–0x98F84 → 0x984C3–0x984D7 → 0x987DA–0x989C5 → ePWM6–11`
  chain (with V112 relocated offsets); state-2/flag/voltage gating;
  absence of a direct DM→DS/battery command write; additional corrected-
  power consumer addresses (`0x90663/0x89952`, `0x8ADF2`, etc.).
* **Probable inference:** `P2` is a second internal AC-side sensing set
  (most plausibly grid/relay-side or filter/AC-terminal side, not
  CHINT); `m` is a mode-dependent W-class power headroom/limit; `d` is a
  nominal AC power ceiling (~20 kW at 230 V); the `sqrt(2)/3*P/V`
  conversion produces peak phase-current bounds; historical state code 2
  corresponds to the `page0x18@0x11==2` grid-connected branch.
* **Unproven / not established:** exact board net/pin identity and
  physical boundary of `A058/A06E`; physical manufacturer names for
  `m`/`d`/flags; whether the `P2` sign difference ever activates the
  `L` clamp or corrected-power route in historical ARI/Labor operation;
  runtime mode bytes and internal `P2_i`/PWM states for historical
  windows; a causal/energy explanation of the sustained-charging residual;
  any direct battery/DC-bus setpoint or DS command effect.

### 9.13 CAN-A reconstitution, message objects and corrected-power consumers (2026-12-21)

Method: continued strictly read-only static decoding of the same official
V120005 and V112351 `ESHV_DM.bin`, `ESHV_DS.bin` and `ESHV_ARM.bin`
archives, combined with the official TI F2837x TRM SPRUHM8K (Chapter 22,
Controller Area Network). No device or CAN bus was contacted; no CAN frame
was transmitted; no firmware, register, configuration, service, gateway,
Viewer or repository operational setting was changed. C28x/CLA addresses are
16-bit word addresses in the flash-mapped image. No symbol table, schematic
net name, board pin binding or external node identity is available. The
peripheral-identity question left open in §9.12.4 is resolved below; the
identity of the external communicating node(s) remains **UNPROVEN**.

#### 9.13.1 Peripheral identity, initialization and message-object configuration

The TI F2837x memory map (SPRUHM8K Table 22-7 and Table 22-8) places CAN-A
at base `0x48000` (CAN registers `0x48000–0x481FF`) and CAN-B at `0x4A000`.
All direct CAN peripheral references in both DM images target the CAN-A
register block and its IF1/IF2 interface registers:

| CAN-A offset | TI register | V120 DM direct references |
|---:|---|---|
| `0x000` | `CAN_CTL` | `0x93927` init; `0x90750`/`0x90F78` ABO/enable |
| `0x040` | `CAN_RAM_INIT` | `0x9392C–0x93932` |
| `0x080` | `CAN_ABOTR` | `0x90761–0x9076B`, `0x90F8A–0x90F94` |
| `0x100–0x114` | `IF1 CMD/MSK/ARB/MCTL/DATA/DATB` | `0x8E469` config writer; `0x922C8` transmit writer |
| `0x120–0x134` | `IF2 CMD/MSK/ARB/MCTL/DATA/DATB` | `0x920D8` receive reader |

The V112351 DM image has the same CAN-A base/offsets with relocated code
addresses (`0x9308F` init, `0x8E3E7` config writer, `0x91B1A` transmit
writer, `0x918AB` receive reader; both builds use the same byte order and
IF1/IF2 register layout). Neither `V120_DS.bin` nor `V112_DS.bin` contains a
reference to the CAN-A or CAN-B register block; the CAN-A implementation is
present in the DM image only according to this static scan. This does not
prove the absence of a different serial/parallel link in the DS image.

TI SPRUHM8K §22.3.1 and §22.8 specify the initialization sequence and
§22.9/§22.10.6 specify transmit/receive object setup and acceptance filtering;
§22.12 and §22.15.2.22–.40 define the IFx command, mask, arbitration and
control registers. The verified firmware sequences are consistent with
those definitions:

* **Controller initialization (V120 `0x93927`; V112 `0x9308F`):** the
  routine ORs `CAN_CTL` with `0x1401` (matching the TI reset/INIT state
  bits), writes `CAN_RAM_INIT = 0x1A`, polls the low six bits at `0x40`
  until `0x25`, sets the software-reset bit (`0x8000` in `CAN_CTL`), sets
  the CCE bit (`0x40`), then returns to the caller. The callers write
  `CAN_ABOTR = 0x124F80`, set `CAN_CTL` bit `0x200` (ABO enable), call the
  bit-timing helper (`0x9299F` V120 / `0x9218E` V112 with parameters
  `0x7A120`, `0x14` and the CAN base pointer), configure the message
  objects, and finally clear `CAN_CTL` bits `0x42` (Init/CCE). The helper
  computes bit-timing register fields; the exact baud rate is not asserted
  here because the peripheral clock divider is not symbol-proven.
* **Generic IF1 mailbox writer (V120 `0x8E469`; V112 `0x8E3E7`):** waits for
  IF1CMD busy (`bit15`) to clear, writes IF1MSK, IF1ARB, IF1MCTL and
  IF1CMD, and uses the selected mailbox number in IF1CMD bits 7:0. For
  normal extended TX objects it sets IF1ARB `MsgVal=1`, `Xtd=1`, `Dir=1`
  and the 29-bit identifier; for RX it sets `Dir=0`, enables `UMask`, EoB
  and DLC=8. For masked receive objects the mask becomes **`0xC000000F`**
  (TI fields `MXtd=1`, `MDir=1`, `Msk[3:0]=0xF`): the extended/standard
  type, direction and low identifier nibble must match, while the remaining
  identifier bits are “don't care” (SPRUHM8K Table 22-5/22-32/22-33). For
  standard identifiers the TI requirement that ID and mask occupy
  `ID[28:18]`/`Msk[28:18]` is honored by the shifted-standard branch at
  V120 `0x8E49F–0x8E4B6` (V112 `0x8E415–0x8E42A`).
* **Message-object map (verified static):**

| Build / path | TX mailboxes | RX mailboxes | Identifier mode and filter |
|---|---|---|---|
| V120 startup `0x90750` (from `0x91675`) | 1–16, IDs 0–15 | 17–32, IDs 0–15 | Extended; RX mask `0xC000000F`; DLC 8, EoB; then mailbox 31 is re-written as **standard ID 15** with standard-aligned low-nibble mask (`0x8E49F` path) |
| V120 alternate `0x90F78` (from `0x8CBFD`, when `page0x5@0x0E==0`) | 1–16, IDs 16–31 | 17–32, IDs 16–31 | Extended; same mask/DLC/EoB |
| V112 startup `0x907F3` (from `0x90E93`) | 1–16, standard IDs 16–31 | 17–32, standard IDs 16–31 | Standard (`Xtd=0`); RX mask aligned to `ID[28:18]` |
| V112 alternate `0x90856` (from `0x8C713`, same `page0x5@0x0E==0` gate) | 1–16, extended IDs 16–31 | 17–32, extended IDs 16–31 | Extended; same mask/DLC/EoB |

The TI CAN register header format explains why the normal receive filter
accepts groups of node messages even though the whole identifier is not
fixed: the mask `0xC000000F` enforces frame type/direction and only the low
identifier nibble. In the V120 node protocol that nibble is the node slot;
the upper identifier word carries the message type. The mailbox-31
reconfiguration is a deliberate exception to the 16-node extended map and
must not be interpreted as proof of a particular external standard-ID
device. The static code does not prove who is on the other side of CAN-A or
which physical pins/transceiver are used.

#### 9.13.2 V120 CAN message objects, identifiers and payload decode

Although the map is expressed in mailbox/ID form, the actual application
protocol is encoded in the 29-bit identifier and the 8-byte payload rather
than in standard CANopen/J1939 semantics. V120 uses two transmit schedulers
and two receive parsers, both gated by page `0x25A` control state:

* **V120 node scheduler `0x8CFAA` (called from `0x94101` with
  `page0x259@0x04 != 0`):** cycles message types `0x30`, `0x31`, `0x32`,
  `0x33` using `page0x259@0x03`; sends from mailbox `1 + node` where
  `node = page0x25A@0x02 & 0x0F`; constructs the identifier so the message
  type occupies the upper identifier field and the node occupies the low
  nibble. The payload byte sources are:

| Type | Static payload sources in V120 (`0x8CFAA`) |
|---:|---|
| `0x30` | If `page0x1FC@0x00` bit 1 is clear: two 16-bit values from `0.1 * page0x18@0x0A` and `0.1 * page0x18@0x0C`, followed by the two bytes `page0x25A@0x0A/0x0B`. If the flag is set and mode==2: a 32-bit value from `page0x17@0x22` (total P1) followed by the same two page-`0x25A@0x0A/0x0B` bytes. |
| `0x31` | Three signed 16-bit values from the filtered P1 phase fields `page0x18@0x02/0x04/0x06`, followed by the constant tail bytes `00 02`. |
| `0x32` | Two 32-bit words read from `page0x25B@0x00` and `page0x25B@0x02`. |
| `0x33` | Three signed 16-bit values from the signed per-phase P2 fields `page0x17@0x1C/0x1E/0x20`, followed by `00 02`. |

* **V120 global/broadcast scheduler `0x8AFE6` (called from `0x94103`):**
  gated by `page0x25A@0x03==1`; emits from mailbox 16 to node nibble `0xF`
  with cycling payload types `0x10` and `0x11..0x15` (`page0x259@0x02`).
  Static payload sources:

| Type | Static payload sources in V120 (`0x8AFE6`) |
|---:|---|
| `0x10` | `page0x259@0x0A` (loaded from `page0x25A@0x14` when conditions allow), `0.1 * page0x1C@0x1A`, and status bytes assembled from `page0x18@0x39`/bit fields and `page0x262@0x09`. |
| `0x11` | Three signed 16-bit values from `page0x25B@0x04/0x06/0x08`, followed by constant `00 02`. |
| `0x12` | Eight one-byte values derived from `page0x25A@0x2A,0x2C,0x2E,0x30,0x32,0x34,0x36,0x38` (each float scaled by 100 then narrowed with `f32toui16`). |
| `0x13` | Two one-byte values from `page0x25A@0x10` and `@0x12` (×100 narrowed/high-byte as coded), with remaining bytes zero. |
| `0x14` | Two one-byte values from `page0x25A@0x0E` and `@0x0C` (×100 narrowed), remaining bytes zero. |
| `0x15` | A 32-bit value from `page0x1C@0x1E`, byte fields from `page0x25A@0x06/0x07`, and constant tail bytes `00 02`. |

* **V120 node receive parser `0x893E1` (called from `0x940F8`):** reads
  mailboxes `0x11..0x1A` (17–26, ten node slots) through `0x920D8`; each
  read waits on IF2CMD busy, checks IF2MCTL bit 15 (`NewDat`, TI Table
  22-40), copies the eight data bytes and masks the 29-bit arbitration
  identifier. It tests the identifier message-type field against `0x30`,
  `0x31`, `0x32` and `0x33` and keeps a per-mailbox timeout/record table
  at `0x10140` with stride `0x1A` (20-retry timeout, 10 retries/age).
  With `page0x25A@0x03==1` (and `page0x1FC@0x00` bit 1 for some branches),
  it sums per-node payload fields into the page-`0x25A` correction fields:

| Received type | Payload interpretation (all multi-byte fields are reconstructed from the eight CAN bytes in the code’s big-endian pair order) | Destination (summed over 10 node mailboxes) |
|---:|---|---|
| `0x30` | Bytes 0–3: signed 32-bit → float; bytes 4–5: unsigned 16-bit → float; bytes 6–7: signed 16-bit → float | `page0x25A@0x18`, `@0x10`, `@0x12` |
| `0x31` | Three signed 16-bit values from bytes 0–1, 2–3, 4–5; byte 7 != 2 sets `page0x40C@0x23` bit 14 | `page0x25A@0x1A`, `@0x1C`, `@0x1E` |
| `0x33` | Three signed 16-bit values from bytes 0–1, 2–3, 4–5 | `page0x25A@0x20`, `@0x22`, `@0x24` |
| `0x32` | Two 32-bit fields bytes 0–3 and 4–7 stored per node | Per-node table `0x10140 + node*0x1A + 0x16/+0x18`; not summed into page `0x25A` |

It also writes `page0x25A@0x04` (accepted/active node count, with a
fallback value when the CAN feature flag is absent) and `@0x05` (counter),
and resets inactive node records. The ten slot indices are mailbox-derived,
not parsed from the node field; the node nibble in the identifier is used
by hardware acceptance filtering. This resolves the earlier ambiguity about
how up to ten nodes share only four message types: message type and node
slot use separate identifier fields, with the hardware mask matching only
the node nibble.

* **V120 broadcast/status parser `0x8C7EB` (called from `0x940FA`):** reads
  mailbox 31 and then mailbox 32. It examines the payload only when the
  mailbox-32 read returns new data; the mailbox-31 read is nevertheless
  performed every cycle (clearing/observing its `NewDat` state via the IF2
  command), so the mailbox-31 standard-ID exception is an observed/cleared
  object rather than a parsed standard-ID data path in this routine.
  For mailbox 32 it tests identifier type `0x10..0x15`, gated by
  `page0x25A@0x03==1` and node/address-gate fields:

| Received type | Verified writes / effects in V120 (`0x8C7EB`) |
|---:|---|
| `0x10` | `page0x25A@0x16 = (signed/unsigned 32-bit payload field from bytes 0–3) * page0x25A@0x3E`; `page0x25A@0x26 = (unsigned 16-bit field from bytes 4–5) * 10.0`; status bits from payload latch into `page0x18@0x39` bits 13–15 and `page0x262@0x0A`; clears timeout counter and calls `0x9318D`. |
| `0x11` | Three signed 16-bit values into `page0x25B@0x04/0x06/0x08`; payload byte-7 mismatch sets `page0x40C@0x23` bit 14. |
| `0x12` | When `page0x25A@0x02 < 8`, scales a 16-bit payload element selected by that address by `0.01` into `page0x25A@0x3E`. |
| `0x13` | When `page0x25A@0x02` is 8 or 9, scales the selected 16-bit payload element by `0.01` into `page0x25A@0x3E`. |
| `0x14` | Two 32-bit payload fields converted to floats into `page0x25A@0x0E` and `@0x0C`. |
| `0x15` | Payload bytes 0–1 into `page0x25A@0x08/0x09`; bytes 2–5 (32-bit) into `page0x25A@0x28`. |

This parser also clears a 1000-count timeout (`page0x25A@0x3E` and `@0x16`)
and sets `page0x40C@0x23` bit 14 on timeout. Control entry points
`0x91A6B` (state/address setter writing `page0x25A@0x00/0x01/0x02/0x03`)
and `0x93A1F` (clear correction table/page, then `@0x03=1`, `@0x04=1`)
establish the software enable state used by both schedulers/parsers.

#### 9.13.3 V112 CAN-A semantic differences

The V112351 DM image implements CAN-A with the same TI peripheral block
but a materially different application protocol and field layout:

* **Identifier mode:** V112 startup `0x907F3` configures **standard**
  identifiers 16–31 on TX mailboxes 1–16 and RX mailboxes 17–32, whereas
  V120 startup `0x90750` configures **extended** identifiers 0–15 plus the
  mailbox-31 standard-ID exception. Both builds have the alternate
  extended-ID 16–31 configuration (`0x90F78` V120, `0x90856` V112) selected
  by the same `page0x5@0x0E==0` gate.
* **Receive parser `0x8A023`:** uses mailboxes 17–26 (17–26, ten node
  slots) and `page0x35F@0x0A` / `@0x1B` gates; it does **not** switch on
  identifier types `0x30..0x33`. Instead it reads each mailbox, maintains
  per-node counters/accumulators at `0x10240`/`0x1024A`/`0x1025E`, and
  accumulates payload fields into `page0x35F@0x34` (32-bit field), `@0x2C`
  (unsigned 16-bit field) and `@0x2E` (signed 16-bit field), with an
  alternate accumulation branch depending on `page0x1FC@0x00` bit 1 and
  `page0x35F@0x1B`. It then reads mailbox 32 and dispatches on the first
  payload byte `1..5`: case 1 writes `@0x32` (32-bit) and `@0x36`
  (`uint16 * 10`); case 2 writes status/control bytes `@0x20/@0x21` and
  flags; case 3 writes bytes `@0x27..@0x29`; case 4 writes `@0x38`
  (32-bit-to-float); case 5 writes `@0x2A` (32-bit-to-float). It also
  updates `page0x40C@0x2D` bits and the `page0x35F@0x1C/@0x1D` counters.
  Thus the V112 node protocol is not a simple relocation of the V120
  `0x30..0x33` parser.
* **Transmit path `0x8C01F`:** calls the relocated V112 wrapper
  `0x9331D → 0x91B1A` three times per cycle instead of V120’s two separate
  schedulers (`0x8AFE6`, `0x8CFAA`), uses `page0x35F@0x1A`/`@0x0B` state,
  and constructs payload bytes with a different case layout (`0x40/0x11`
  style case bytes and different source selections). Its gate is
  `page0x35F@0x0A` (not V120’s `page0x25A@0x03` alone). The exact meaning
  of every V112 TX payload byte remains **partially unresolved**, but the
  relocation and the differing call/source structure are verified static.
* **Page layout and consumers:** V112 page `0x35F` is the relocated CAN
  state block. The fields used by the corrected/control logic are not a
  uniform shift of every V120 field: the verified active correction field
  `@0x34` (added to total P1 at `0x8B41B`, `0x8C199`, `0x87999`,
  `0x8BE3B`, `0x8E9A7`) corresponds functionally to V120 `page0x25A@0x18`;
  `@0x36` is the inactive/fallback value at `0x8B5BD` (V120
  `page0x25A@0x26` fallback); `@0x38` is the fallback at `0x8C2D8` (V120
  `page0x25A@0x28` fallback); `@0x32` is read by the V112 telemetry builder
  at `0x8C6B5`; `@0x2C/@0x2E` are storage/aggregate fields. The V112
  `0x89D57–0x89DBB` corrected-power call sequence receives only
  `P1_i - |P2_i|` and the frame-derived `K`; it does **not** add the CAN
  fields at that call site. V112 CAN terms therefore enter the downstream
  control/telemetry nodes (`0x8B40B`, `0x8C184`, frame builders) rather
  than the corrected phase-sum triple itself as in V120.

#### 9.13.4 V120 corrected-power equations and CAN consumers

The main V120 measurement update (`0x89121` task family, called from
`0x941F2`) forms the three corrected phase inputs from the signed P1/P2
fields and the CAN-derived correction fields (all verified static from
`0x8930D–0x8935B`):

```
X_L1 = page0x17@0x16 - page0x17@0x1C + page0x25A@0x1A - page0x25A@0x20
X_L2 = page0x17@0x18 - page0x17@0x1E + page0x25A@0x1C - page0x25A@0x22
X_L3 = page0x17@0x1A - page0x17@0x20 + page0x25A@0x1E - page0x25A@0x24
```

`page0x17@0x16/18/1A` are scaled signed P1 phases; `@0x1C/1E/20` are
scaled signed P2 phases (or absolute-valued P2 in V112). The positive
`page0x25A@0x1A/1C/1E` terms are the sums received as CAN type `0x31`
(three signed 16-bit fields) and the negative `@0x20/22/24` terms are the
sums received as type `0x33`. These are therefore direct static CAN →
active-power-correction inputs, not merely telemetry.

The two callees consume `X` as follows:

* **`0x90663` (phase-correction/aggregation):** selects bank `al` (0/1;
  main path uses bank 0 and `0x8D605` clears bank 1 with zeros), stores
  `(X_L1,X_L2,X_L3)` in the three banked arrays at page `0xF`
  (`0x3D4/0x3E4/0x3E0`), and with
  `K = page0xF@0x06` (written by `0x940E2`, clamped to ±300.2241211 from a
  field in the `0xFE00` fast data buffer; V112 equivalent `page0xF@0x0C`
  from the swapped buffer) writes:

```
page0x17@0x26 = (A_bank0 + A_bank1) + K/3
page0x17@0x28 = (B_bank0 + B_bank1) + K/3
page0x17@0x2A = (C_bank0 + C_bank1) + K/3
page0x17@0x2C = (all six phase-bank terms) + K
```

The mode gate `page0x18@0x11 == 3` or `7` zeros all four outputs
(`0x906C7–0x906D3`). Callers include the main path (`0x8935F`), direct
command/load paths (`0x8B61D`, `0x8DA73`, `0x8E687`, `0x8F7EC`) and the
bank-1 zero-clear path (`0x8D605`).
* **`0x89952` (phase residual/current-correction path):** stores the
  same phase triplet and two stack arguments in banked page-`0x6` arrays,
  applies the optional `page0x19@0x28 > 0.3` / mode-2 projection
  (`2/3·r0 − 1/3·(r1+r2)` and `1/√3·(r1−r2)`) with ±5 integrator steps
  into `page0x6@0x34/@0x36`, clamps those fields to
  `±600 * max(active_count,1)`, and (when `page0x18@0x39` bit 1 is clear)
  computes the residual from `X`, the CAN corrections, the filtered P1
  phases and the mean compensation. It writes the three scaled correction
  values into `page0x3E3@0x00/0x04/0x08` and returns; the exact full closed
  form of the residual branch is not needed to establish the CAN
  dependency, because the `X` inputs and the CAN terms are loaded directly
  in the same arithmetic block (`0x89A6D–0x89ADF`).

The downstream consumers of these corrected fields, and of the other
CAN-derived page-`0x25A` fields, are verified as follows:

* **`0x8ADF2` (called from the grid/active-power control function at
  `0x8A1C4`):** gated by `0x94186` (`page0x25A@0x00==0` or `@0x03==1`).
  It forms `T = page0x17@0x22 (total P1) + page0x25A@0x18` (the summed
  CAN type-`0x30` bytes 0–3), applies the `0.059` low-pass to
  `page0x19@0x14` when `0x9416E` allows, computes per-phase residuals
  `T/3 - page0x17@0x26/28/0x2A` into a three-slot buffer and publishes the
  per-phase running minima to `page0x17@0x34/0x36/0x38`; those three
  fields are then passed to `0x86993/0x91ECA` power-allocation helpers.
  When `page0x17@0x2C > 0`, it also divides the corrected phase fields by
  the phase voltages and `0.9*page0x1B@0x00` and feeds the maximum ratio
  to the `0x8AA46` state machine. On return it writes
  `page0x1C@0x1A = page0x25A@0x26` (the type-`0x10` broadcast field,
  including the disabled page’s reset/zero value).
* **`0x8C525`:** uses `page0x25A@0x18` + `page0x17@0x22` in the
  `page0x19@0x0F==1` branch, filters and max-accumulates five samples into
  `page0x17@0x3A`, and updates the grid/reference intermediate
  `page0x1C@0x1E`; the inactive branch writes
  `page0x1C@0x1E = page0x25A@0x28`. The function is the direct neighbor of
  `0x8ADF2` in the grid-control pipeline (`0x8A1C4/0x8A1CA`).
* **Grid/control and telemetry:** `page0x1C@0x14/@0x16` are the
  limit-derived current bounds from §9.12.7; `0x8A0F7` combines them with
  `page0x1C@0x18/@0x1A/@0x1C/@0x1E` and the limit output into the
  grid-reference/clamp arithmetic (`0x8A1C4–0x8A2FE`). The CAN fields also
  enter the `0x882DD` total-P1 telemetry builder (`page0x25A@0x18` added
  to total P1 before the frame field that the ARM type-2 parser writes to
  `0x0485`), the `0x8B...` frame builders reading `page0x25A@0x0C/@0x0E`,
  the `0x8C17D`/`0x8C1D3`/`0x8C53A` control branches, and the
  `0x8BB44–0x8BBC2` 500-sample telemetry accumulation of
  `page0x17@0x26/28/2A/2C`. No CHINT register write is created by these
  paths; the DS type-1 PCC fields remain sourced from `page0x45A` as
  established in §9.12.4.

#### 9.13.5 Effect on Self-use/Passive, battery, PCC and parallel operation

The static influence matrix is:

| Domain | Verified static path from CAN-A | Classification |
|---|---|---|
| Parallel/node communication | V120 transmits node frames `0x30..0x33` and broadcast frames `0x10..0x15`, receives the same families from mailboxes 17–26/32 and aggregates repair terms into `page0x25A@0x10/12/18/1A..24/26/28`; V112 uses a different identifier/payload parser and `page0x35F` layout | **Verified static** as a real inverter exchange protocol; external peer/function **UNPROVEN** |
| Grid-side corrected power / Self-use / Passive current control | V120 CAN terms enter `X_L1..3` directly (`0x8930D`), then `0x90663`, `0x89952`, `0x8ADF2`, `0x8C525`, grid reference and page-`0x7`/ePWM clamp chain; V112 CAN terms enter only downstream control/telemetry nodes, while its corrected-power path uses `P1-|P2|` | **Verified static route**; whether it changes a historical operating point **UNPROVEN** |
| Battery/DC-bus direct command | No CAN-A register block in DS image; no DM write from `page0x25A`/`page0x17@0x34..38`/`page0x1C@0x14..1E` to a DS battery command, shared battery setpoint or `0x06C5` source was found. The only plausible battery effect is closed-loop AC/DC-bus coupling via grid current change | **Unproven/indirect**; no direct path |
| PCC / ARM telemetry | CAN correction fields alter DM telemetry fields (e.g. total-P1 frame field → ARM `0x0485` and other frame builders); they do not replace the DS `page0x45A` → `0x0493/0x049E/0x04A9/0x0488` PCC source chain | **Verified static telemetry perturbation**; CHINT identity remains **UNPROVEN** |
| Mode/menu/settings | No static path was found from `PCC Meter Control`/manufacturer setting to the CAN-A object configuration, page-`0x25A` enable gates, or V112/V120 `m`/`d` values. The alternate extended-ID configuration is gated by `page0x5@0x0E==0`, not by the reviewed menu field | **Verified absence of reviewed static path**; other menu fields **UNPROVEN** |
| Historical ARI/Labor residual | No runtime CAN capture, internal `page0x25A` values, `P2` phases, `K`, or current/PWM snapshot exists. CAN terms could perturb the corrected path or parallel sharing if active, but cannot be quantified from available telemetry; the independent energy-balance constraint remains unchanged | **UNPROVEN / not quantified** |

#### 9.13.6 Causal assessment, falsification evidence and read-only limits

The CAN-A finding strengthens the corrected-power branch from §9.12.7 but
does not supply a causal explanation for the ARI/Labor sustained-charging
residual or a direct battery path:

* **What is established:** the peripheral is CAN-A, the register-level
  initialization/filter/message-object mechanics follow the official TI
  F2837x CAN definitions, the V120/V112 wire protocols differ materially,
  V120 CAN repair terms are direct inputs to the corrected phase
  equations, and V112 CAN terms enter downstream grid/telemetry consumers
  while its corrected path carries `P1-|P2|` without those terms. The
  already verified `P2` `absf32` difference remains a separate V112/V120
  code-semantic difference and is not caused by the CAN implementation.
* **What remains unproven:** the external peer identities and physical
  CAN-A pins; whether CAN traffic exists or is active in historical
  ARI/Labor windows; the presence/magnitude of the CAN repair values or
  `K`; whether CAN corrections cause a material grid-reference or battery
  power change; and any relationship to the observed 24–27 W / 626 Wh
  residual. The independent AC/DC energy balance constraint is unchanged:
  no firmware arithmetic or communication path creates energy.

Read-only falsification/measurement evidence, in priority order:

1. **Passive CAN-A capture** at the inverter’s documented pins (no
   transmission, no configuration change) during ordinary operation:
   record whether extended IDs with type fields `0x30..0x33`/`0x10..0x15`
   (V120) or V112’s payload-case frames occur and whether the node/address
   nibbles match the configured table. Absence during a window falsifies
   active CAN exchange for that window; presence identifies the physical
   peer only after correlating node behavior and schematic/pin evidence
   (capture alone does not prove peer device identity).
2. **Offline replay of captured CAN payloads** through the verified
   `0x893E1`/`0x8C7EB` parsers and `0x90663`/`0x8ADF2` equations:
   compute `page0x25A@0x18/1A..24/26/28` and the resulting corrected
   `X_L1..3`, `page0x17@0x26..2C/34..38`, `page0x1C@0x1A/@0x1E`. If all
   CAN repair terms are zero and `K=0` in the relevant windows, the CAN
   branch cannot be the cause and the remaining explanation must come
   from `P2`/measurement/control or external measurement error.
3. **Read-only internal-state or calibrated external measurement:** if
   CAN terms are nonzero, synchronize passive CAN frames with calibrated
   AC/DC measurements and check whether corrected phase residuals or
   parallel-sharing offsets move the grid reference/PWM. If the grid
   reference and PWM remain at the same non-clamped values with and without
   the CAN terms, their causal effect is falsified for that window.
4. **Battery-path check:** verify with read-only schematic/DS shared-memory
   inspection that no DS command register follows these DM fields. If
   physical DC charging remains in deficit while CAN terms are present but
   grid current is unchanged, CAN repair terms cannot explain the energy
   residual; the independent energy-balance measurement remains the
   decisive test.
5. **V112/V120 comparison:** replay identical synthetic `P2` and CAN
   inputs through both static pipelines. In V120 the CAN repair fields
   alter `X` and corrected residuals directly; in V112 they can alter the
   downstream `page0x17`/`page0x1C`/telemetry path only. Any claim that the
   V112 `absf32` sign loss causes Labor’s residual still requires the
   historical `P2` sign/activity and control-clamp evidence listed in
   §9.12.10; CAN findings do not remove that requirement.

**Updated evidence classification for §9.13.**

* **Verified static:** CAN-A base/offsets and TI register semantics;
  V120/V112 initialization and bit-timing call structure; V120 startup
  extended IDs 0–15 + mailbox-31 standard-ID exception vs V112 startup
  standard IDs 16–31; common alternate extended 16–31 configuration;
  filter mask `0xC000000F` and DLC8/EoB/UMask setup; V120 node and
  broadcast TX schedulers, exact identifier/type/mailbox construction and
  listed payload source fields; V120 `0x893E1` and `0x8C7EB` receive
  decoders and page-`0x25A` destinations; V112 `0x8A023`/`0x8C01F`
  structural differences and page-`0x35F` field writes/consumers; V120
  corrected-phase equation, `0x90663` outputs, `0x89952` direct CAN input
  path, `0x8ADF2`/`0x8C525` downstream equations and telemetry/grid
  consumers; V112 corrected path lacks direct CAN terms at
  `0x89D57–0x89DBB`; absence of CAN-A register references in both DS
  images and absence of a verified direct CAN/battery setpoint path.
* **Probable inference:** the peer frames are an internal parallel/load-
  sharing or external-parallel protocol among same-family inverters;
  V120 uses the CAN identifier/mailbox for node/type addressing while V112
  uses mailbox slots plus payload type/case bytes; `page0x25A@0x18/@26/@28`
  and V112 `@0x34/@0x36/@0x38` are active/fallback correction or sharing
  offsets in the grid-reference pipeline; `page0x17@0x34/36/38` are
  per-phase residual/balance references rather than a direct DC-bus
  command.
* **Unproven / not established:** physical CAN-A pin/net/transceiver
  binding and external device identity; whether CAN is active in historical
  ARI/Labor operation and the actual values of the CAN repair fields/K;
  exact semantics of every V112 TX payload byte and V120 page-`0x25A`
  correction coefficient; whether the corrected paths affect battery
  charging beyond unquantified closed-loop coupling; any causal role in
  the ARI/Labor residual; any CHINT/PCC Meter Control linkage.

---

## References

Primary manufacturer/regulatory sources:

* SOFAR HYD 5…20KTL-3PH User Manual, updated 2024-10-14, Figure 3-4
  Electrical schematic diagram (printed p. 13 / PDF p. 16), section 5.3
  System Electrical Topology (p. 40 / PDF p. 43), Relay4 N-PE and
  `NeutralPointGrounding` documentation:
  <https://www.sofarsolar.com/upload/file/20241015/1728977616885099281.pdf>
* SOFAR HYD 5…20KTL-3PH User Manual V13.2 (2025-07-31 English, §5.4 Smart
  Meter/CT and §7.4.3 items 9, 11–13; 2025 German and 2023 corroboration):
  <https://downloads.sofarsolar.eu/wp-content/uploads/sofar/Manuals/EN/HYD%205-20KTL-3PH_User%20Manual_with%20SH-20-digit%20SN_2025-07-31%20(Available%20from%202024)_V13.2_en-EU.pdf>
* SOFAR HYD 5–20KTL-3PH User Manual 2026-03-12 (no PCC Meter Control menu;
  items 12–13 PCC Purchase Control/PCC power bias):
  <https://www.sofarsolar.com/upload/file/20260316/1773653986593004965.pdf>
* SOFAR HYD 3–6K-EP User Manual (2025-02-06, §6.3.2 item 10 Set PCC Meter and
  explicit disabled-meter CT/inverter-output fallback text):
  <https://www.sofarsolar.com/upload/file/20250408/1744094231359020069.pdf>
* SOFAR HYD-5-20K-LT1 User Manual 2026-09-04 V1.2 (§15 PCC Meter/CT
  enable/disable, different product family, cross-family context only):
  <https://downloads.sofarsolar.eu/wp-content/uploads/sofar/Manuals/EN/HYD-5-20K-LT1_User%20Manual_2026-09-04_V1.2_en-EU.pdf>
* SOFAR G3 Modbus Protocol 2021-10-14 (internal information table
  `0x06C4–0x06D0`, `0x1060`, `0x1069–0x106B`):
  <https://community.jeedom.com/uploads/short-url/h2ifBNaahtgfHSUtD5b6y63ftq5.pdf>
* SOFAR G3 Modbus Protocol English V1.22 only 3PH workbook, sheet
  `Address Description` rows 224–237 and rows 560–571:
  <https://github.com/user-attachments/files/18220633/SOFAR_Modbus_Protocol_English_G3_V1.22.only.3PH.xlsx>
* SOFAR G3 Modbus Protocol V1.39 (2025; §5.3.3 rows 1–12, `0x1060–0x106B`;
  mirror copy):
  <https://raw.githubusercontent.com/gucluceyhan/sofar-inverter-esp32/main/docs/modbus-tables/Sofar_Inverter_MODBUS_V1.39_EN.pdf>
* CN115037178B, “Method and device for adjusting bus voltage balance
  capability,” Shenzhen SOFARSOLAR, filed 2022-08-15, granted 2022-11-08:
  <https://patents.google.com/patent/CN115037178B/en>
* CN114447993B, “Power control method, device, controller and optical storage
  system,” Shenzhen SOFARSOLAR, filed 2022-04-08, granted 2022-07-29:
  <https://patents.google.com/patent/CN114447993B/en>
* CN116032138B, “Driving method, driving device, inverter circuit and
  inverter,” Shenzhen SOFARSOLAR, filed 2023-03-29, granted 2023-07-07:
  <https://patents.google.com/patent/CN116032138B/en>
* CN115241926B, “Bus voltage control method, bus balance control method and
  system,” Shenzhen SOFARSOLAR, filed 2022-09-16, granted 2023-02-28
  (direction-dependent midpoint balancing, D-axis current sign / reference
  or hysteresis, zero-sequence PI, low-PF/DPWM bus compensation):
  <https://patents.google.com/patent/CN115241926B/en>
* CN108039715A, “PCC point zero energy control method, system and device,”
  Shenzhen SOFARSOLAR, filed 2017-11-30, published 2018-05-15, later
  ceased/rejected (historical direct PCC-current zero-power application):
  <https://patents.google.com/patent/CN108039715A/en>
* EP4266527A2, “Parallel photovoltaic energy storage system, control method,
  photovoltaic energy storage master and slave thereof,” Shenzhen SOFARSOLAR,
  publication 2023-10-25:
  <https://patents.google.com/patent/EP4266527A2/en>
* Shenzhen Stock Exchange IPO review inquiry reply
  `RAS_202302_89E9F742D21444619FA5B67FF239E109.pdf`, PDF p. 74–75, entries
  14, 15, 18, 24:
  <https://reportdocs.static.szse.cn/UpFiles/rasinfodisc1/202302/RAS_202302_89E9F742D21444619FA5B67FF239E109.pdf>
* SOFAR IPO prospectus patent list (public copy, 2025-03-27), entry 146,
  p. 1-1-193, utility model ZL202222105370.4 “一种母线中点电压的平衡电路
  及功率变换系统”:
  <https://pdf.dfcfw.com/pdf/H2_AN202503271648293567_1.pdf>
* Texas Instruments, *TMS320F2837xD Dual-Core Real-Time Microcontrollers
  Technical Reference Manual*, SPRUHM8K, December 2013, revised May 2024,
  Chapter 22 “Controller Area Network (CAN)”: §22.3.1/§22.8
  initialization, §22.9 message-object configuration, §22.10.6 acceptance
  filtering, §22.12 IF1/IF2 interface registers, §22.15.1 CAN base-address
  map (CAN-A `0x48000`, CAN-B `0x4A000`) and §22.15.2.1/§22.15.2.8–.40
  register field descriptions (`CAN_CTL`, `CAN_RAM_INIT`, `CAN_ABOTR`,
  `CAN_IF1CMD/MSK/ARB/MCTL/DATA/DATB`, `CAN_IF2CMD/MSK/ARB/MCTL/DATA/DATB`):
  <https://www.ti.com/lit/ug/spruhm8k/spruhm8k.pdf>
* Firmware archives inspected read-only (not copied into repository):
  V112351-51-51 Austria package, V120005 2025-04-14 package, V120005 2026-05-07
  BDU/BMS/PCU package, and historical Labor-era V100013-13-10 archive.

Repository references:

* [Labor sustained zero-PV battery charging and energy balance](labor-sustained-charging-energy-balance.md)
* [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md)
* [ARI/Labor firmware semantics independent review](ari-labor-firmware-semantics-independent-review.md)
* [ARI/Labor firmware inventory and V112351 migration assessment](ari-firmware-inventory-and-v112351-migration-assessment.md)
* [PCC sample mode, native CHINT evidence and synchronized comparison plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
* [Diagnostics acquisition](../diagnostics-acquisition.md)
* [Diagnostics physical evidence](../diagnostics-physical-evidence.md)
* [Internal DC bus voltage research](../internal-dc-bus-research.md)
* [Unbalanced Support rejection, power control and signed LOAD analysis](unbalanced-support-rejection-power-control-and-signed-load-analysis.md)
* [AC retrofit, external AC generation and Labor Self-use transition](ac-retrofit-external-generation-and-labor-transition.md)

Private analysis artifacts used for this report remain outside Git and are
not reproduced with serials, credentials, network details or raw captures:
consolidated paired observation CSV (`internal_paired_all.csv`), summary JSON
(`internal_summary.json`), and read-only extraction/disassembly scripts and
outputs in `/tmp/opencode` during this session, including the C28x decoder,
CLA decode table/disassembly and linear DM/DS disassembly files. Static
inspection used Capstone against the extracted official ARM and C28x/CLA
binaries read-only; no binary was executed, flashed or copied into Git. No
operational database, service, firmware, script, configuration or Viewer file
was modified.
