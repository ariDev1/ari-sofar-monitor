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

### 9.14 Passive-mode command path: ARM interpretation, ARM→DS frame and DS battery-regulation divergence (2026-12-21)

Method: read-only static disassembly of the same official `V120005`
(ARM `71a34724…`, DM `0dc709d1…`, DS `470987de…`) and `V112351`
(ARM `b35c119b…`, DM `4fb592ba…`, DS `edc9b261…`) binaries, using the prior
Capstone ARM/C28x/CLA toolchain plus new C28x analysis of the DS image.
No device, gateway, production database or configuration was modified; no
frame was transmitted. All addresses below are file offsets for ARM and
16-bit C28x word addresses for DS. The analysis continues §9.10–§9.13.

#### 9.14.1 Modbus receive, scheduling state and ARM mode interpretation

* **Register read/write storage (both versions).** The `0x1180–0x11BF`
  response builder is V120 `0x28cec` / V112 `0x2828e`. Passive Gdes/Blo/Bup
  live in a 20-byte RAM record (Gdes at +8, Blo at +4, Bup at +0):
  V120 `0x4000c88` (readback) and `0x4000c74` (runtime copy); V112
  `0x2000bcbc` and `0x2000bca8`. Timeout/action live separately at V120
  `0x4001938` / V112 `0x20017000` (+8 seconds, +0xA action, +0xC reserved).
* **Passive schedule write handler.** The shared handler at V120 `0x23540`
  and V112 `0x21fb0` accepts:
  * `0x1184/2` (timeout/action): requires action ≤1, stores timeout/action,
    persists 4 bytes to NVM/flash offsets `0xB64` and `0x2B64` via `0xB680`.
  * `0x1187/6` (Gdes/Blo/Bup): only when the stored mode byte equals 3
    (otherwise returns exception 1). It reconstructs three signed 32-bit values
    high-word-first (`w0<<16|w1` etc.) with **no firmware range check and no
    Blo ≤ Bup check**, stores Gdes+8/Blo+4/Bup+0, zeros flags +0xC/+0x10 and
    copies the record to the runtime copy. No NVM write is made for the
    schedule; it is RAM-resident/volatile (consistent with the V1.22
    “volatile” note). It then builds a 20-byte big-endian payload
    `[Bup, Blo, Gdes, 0, 0]` and sends it over the DSP channel (`0xD910` V120
    → `0x37A54` → `0x2F44C`; `0xDAB4` V112 → `0x37A90` → `0x2E248`).
  * `0x1189/4` (Blo/Bup): accepted as a 4-word write starting at `0x1189`;
    it sets Gdes=0 and updates Blo/Bup from the two big-endian I32 words.
    `0x118B` is not a separate accepted start address in this handler.
* **Mode write `0x1110/1`.** Handler V120 `0x22A98` / V112 `0x21570` accepts
  one word ≤8 (V120) / ≤6 (V112), calls `0xE7F8` / `0xE9A0`, which writes the
  mode byte (V120 `0x2000105F`, V112 `0x400006A`), persists it at flash offset
  `0xB04` and runs the mode dispatcher (`0x35760` V120 / `0x3580C` V112).
  Mode 3 dispatches to `0x2730C` / `0x26968`: this Passive handler checks the
  timeout, handles timeout action, copies the Modbus schedule record into the
  runtime record (`0x4000C88 → 0x4000C74` / `0x2000BCBC → 0x2000BCA8`) and
  sets a dirty flag so the dispatcher emits the same `B2/00` schedule frame.
  Other modes run their own handlers which derive a schedule before the same
  frame is sent. Thus Passive mode is implemented by the ARM selecting the
  user schedule as the active power/battery window; the DS receives schedule
  values, not a separate “Passive mode” opcode in this frame.

#### 9.14.2 ARM→DSP frame and DS reception

The outgoing frame builder is `0x37A54` (V120) / `0x37A90` (V112). Its raw
header is `55 AA 01 17 <node/address> B2 00` (`0x17` = payload length 20 + 3),
followed by the 20-byte payload above and a CRC; `0x2F44C`/`0x2E248` sends it
on channel index 1. The frame is received by the **DS** parser (not the DM
parser `0x8DB93`/`0x8D436`, whose command switch has no `0xB2`): DS dispatch
at V120 `0x8B2E2` / V112 `0x8B2A9` compares command byte `0xB2`, then
sub-command byte `[4]`; sub-command 0 calls V120 `0x8DAE5` / V112 `0x8D716`.
That routine reconstructs five signed big-endian I32 values:
`r0h = Bup`, `r1h = Blo`, `r2h = Gdes`, `r3h = payload[4] = 0`,
`r4h = payload[5] = 0`, converts to float and calls the DS handler at V120
`0x8C5E8` / V112 `0x8DC73`.

#### 9.14.3 Verified DS algorithm divergence

Both DS handlers clamp Bup and Blo to approximately ±88,000 W (float constants
`0xC7ABE000`/`0x47ABE000`), but the control structure and storage differ:

| Step | V120005 DS | V112351 DS |
|---|---|---|
| Schedule handler | `0x8C5E8` | `0x8DC73` |
| Gdes store | Conditional on `0x3C4@0x20` flag: flag 1 writes Gdes to `0x3C6@0x00`; flag 0 writes 0 there; other values skip schedule stores | Always writes Gdes to `0x3C6@0x00` immediately, before the enable-flag branch |
| Bup/Blo target stores | flag 1: Bup → `0x3C2@0x36`, Blo → `0x3C2@0x18`; flag 0: merges with prior `0x3C2@0x1C/@0x16` values and stores | flag 1: Bup → `0x3C2@0x32`, Blo → `0x3C2@0x2E`; flag 0: also stores when the `0xF15A` fallback condition permits |
| Unused payload fields | 4th/5th stored at `0x3C6@0x06/@0x08` (4th clamped ≥0) | same logical fields `0x3C6@0x06/@0x08` |
| Regulation function | `0x87BA5` (called each enabled DS control pass from main loop `0x8F167`) | `0x88507` (called each enabled DS control pass from main loop `0x8EE67`) |
| Ramp targets | `0x3C6@0x02` tracks Bup and `0x3C6@0x04` tracks Blo with coefficient 0.7, plus two auxiliary feedback/integrator states `0x3C2@0x30` and `0x3C2@0x32` updated from `0x3B7@0x00/0x02/0x08`, `0x3BD@0x18`, and `0x3C4@0x2A` | Upper/lower ramps also use coefficient 0.7; a single filtered state `0x3C2@0x2C` is updated with 0.05 × (`0x3B7@0x02 − 0x3BD@0x18 − state`) |
| Target/limit calculation | Uses deadband/threshold branches plus Gdes and state `0x3C2@0x30`, then combines with `0x3B7@0x02` into `0x3C2@0x3C`; subsequent calls include `0x8C6FE`, `0x876AA` | Uses threshold/counter branches plus Gdes and state `0x3C2@0x30`/`0x2C` to form `0x3C2@0x26`; calls `0x8AF50`, `0x8C3DC`, `0x87BEB` |
| Mode/fallback gating | Flag in `0x3C4@0x20`; packet-derived state also includes `0x3C4@0x21/@0x22` | Same flag at relocated `0x3C4@0x18` (and `@0x19/@0x1A`); packet consumer at `0x8B0B` |

The DS enable/mode flags are themselves populated from the DM→DS `0x4D03`
packet: DM builds it at `0x8E782` (V120) / `0x8E958` (V112), and the DS parser
at `0x88B02`/`0x88B0B` calls `0x8F7AB`/`0x8F152` to write bit 0/bit 1 and a
count into `0x3C4@0x20..0x22` / `0x3C4@0x18..0x1A`. This is an internal
processor exchange, not a documented Modbus menu path. The new static result
therefore establishes a real **fixed firmware-version divergence in the DS
battery-power regulation path**; it is not the DM `P2` `absf32` path.

**Relationship to DM grid/phase regulation and DC bus.** Passive Gdes/Blo/Bup
go directly to DS; no static route was found from the B2 handler into the DM
`P2`/headroom equations of §9.12–§9.13. The DM still runs its grid-side current
and phase control and may exchange measurements/commands with DS through
`0x4D03`/`0x5303` and shared state. The DS functions above produce/adjust the
battery-side target and internal states and feed the DS control chain; the DS
image owns interleaved ePWM1–5/7 and the bus-half telemetry source
`page0x3BC[0x10/0x12/0x2C]`. The exact map from `0x3C2@0x28`/`0x3B7@0x26` to
individual battery-converter PWM compare values and DC-bus/midpoint setpoints
was not fully resolved symbolically; no verified path from Passive schedule to
the DC-bus voltage reference or `0x06C5` balance-current source was found.
The observed DC-bus levels (~677 V ARI, ~688 V Labor) and half-bus balance
remain hardware/model/control-loop observations, not a Passive-schedule
configuration difference.

#### 9.14.4 Configurable influences

| Input / difference | Verified consumer or static status | Configurable path to change regulation? |
|---|---|---|
| `0x1110/1` mode | ARM mode byte, NVM `0xB04`, mode dispatcher; mode 3 selects user schedule and timeout manager; V120 accepts values ≤8, V112 ≤6 | Only selects mode/handler; no DS algorithm-selector flag found. Passive 3 is the relevant mode |
| `0x1187/6` Gdes/Blo/Bup | Direct payload values; no range or Blo≤Bup enforcement in firmware; RAM copy + `B2/00` frame; no schedule NVM persistence | The values themselves are user control inputs, not a selector for V112-style algorithm |
| `0x1184/2` timeout/action | ARM timeout manager; persisted at `0xB64`/`0x2B64`; action branch changes runtime schedule/previous-mode handling | Watchdog behavior only; not a regulation-law switch; physically unverified |
| `0x1038` Unbalanced Support, `0x1060` PCC Meter Control, `0x1023/0x1024` feed-in, `0x1029` EPS, `0x1035` parallel | No verified static connection from these ARM fields to the DS B2 handler or its `0x3C4@0x20` flag; `0x1035=0` explicitly zeroes parallel correction terms and leaves local paths running; `0x1060` readback difference has no found consumer | No configurable equivalent to Labor’s DS regulation found in reviewed code |
| Model/rated power, grid-code/safety profile, calibration | DM branch descriptor table identical in both builds, but runtime mode byte/source not available; BMS limits/temperature/SOC and BMS firmware (V010033 vs older 10012) differ; DS packet carries operating limits/state | Hardware/model/operating-state confounds; not shown to switch the DS law. BMS current limits (ARI 2.66 A dynamic charge, Labor 13.33 A) are far above 40–50 W and not demonstrated to be active |
| CAN-A parallel terms | Canonical standalone `0x1035=0` no peers; historical static review found V120 direct CAN terms into corrected power vs V112 downstream only, but no node values exist standalone | Not an active user setting; passive CAN capture would confirm absence of peers |
| Fixed firmware constants | 0.7 ramps, 0.05 state gain, thresholds/counters, two-state vs one-state DS structure, schedule storage addresses | No documented register or menu field switches these; firmware migration remains separate NO-GO |

#### 9.14.5 Actionable next steps for Rene (ranked)

1. **Measure the energy boundary independently before further control
   experiments.** On Labor during an already-occurring zero-PV charging window,
   record a synchronized calibrated DC clamp/shunt on the battery string and
   an independent 3-phase AC/PCC meter (Emonio or calibrated CHINT boundary
   capture; use isolated receive-only RS485 with no bus transmission). Compare
   physical DC charge and AC import against the inverter’s +44–45 W battery
   word, −35 W inverter term, near-zero PCC and ~200 W LOAD/EPS. This
   distinguishes physical charging/import, a battery-current offset, and a
   PCC/CT/capacitor-boundary measurement error. Existing software-only channels
   do not close.
2. **Treat the DS battery-regulation difference as the leading firmware
   target, not the DM `absf32` headroom.** The verified function pair is
   `0x8C5E8`/`0x87BA5` (V120) vs `0x8DC73`/`0x88507` (V112), with the
   ARM→DS `B2/00` frame at `0x37A54`/`0x37A90` → `0x8B2E2`/`0x8B2A9`.
   The difference is fixed code, not a documented Modbus setting. Ask SOFAR for
   the DS regulation equations/state flags (especially `0x3C4@0x20/@0x18`,
   `0x3C6@0x02/@0x04`, `0x3C2@0x12/@0x28/@0x2E/@0x30/@0x32` V120 and
   `0x3C2@0x0E/@0x26/@0x2C/@0x30` V112) and whether any menu/grid-code
   parameter selects them.
3. **Do not repeat unmeasured Passive setting sweeps.** The preserved ARI
   2026-12-19 data already show state dependence for the identical `0/50/400`
   setpoint (+10.8 W in S1 vs +50.0 W after the `Blo=320` trigger command 180)
   and the preserved 2026-12-21 Labor data reproduce +44–45 W with PV=0.
   If a further controlled run is separately authorized, compare **matched
   zero-PV, matched load/system-load and matched SOC/temperature** states with
   independent meters attached, not another setting matrix.
4. **Low priority — DM/P2 path:** the verified V112 `|P2|`/V120 signed-P2 and
   headroom-equation difference remains real but is not the direct Passive
   setpoint consumer; its algebraic effect on `H` is zero while phase demands
   are far below the ~kW-class headroom and it cannot explain +40–50 W
   charging by itself. Passive CAN-A capture (receive-only) or manufacturer
   confirmation would only be needed if the DS/idle measurement work leaves a
   residual in the DM grid loop.
5. **No configuration or firmware writes are justified by the current
   evidence.** Keep `0x1038`, `0x1060`, `0x1023/0x1024`, `0x1029`, battery
   limits, calibrations and firmware unchanged; `0x1060` Labor zero is not a
   disabled-meter setting, and `0x106B`/BMS decoded realtime fields remain
   unresolved/not literal physical truth.

**Evidence classification for §9.14.** *Verified static:* ARM register
read/write handlers, no firmware range/Blo≤Bup validation, volatile schedule
storage and timeout/mode NVM persistence; `B2/00` frame layout and payload
order; DS dispatch and parser addresses; candidate/verified DS handler and
control-function code differences and state addresses; internal `0x4D03`
flush path setting DS enable flags; absence of reviewed static path from
`0x1038/0x1060/0x1023/0x1029` to the DS B2 regulation law. *Probable
inference:* `0x3C2@0x30`/`0x32` and `0x3C2@0x2C` are intermediate power
allocation/integrator states and `0x3C2@0x28`/`0x3B7@0x26` are battery/grid
target intermediates; DS ePWM1–5/7 implements the battery/DC-DC stage.
*Unproven:* exact physical converter/winding mapping, exact runtime enable
flags and values in standalone Passive, causal contribution of each DS branch
to the 40–50 W Labor/ARI difference, existence of any non-reviewed menu/EEPROM
setting selecting the V112 algorithm, and any direct Passive-to-midpoint or
DC-bus setpoint path.

#### 9.14.6 Complete DS state map, initial/reset values and cross-references

This subsection supersedes the abbreviated summary table in §9.14.3. It is
strictly static; "R/W" means direct DP-addressed read/write in the decoded DS
image and does not assign a physical converter net or signal name.

**Core Passive state variables and all direct writers/readers**

| State (V120 / V112) | Written by (DS word address) | Read by (DS word address) | Reset / initialization |
|---|---|---|---|
| `Gdes` `3C6@00` | handler `8C5E8` (flag 1: `Gdes`; flag 0: 0; other: no change) / `8DC73` (always `Gdes`); alt handler `8D0B2` / `8E842`; startup `89DA9` / `89CB7` | `87C6F/87C9E/87CB6/87CCE/87D5C`; `8C642/8C652`; helper/consumer reads `8AA6E` | reset to `0` in `89CB3` / `89BC8` |
| Upper/lower schedule targets (V120 `3C2@36`, `3C2@18`; V112 `3C2@32`, `3C2@2E`) | handler `8C632-8C658` / `8DCB2-8DCB6`; alt handler `8D0EC-8D114` / `8E84F-8E875`; `8F7AB` / `8F152` can write prior/fallback targets on packet mode 0 | regulation `87BB8/87C3F`; `8F780`/`8F183` getter snapshot | reset to `0` in `89CB3` / `89BC8` (targets), while U/L ramps initialize at ±88000 |
| Schedule ramps U/L (`3C6@02`/`@04` both versions) | regulation `87BE0/87C0A` / `88530/8854C`; reset `89DC4/89DD3` / `89CD4/89CD8` | regulation; helper `8AF8C`/`8AF50`; packet/getter readers; `884AF`/`87390` | `3C6@02=+88000`, `3C6@04=-88000` (`89CB3`/`89BC8`) |
| Unused B2 fields `P4=3C6@06`, `P5=3C6@08` | handler `8C612/8C618` / `8DCA0/8DCA6`; reset `89DB8/89DC2` / `89CD0/89CD2` | regulation `87C12/87C19/87C25/87C3E/87C81/87CCC`; `8854E/8855D/88588/88593/885B8/886FD` | reset to `0` |
| `F26` flag `3C6@26` | regulation `87C4F/87C5C` (set 0/1) / `88574/88581`; reset `89DDA` / `89CE7` | regulation `8AFA3/8F790`; `8AF67/8F198`; helper `8AF8C`/`8AF50` | reset `0` |
| Direction/status bytes `3C6@24/@25` | `884AF` writes `3C6@24` (`pl` state 0/1/2); `8F0E8`/`8EDE8` update `@25` bits; `884AF`/`87390` also test `@25 bit1`; reset zeros both | `884AF`/`87390`, `888F9`/`88731`, `8A3E6`/`8A737`, `8AA36`/`8AA1B`, `8FAD9`/`8FAC2`, `8D897` etc. | reset `0` (`89DD5/89DD6`, `89CDB/89CE3`) |
| V120 extra filters `3C2@30` (F30), `3C2@32` (F32) | regulation `87C02/87C04` only | regulation `87BD2/87BFA/87BE4/87BE6`; `87C63/87C6F/87CB6/87CD2` etc | RAM zero at startup; no explicit reset write; 0.05 filter state converges |
| V112 single filter `3C2@2C` | regulation `8853A/88548` only | regulation `88526/88538/885E7` | RAM zero at startup; no explicit reset write |
| Hysteresis counters `3C2@07` (A, sets `F26=1`) / `@0D` (B, clears `F26=0`) V120; `@05` (A)/`@06` (B) V112 | regulation `87C44-87C5C` / `88569-88581`; reset does not clear explicitly | regulation only; used to set/clear `3C6@26` only when the incremented counter exceeds 500 | RAM zero at startup |
| Dwell counters `3C2@08/@0A/@0C` (V120), `3C2@09/@0C` (V112) | regulation `87C67-87CD8` / `8859B-885D1`; updated only after the incremented counter exceeds 600 (`600` clamped); reset does not clear explicitly | regulation only | RAM zero at startup |
| Update divider `3C2@09` (V120), `3C2@0B` (V112) | regulation `87CDA-87CFC` / `885D3-885F8`; period=50 when `3C5@22 bit6` set, else 5; resets the divider counter after update | regulation only | RAM zero at startup |
| Base target `Z` (V120 `3C2@28`; V112 `3C2@26`) | regulation `87C79/87CB1/87CBF/87CD8` / `885AC/885C4/885D1` | regulation `87CE8/87CF2/87D32/87D42/87D7D/87D8B/87D8D`; `885E7/8862B` | RAM zero at startup; reset does not explicitly write it |
| Sum target (V120 `3C2@34`; V112 `3C2@28`) | regulation `87CFD` / `885F6`, both updated only when their 5/50 divider expires (V120 counter `3C2@09`, V112 counter `3C2@0B`) | regulation `87CFF/87D01/87D18/87D32/87D8B/87D8D/87D93` etc.; V112 `885FA/88600/88624/8867B/88683/886A0` | RAM zero at startup |
| Slew-limited output (V120 `3C2@24`; V112 `3C2@20`) | regulation `87D19/87D24/87D30` / `88612/8861D/88629` | regulation `87D07/87D1D/87D29/87D31/87D75/87D8F/87D99/87DA7`; V112 `88600/88616/88622/8866C/8868C/8868E/88696/886A0` | RAM zero at startup |
| Clamped current reference (V120 `3C2@3C`; V112 `3C2@24`) | regulation `87D42/87D8B` / `8863B/88688` (plus V112 packet-feedback path writes `3C4@1C`) | regulation `87D40/87D7D/87D8D` / `88639/88670/88688/8868A` | RAM zero at startup |
| Offset/filter state (V120 `3C2@1E`; V112 `3C2@14`) | regulation `87DA1` / `8869C` | regulation `87D42/87D79/87D95/87DA3/87D99/87DA7`; V112 `88692/8869E/886A0` | RAM zero at startup |
| Helper bound filters (V120 `3C2@12` upper, `3C2@2C` lower; V112 `3C2@0E`, `3C2@12`) | helpers `8AF8C` / `8AF50` only | helpers `8AF8C`/`8AF50`; regulation consumes their return | RAM zero at startup; ramps `0.7` each pass |
| Derating factor (V120 `3C2@20`; V112 `3C2@16`) | factor helpers `8C6FE` / `8C3DC` only | factor helpers; final allocation consumers | RAM zero; first helper call with `flag38=0` forces `1.0` |
| Packet feedback `3C4@20..@2A` (V120) / `3C4@18..@22` (V112) | DM→DS `4D03` parser `88B02`→`8F7AB` / `88B0B`→`8F152` (and branches); reset `89DA1..` / `89CAF..`; `3C4@24` V120 also filter-written in regulation; `3C4@1C` V112 written in regulation; `3C5@1A/1B` (`F15A`) is the handler fallback byte, while `3C5@1E/1F` (`F15E`) selects the helper per-channel array path | handler, regulation, helpers, packet getters, mode logic | reset enable=1, count=1; other fields 0/RAM |
| Shared status/mode bytes `3C5@16/@17/@22/@23` and arrays `3C5@06..@15`, `3C5@1A/@1E` | `8A3E6`/`8A737` (mode/state machine), `88B02`/`88B0B` (packet parser), `884AF`/`87390` (some set/clear), `8C0CA`/`8C234`, `8B5D2`/`8B4F2`, etc.; reset zeroes key bytes (`89DE7..` / `89D07..`) and initializes 4-channel arrays | Very broad: regulation, helpers, `888F9`/`88731`, `89CB3` part, telemetry builder, mode logic | reset zeros core flags; per-channel arrays reset to defaults (`89CB3`/`89BC8` loop) |
| Per-channel arrays/records accessed through XAR pointers (e.g. page `3C5` offsets `06..15`, page `3C6` offsets `14/1C`, pages `3CA/3CB/3CC/3CE/3CF`, etc.) | initialization `89CB3`/`89BC8`, `888F9`/`88731`, `876AA`/`87BEB`, `8C43E`/`8C234`, other channel regulators | helper loops, final allocation, telemetry/frame builders | initialized in 4-channel loops in reset; other RAM zeroed at startup |

Direct callers of the schedule handler are not limited to the `B2/00`
parser. V120 calls `8C5E8` from `8DB37` (`B2/00`), `88F0F/88F1B/88FD4/8903B`
(automatic schedule computation function around `88E50`), and
`8BA17/8BA36` (another automatic schedule/dispatch function); V112 has
relocated callers `8D768`, `88CFC/88D08/88DC1/88E28`, and `8B949/8B968`.
A second store routine `8D0B2`/`8E842` (`868E5` call site) stores Gdes and
merged targets with the same 3C4@20 / 3C4@18 flag convention and must be
counted among writers. These automatic callers can overwrite the same Passive
state record; they are not additional documented Modbus menus.

**Initialization/reset and persistence.** `89CB3` (V120) and `89BC8` (V112)
run from the DS initialization sequence (`8F09E` / `8ED9E`). They set, among
other defaults: Gdes 0; U/+88000 and L/-88000 (`3C6@02/@04`); `P4=P5=0`;
`3C6@24/25/26=0`; V120 targets `3C2@36/@18=0` and V112 targets
`3C2@32/@2E=0`; packet enable `3C4@20=1`/`3C4@18=1`, count `3C4@22=1`/
`3C4@1A=1`; V120 `3C4@24/@26/@28=0`; V112 `3C4@1E/@1C/@20=0`; and clear
shared status flags. The resettable schema does **not** clear the schedule
handler/regulation state on each 0x1187 write or mode transition: only the
DS startup path explicitly resets these words. Consequently any internal
filter, counter, latch (`F26`), bound filter (`3C2@12/@2C` or
`3C2@0E/@12`) or derating factor survives schedule changes and mode
round-trips until its own branch updates it. No NVM persistence exists for
the Passive schedule or these DS states; only ARM timeout/mode fields persist
per §9.14.1.

#### 9.14.7 Exact schedule-handler semantics

Both parsers (`8DAE5`/`8D716`) decode five big-endian signed 32-bit fields
from the 20-byte payload into float registers `r0=Bup`, `r1=Blo`, `r2=Gdes`,
`r3=payload[4]`, `r4=payload[5]` and call the handler. The handlers differ:

* **V120 `8C5E8`**
  * Always clamps `Bup` and `Blo` to `[-88000,+88000]`; always stores
    `3C6@06 = clamp(payload[4], 0, 88000)` and `3C6@08 = payload[5]` (bit
    pattern as float). There is no clamp on `Gdes`.
  * If enable byte `3C4@20 == 1`: writes `3C6@00 = Gdes`, then stores
    `3C2@36 = clamp(Bup)` and `3C2@18 = clamp(Blo)`; computes
    `abs(Gdes + 3C2@14) > 9.0` and updates bit 3 of `3DF@38` accordingly
    (`>9` sets bit 3, `<=9` clears it).
  * If `3C4@20 == 0`: writes `3C6@00 = 0`; reconstructs `3DF@38` preserving
    its other bits while setting bit 3 from `3DF@39` bit 2; if the two bytes
    `3C5@1A/1B` (`F15A/F15B`) are both zero it
    restores `3C2@18 = previous 3C2@1C` and `3C2@36 = previous 3C2@16`.
    Otherwise it executes `maxf32` merges. Because the code zeroes `r0` at
    `8C61E` and then executes `mov32 r0h,r1h` at `8C63B`, the static result is
    `3C2@18 = max(Blo, previous 3C2@1C)` and
    `3C2@36 = max(Blo, previous 3C2@16)` — both merges use the clamped
    **Blo** input, not Bup. This is a verified instruction-level asymmetry
    and should not be silently replaced by assumed intent.
  * If `3C4@20 > 1`: `P4/P5` are stored but Gdes and both targets are left
    unchanged (branch at `8C61D` jumps to end).
* **V112 `8DC73`**
  * Always stores `3C6@00 = Gdes` first, before any enable check; clamps
    `Bup`/`Blo` to `[-88000,+88000]`; stores `P4=clamp(payload[4],0,88000)`
    and `P5=payload[5]`.
  * If enable `3C4@18 == 1`: stores `3C2@32 = clamp(Bup)`,
    `3C2@2E = clamp(Blo)`.
  * If `3C4@18 == 0`: stores the two targets only when `3C5@1A` or
    `3C5@1B` is nonzero; if both are zero it leaves the previous targets
    untouched. It does **not** force `Gdes=0`, does **not** update a
    `3DF@38` bit, and does **not** contain the V120 previous-value copy path.
  * For enable values other than 0 or 1, the code branches to return after
    storing Gdes/P4/P5; targets are not updated. Only enable 0 enters the
    `F15A` fallback check/stores.
* The V120 `3DF@38` bit 3 status and the different flag-0 merge/Gdes
  semantics are the only handler-level divergences in the normal enable=1
  path; in the commonly observed Passive enable=1 state both handlers store
  the same three values (`Gdes`, clamped Bup, clamped Blo) into relocated
  addresses. The large behavioral divergence is in the regulation functions.

#### 9.14.8 Exact regulation equations (V120 `87BA5`, V112 `88507`)

Constants verified from the FPU encodings: ramp gain `0.7` (`3F333333`),
filter gain `0.05` (`3D4CCCCD`), derating step `0.002` (`3B03126F`), bounds
`±88000` (`C7ABE000`/`47ABE000`), slew limit `445` (`43DE8000`), small
threshold `9 W` (`41100000`), deadband `±200 W` (`4348`/`C348`), counters
`500` and `600`, update divider `5/50` (50 when `3C5@22 bit6` set, else 5), packet LPF `0.059` (`3D71A9FC`),
state-difference gains `0.340168` (`3EAE2A80`) and `0.329598` (`3EA8C112`),
and V112 scaling `1.065`/lower clamp `-200` (`F15A` path).

Let `g=Gdes`, `P4=3C6@06=0`, `P5=3C6@08=0` in the Passive `B2/00` frame,
`U/L` be the schedule ramps, and use the DS feedback inputs
`x=3B7@00`, `y=3B7@02`, `z=3B7@06`, `w=3B7@08`, `b=3BD@16`, `c=3BD@18`,
`d=3C4@2A` (V120), `e=3C4@28` (V120) / `3C4@20` (V112),
`H=3C2@14` (V120) or `3C2@30` (V112).

**V120 `87BA5` per control pass:**

1. Ramps:
   `U ← U + 0.7(Tup − U)`; `L ← L + 0.7(Tlo − L)` (targets from §9.14.7).
2. Two filters:
   `F30 ← F30 + 0.05((y − d − c) − F30)`;
   `F32 ← F32 + 0.05((w − max(0, z + x − y)) − F32)`.
3. `r0 = P4`, or `max(P4, F32)` if bit2 of `3CD@3C` is set; `r1 = F30`.
4. If `3C4@20 == 1`, hysteresis/deadband logic (exact branch order
   `87c20-87c5c`):
   * If `r1 < 0`: A if `r1 > P5+200`; otherwise continue to L2e.
     If `r1 >= 0`: continue directly to L2e.
   * L2e: if `r1 < r0−200` and `r1 > 0` → A; otherwise L38.
   * L38: if `r1 > r0` → B; else if `r1 >= P5` → no change; else B.
   * A: `@07++`, `@0D←0`; **only when the incremented `@07 > 500`** clamp
     `@07←500` and write `3C6@26←1`.
   * B: `@0D++`, `@07←0`; only when the incremented `@0D > 500` clamp
     `@0D←500` and write `3C6@26←0`.
   * Thus F26 is not updated on a single branch hit; it changes on the 501st
     consecutive pass in that branch (and stays clamped/updated thereafter
     while the same branch continues).
   * If enable ≠1 the block is skipped (counters/flag retain state).
5. Base target `Z=3C2@28`:
   * if `r1 > 0` and `r0 > 100`: `@0C++`, `@08=@0A=0`; only when the
     incremented `@0C > 600` clamp `@0C←600` and set `Z = min(g, −r0)`.
   * else if `r1 < 0` and `P5 < −100`: `@0A++`, `@08=@0C=0`; only when the
     incremented `@0A > 600` clamp `@0A←600` and set `Z = max(g, −P5)`.
   * else: `@08++`, `@0A=@0C=0`; only when the incremented `@08 > 600` clamp
     `@08←600` and set `Z = g + H`, or if `3C4@22 > 1` and `3DF@36 bit4`
     is set, `Z = max(g + H, H + 3B7@04)`.
   * Before the >600 threshold `Z` retains its previous value.
6. Divider `@09`: `period = 50` if `3C5@22 bit6` set else `5`. Each pass
   `@09++`; if `@09 < period` skip the sum update, otherwise reset `@09=0`
   and update `Q = Z + (y − x) + b + e` (`3C2@34`). The slew-limited
   `3C2@24` follows `Q` with maximum step `±445` **every pass**
   (`<Q−445` adds 445, `>Q+445` subtracts 445, otherwise sets to `Q`).
7. Clamp/scale and offset:
   * `scale =` if `3C4@20=1` and `3C4@22>1`: (`g` if `3DF@37 bit15` set,
     else `3C4@22 × 3E6@08`); otherwise `0.1 × 3E6@08`.
   * `A3C = clamp(Z + y, −scale, +scale)` (`3C2@3C`, old value saved).
   * `base = R24 + x − b − e` (`R24=3C2@24`, `e=3C4@28`).
   * `R1E = clamp(R1E_old + 0.340168×A3C − 0.329598×A3C_old,
     base−scale, base+scale)` (`3C2@1E`).
   * `3C4@24 ← 3C4@24 + 0.059((R24 + R1E) − 3C4@24)` (one-pole LPF).
   * Helper argument: if `3C4@22 > 1` or `3C4@20 == 0` use `3C4@26`;
     otherwise use `R24 + R1E`.
8. Helper `8AF8C` bounds:
   * Select upper/lower sources: if `3C5@22 bit9` set → both `+88000`;
     else if `bit7` set or `3C5@1E/1F` (`F15E`) nonzero → per-channel
     loop/array sum (upper `+88000`, lower capped sum); else if
     `3C6@26 != 0` → both `0`; else if `3C2@38 ==0` or
     `3E9@38 !=0` or `L > 0.9` → upper `U`, lower `L`; else
     upper `+3E6@08`, lower `−3E6@08`.
   * Ramp internal bounds `B_up ← B_up + 0.7(source_up−B_up)`,
     `B_lo ← B_lo + 0.7(source_lo−B_lo)` (`3C2@12/@2C`), and output
     `H = clamp(arg, B_lo, B_up)`.
9. Factor helper `8C6FE`: input is `−H`. It may force `factor
   (3C2@20)=1` and pass the input through when `3C2@38==0` or
   `3C5@22 bit7/bit9` or `3E9@38` set. Otherwise:
   * if `b <= |y−x|` and `L <= 0.9`, replace the value with
     `−b` when `b<=100` else `−100`; otherwise keep the input;
   * increment factor by `+0.002` if `b>=300` or `L>=0.9` or
     `x>=-0.01` or `x<=-100`; decrement by `−0.002` only when
     `b<300`, `L<0.9`, and `−100<x<−0.01`; clamp factor `[0,1]`;
   * output `factor × value`.
10. Final allocation routine `876AA` receives that output and writes
    `3CF@26/@28` plus per-channel records (full converter/PWM mapping not
    symbolically proven). The caller then updates `3B7@2E/@2F`: if
    `3C2@38 != 0`, bits7/9 of `3C5@22` are clear and `3E9@38 == 0` it sets
    both bytes to `1`; otherwise it tests H (`r4` saved before the calls):
    H<0 → `(0,1)`, else `b>H` → `(1,1)`, else `(1,0)`.

**V112 `88507` per control pass (relocated state names):**

1. Ramps `U` (`3C6@02`) from `3C2@32` and `L` (`3C6@04`) from `3C2@2E`
   with gain `0.7`.
2. One filter only: `F2C ← F2C + 0.05((y − c) − F2C)` (`3C2@2C`); no
   `3C4@2A`, `z`, `w` or second filter term.
3. `r1=F2C`; hysteresis/deadband block using `P4/P5` (exact branch
   order `8854e-88581`):
   * A if `r1 < P4` and `r1 > P5+200`; B if `r1 > P4` or `r1 < P5`;
     otherwise no change.
   * A: `@05++`, `@06=0`; when incremented `@05 > 500` clamp `@05←500`
     and set `3C6@26←1`.
   * B: `@06++`, `@05=0`; when incremented `@06 > 500` clamp `@06←500`
     and clear `3C6@26←0`.
   * With Passive `P4=P5=0`, A is unreachable; B increments @06 and after
     >500 passes clears `F26` (already zero after reset), so `F26` remains
     0 while these values persist.
4. Base target `Z=3C2@26` (exact `88583-885d1`):
   * if `r1 > 0` and `P4 > 100`: `Z = min(g, −P4)` immediately every pass
     (no dwell counter);
   * else if `r1 < 0` and `P5 < −100`: `@0C++`, `@09=0`; only when
     incremented `@0C > 600` clamp `@0C←600` and set `Z = max(g, −P5)`;
   * else: `@09++`, `@0C=0`; only when incremented `@09 > 600` clamp
     `@09←600` and set `Z = g + H` (`H=3C2@30`).
   * In Passive (`P4=P5=0`) the first two branches are inactive; both signs
     of `r1` use the `@09` middle branch and `Z = g + 3C2@30` after >600
     passes. There is no V120 `3B7@04`/`3DF@36 bit4` term here.
5. Divider `@0B`: `period = 50` if `3C5@22 bit6` set else `5`. Each pass
   `@0B++`; if `@0B < period` skip the sum update, otherwise reset `@0B=0`
   and update `3C2@28 = Z + (y−x) + b + 3C4@20`. Slew-limited `3C2@20`
   follows `3C2@28` by `±445` every pass.
6. Scale: if `3C4@18==1` and count `3C4@1A > 1`: `g` if `3DE@38 bit15`
   else `count × 3E5@08`; otherwise `0.1 × 3E5@08`.
   `A24 = clamp(Z + y, ±scale)` (`3C2@24`; old value is saved before
   overwrite).
7. `base = 3C2@20 − b`; `F14 = clamp(F14_old + 0.340168×A24 −
   0.329598×A24_old, base−scale, base+scale)` (`3C2@14`). The caller then
   writes packet-accounting `3C4@1C` as: if enable==1 and count>1 →
   `(3C2@20+F14) / count`; else if enable!=0 → `3C2@20+F14`; else
   `3C4@1E`. There is no V120-style `3C4@24` 0.059 LPF state and helper
   argument is always `3C2@20 + F14`.
8. Helper `8AF50` uses the same bound-filter logic with relocated states
   (`3C2@0E` upper, `3C2@12` lower) and sources: `3C5@22 bit9` →
   both `+88000`; else `bit7` or `3C5@1E/1F` (`F15E`) → per-channel
   array/loop sum; else `3C6@26 != 0` → both `0`; else `3C2@2A==0` or
   `3E8@38 != 0` or `L > 0.9` → `U/L`; else `±3E5@08`. It ramps the two
   bound states by 0.7 toward those sources and returns `H =
   clamp(arg, B_lo, B_up)`.
9. V112 then computes `3B7@26 = −(H − b) = b − H`; if negative multiply
   by `1.065`; if `3C5@1A/1B` (`F15A`) nonzero clamp `min(3B7@26, −200)`.
   Then it calls factor helper `8C3DC` with `−H` using the same factor
   gate/±0.002 step/`[0,1]` clamp but state `3C2@16`, flag `3C2@2A`, and
   `3E8@38` (value replacement gate uses `L<=0.9`; increment gate uses
   `L>=0.9`; increment if `b>=300`, `x>=-0.01` or `x<=-100`, else decrement
   when `-100<x<-0.01`).
10. Final allocation routine `87BEB` receives that result and writes
    `3CE@26/@28`, per-channel records, and updates `3B7@28/@29`. Its caller
    then executes post-code `886eb-88727`: if `3C2@2A != 0`, bits7/9 of
    `3C5@22` are clear and `3E8@38 == 0`, it sets `3B7@28=1,@29=1` (and,
    only when `L<0.9`, also overwrites `3B7@26 = -1.0`); otherwise it
    compares H: H<0 → `(0,1)`, else `b>H` → `(1,1)`, else `(1,0)`. Full converter/PWM
    mapping is not symbolically proven.

**Verified structural differences that can change low-power behavior:**
V120 has two feedback filters (`F30=0.05(y−d−c)`, `F32=0.05(w−max(0,z+x−y))`)
plus an extra `3C4@24` 0.059 LPF; V112 has only one `F2C=0.05(y−c)`
filter and writes a `3C4@1C` accounting word. Both update their sum target
on a 5/50 divider (50 if `3C5@22 bit6` set else 5; counter `3C2@09` V120,
`3C2@0B` V112), with slew (`±445`) applied every pass afterward. V120 uses
a different offset recurrence (`R24+x−b−e` versus V112 `R20−b`) and
conditional helper argument (`3C4@26` when count>1 or enable=0; otherwise
`R24+R1e`) versus V112 always `R20+F14`. V120 `Z` can take immediate
`min(g,−P4)` after the >600 dwell and an `H+3B7@04` packet branch
(count>1 and `3DF@36 bit4`); V112 has an immediate `P4>100` branch and
otherwise in Passive reduces to `Z=g+3C2@30` after the >600 dwell. V120's
hysteresis branch includes `r0=max(P4,F32)` when `3CD@3C bit2` is set and
an extra `0<r1<r0−200` A path; V112 uses the simpler `r1<P4 &&
r1>P5+200` / `r1>P4 || r1<P5` branches. V112 has the extra `3B7@26`
error/scale/clamp and post-allocation override state. Both use count `>1`
for the count-scaled/bit15 scale branch (count 0/1 uses `0.1×` source), the
same `±445` slew, `±88000` bound ramps, `0.05` feedback filters, `0.002`
derating step, 500/600 counters with > threshold update semantics, but at
different addresses and with different gating terms.

#### 9.14.9 PCC/DM feedback processing and source attribution

The DS does not read Modbus PCC/telemetry registers. Its regulation inputs
come from two internal paths:

1. **DM→DS `0x4D03` mailbox parser** (`88B02` V120 / `88B0B` V112). The DM
   builder `8E782` / `8E958` writes a packet starting at `102C0` / `?`
   containing flags and signed/unsigned fields; the DS parser checks the
   checksum/tag and dispatches on mailbox byte `0x16` (V120) / `0x16`
   (V112) into modes 0–3. In mode 0 it writes:
   * `3B7@0A/@0C/@0E` = `0.1 × int16(...)`; `3B7@10` = `int16(...)`;
     `3B7@08` = `10 × int16(offset 0x0E)`; `3B7@00` = `10 × int16(offset
     0x11)`; `3B7@02` = `10 × int16(offset 0x12)`; `3B7@06` = `10 ×
     int16(offset 0x13)`; `3B7@12` = `uint16(offset 0x14)`; `3B6@03/@02`
     flags and `3DF@32/36/37/39` bytes; then calls `8F7AB` (V112 `8F152`)
     which stores bit0/bit1/count into `3C4@20/@21/@22` (V112
     `3C4@18/@19/@1A`) and four limits/state words into `3C4@26/@28/@2A`
     and (when enable=0) `3C2@16/@1C` (V112 `3C4@1E/@20/@22` and
     `3C2@32/@2E`). Modes 1/2/3 write other scaled `3E5/3E6` and
     `3B7@04`/`3B7@12`/`3B7@0A...` fields; they are additional state
     writers, not merely read-only telemetry. The DM mailbox itself is
     built from DM internal measurements/control states; its exact
     physical boundary (grid vs LOAD/EPS vs internal P2) is not proven by
     the static trace (§9.13.2).
2. **DS internal phase/feedback loops.** `888F9`/`88731` (called by
   `876AA`/`87BEB` and other paths) computes 4-channel values from local
   tables and feedback, writing `3B7@00/@02/@04/@06/@08/@0A.../@12` and
   related `3C6@0C`/per-channel records in several branches. `8A3E6`/
   `8A737` updates `3C5`/`3C6@24/@25` mode/state flags; `884AF`/`87390`
   runs the mode/charge-direction state machine writing `3C6@24` and
   `3C5@00/@02/@04` etc. `8F780`/`8F183` exposes `3C6@02/@04` and status to
   consumers. Helper 8AF8C/8AF50 sums per-channel arrays at `3C5@06..15`
   and tests `3C5@1A/@1B/@1E` flags; these flags are written by `8A3E6`/
   `8A737`/`88B02`/`884AF` paths.

*Consequence:* "PCC feedback" in the battery controller cannot be equated
to the Modbus PCC words `0x0488`/`0x0493...` or to the DM P2 value without
further evidence. The DS uses mailbox fields and local feedback (`3B7`,
`3BD`, `3C4`), whose physical sign/scale and mapping to grid, LOAD/EPS or
internal sensing are unresolved. Any causal statement about the 10–50 W
difference must remain at the level of verified equations plus explicitly
labeled input assumptions. **Refinement (2026-12-21, §9.15):** the DS
mode-2 `0x4D03` path does reach `p45A@34/36/38`, but the DM builder for that
path reads `p3b7@2A/2C/2E`; those are 500-sample averages accumulated from
DM `p17@26/@28/@2A`, which combine **CHINT DTSU666 phase-power readings**
with an internal clamped `pf@06/3` term. They are therefore neither raw
forwarded CHINT registers nor purely internal corrected power; see §9.15 for
the exact decoder, slot sum, averaging and 10 W packet quantisation chain.

#### 9.14.10 State-transition diagrams (static, verified branches)

**V120 handler + regulation**

```
DS reset 89CB3: Gdes=0; U=+88000; L=-88000; P4=P5=0; targets=0;
                 enable 3C4@20=1; count 3C4@22=1; F26=0
B2/00 parse 8DAE5 -> handler 8C5E8:
  always: P4=clamp(field4,0,88000), P5=field5; clamp Bup/Blo ±88000
  enable==1 --> Gdes=r2; Tup=r0; Tlo=r1; status38.bit3 = |Gdes+3C2@14|>9
  enable==0 --> Gdes=0; if F15A==00: Tlo=old@1C,Tup=old@16
                 else: Tlo=max(Blo,old@1C), Tup=max(Blo,old@16)
  enable>1  --> P4/P5 only (no Gdes/target update)

regulation 87BA5 (each pass):
  [U,L ramp 0.7] -> [F30,F32 filters 0.05] -> [enable=1? deadband counters -> F26]
       -> [Z=3C2@28 dwell 600 selects min(g,-r0)/max(g,-P5)/g+H(+max packet)]
       -> (5/50 divider @09; 50 if bit6 else 5) Q=Z+(y-x)+b+e -> R24 slew ±445 every pass
       -> A3C=clamp(Z+y,±scale) -> R1e=clamp(old + 0.340168*A3C - 0.329598*A3C_old,
                                                base±scale) -> 3C4@24 LPF 0.059
       -> arg = (f>1 or en==0) ? 3C4@26 : R24+R1e
       -> helper 8AF8C: bounds ramp 0.7 toward U/L (or alternate flag branches)
          return clamp(arg,Blo,Bup)
       -> 8C6FE: factor 3C2@20 ±0.002/pass, gate B<300,L<0.9,-100<x<-0.01;
          multiply/replace bound, return
       -> 876AA: 4-channel allocation and output flags (3B7@2E/2F, 3CF@26/28)
```

**V112 handler + regulation**

```
DS reset 89BC8: Gdes=0; U=+88000; L=-88000; P4=P5=0; targets 3C2@32/@2E=0;
                 enable 3C4@18=1; count 3C4@1A=1; F26=0
B2/00 parse 8D716 -> handler 8DC73:
  always: Gdes=r2; P4=clamp(field4), P5=field5; clamp Bup/Blo
  enable==1 --> Tur=r0->3C2@32; Tlr=r1->3C2@2E
  enable==0 --> if F15A!=0 store targets; else retain previous targets
  (no forced Gdes=0, no V120 previous-value copy)

regulation 88507 (each pass):
  [U,L ramp 0.7] -> [F2c filter 0.05 on y-c] -> [P4/P5 hysteresis; Passive
  P4=P5=0 keeps F26=0] -> [Z=3C2@26 dwell 600 -> g+3C2@30 in Passive]
  -> (5/50 divider @0B; 50 if bit6 else 5) 3C2@28 = Z+(y-x)+b+3C4@20 -> R20 slew ±445 every pass
  -> A24=clamp(Z+y,±scale; count>1 rule)
  -> F14=clamp(old+0.340168*A24-0.329598*A24_old, (R20-b)±scale)
  -> arg=R20+F14
  -> helper 8AF50: bounds ramp 0.7 (state 3C2@0E/@12) -> H=clamp(arg)
  -> 3B7@26 = -(H-b), ×1.065 if negative, cap -200 if F15A; post-code may set -1.0 if flag2A/L<0.9
  -> factor 8C3DC (state 3C2@16; same ±0.002 gate) -> 87BEB allocation
     (3CE@26/28, 3B7@28/29)
```

#### 9.14.11 2026-12-19 command-sequence replay and offline simulation

The preserved control-audit snapshot for session
`bc71b485-ba6f-49b8-9e59-b0819d16f0a2` (2026-12-19 10:03:59–10:57:49 UTC)
contains 14 verified schedule/mode writes in this order: mode 3 with stored
`0/0/0`; schedules `0/50/200`, `0/15/200`, `10/15/200`, `10/30/200`,
`100/30/200`, `−53/30/200`, `400/30/200`, `0/100/200`, `0/320/400`,
`0/240/400`, `0/66/400`, `0/50/400`; then restore schedule `0/0/0` and
mode 0. The earlier 08:52 session wrote `0/50/400`, `0/60/400`,
`0/60/400` (Gdes 32), `0/60/400`, `0/136/400`, `0/100/400`, then restored;
the 14:49 session (PV ~190 W) replayed `0/50/400`, `0/50/200`, `0/100/200`,
`0/100/400`, `0/50/400`, restore.

Offline replay was executed only against the transcribed static models
(`/tmp/opencode/simulate_ds_passive.py`, not repository code) with:
enable=1, P4=P5=0, reset initial state, and either (a) all feedback inputs
zero or (b) an explicitly synthetic nonzero feedback tuple (`x=-10, y=5,
b=50`, other terms 0) to exercise state branches. Because the DS control-pass
rate is not statically established, replay was performed in control passes
(1000 per command phase in the included sequence) rather than claiming
seconds.

Verified replay observations:

* For every schedule command in the list, both handler models store the same
  effective schedule values (`g`, `Tup`, `Tlo`) at their respective
  addresses; U/L ramps converge to the written bounds in both variants.
  The 0/320/400 trigger and later 0/50/400 write leave U/L and Gdes at the
  same final values in both models.
* With zero feedback, both variants return `final_arg=0`; the internal
  filters differ (`V120 F30=0,F32=0` vs `V112 F2c=0`) and the two
  relocated 5/50 update counters run independently. With the synthetic
  nonzero feedback, the two models reach different internal states and
  outputs (V120 `final_arg=-70`, V112 `-80` at the tested parameters),
  demonstrating that the remapped state and packet gating equations
  are not behaviorally equivalent even in a simple same-input check.
* Replay of the same final command `0/50/400` reached directly from reset
  versus through `0/320/400` produced identical steady-state values after
  3000 passes under the tested constant synthetic nonzero input. Thus each model's
  exponential ramps, filters and counters settle when inputs/flags are held
  constant; the preserved experimental difference between ARI S1 (+10.8 W)
  and L12 (+50 W) at identical `0/50/400` cannot be explained solely by
  these slow linear states with constant inputs. It requires a persistent
  difference in at least one gating/feedback input (e.g. `3C4` packet
  mode/fields, `3C5@22` flag bits, `3C6@26`/`3C2@38`/`3C2@2A` branch flags,
  `3B7`/`3BD` feedback, or the physical plant) or a latched branch that the
  replay did not switch off. Any explanation naming a specific latch without
  measuring those internal inputs would be speculation.
* Handler-only replay also verifies a concrete reporting/state difference:
  with flag=0 and `F15A` nonzero, V120 overwrites both targets with
  `max(Blo, previous)` (the zeroed-r0 asymmetry) while V112 stores
  `Bup`/`Blo` directly and always stores Gdes regardless of flag; with
  `F15A=0`, V112 leaves targets untouched and still updates Gdes, whereas
  V120 restores previous targets and forces Gdes=0.

How to make the remaining replay decisive: capture or infer the runtime
values of `3C4@20/@22`, `3C4@26/@28/@2A`, `3C5@22` bits, `3C6@26`,
`3DF`/`3E8`/`3E9` status flags and `3B7/3BD` feedback, or perform a read-only
passive capture
of the internal DSP serial/mailbox path if physically accessible; otherwise
use independently measured AC/DC boundary data as in the existing
energy-balance plan and do not claim a unique firmware cause.

#### 9.14.12 Documented influences and no configurable algorithm selector

The extended trace confirms the §9.14.4 conclusion: no reviewed documented
Modbus register or menu field selects the V120 vs V112 DS regulation law.
Newly confirmed influences are internal rather than Modbus settings:

* `3C4@20`/`3C4@18` enable flag, `3C4@22`/`3C4@1A` count, and the
  `3C4@26/@28/@2A` (V120) / `3C4@1E/@20/@22` (V112) mailbox fields are
  written by the DM→DS mode-0 packet and switch handler/regulation branches
  (Gdes zeroing/force, scale source, target bounds, helper argument and
  previous-target merge). No reviewed Modbus write path reaches these fields
  directly; they can change under DM internal modes or updates.
* `3C5@22` bits 4–15 (bit6 divider period; bits7/9 alternate helper/scale
  branches), `3C5@1A/@1B` (`F15A` handler fallback / V112 `3B7@26` clamp),
  `3C5@1E/@1F` (`F15E` helper per-channel array path), `3C6@24/@25`,
  `3C2@38`/`3C2@2A`,
  `3DF@36/@38`, `3DE@38`, `3CD@3C bit2`, `3E8/3E9@38` select alternate
  helper/scale/error paths and are written by DS state/mode functions, not
  a documented user register.
* `3B7` feedback terms are written by the DM mailbox parser and DS channel
  loops. `3BD@16`/`3BD@18` are written in DS `8A502` (V120) / `8A40F`
  (V112) from per-channel DS state structs (`0xF440`/`0xF400` state,
  `0xEF46[i]` values) through helpers `8EBF7`/`8F9F0` (V120) or
  `8E8BA`/`8F704` (V112); `3BD@16` is the `b` term in V112 `3B7@26` and
  both enter regulation branches. Their physical mapping and runtime values
  remain unproven; exact structural derivation is in §9.15.
* The only user-facing influences remain Passive mode `0x1110=3`, schedule
  `0x1187/6` (Gdes/Blo/Bup), timeout `0x1184/2` and the unrelated ARM
  control registers already classified in §9.14.1/4; none changes the DS
  code path.
* Firmware constants (`0.7`, `0.05`, `0.002`, 500/600 counters, 445 slew,
  `±88000`, etc.) are fixed in code; no non-reviewed menu/EEPROM selector
  was found. A firmware migration or manufacturer-provided DS equation/state
  definition remains the only documented route to the V112 behavior.

**Updated evidence classification for §9.14.6–§9.14.12.** *Verified static:*
complete core state address map and direct writers/readers listed above;
handler exact flag-0/1 semantics including V120 asymmetric `max(Blo,..)`
merge and V112 unconditional Gdes; reset values and absence of per-command
reset; exact V120/V112 ramp, filter, counter, slew, clamp, offset, helper
bound and derate-factor equations and thresholds; mode-0 mailbox parser
branch fields and additional handler call sites; offline replay under the
stated assumptions and the fact that each model converges to a
history-independent steady state for constant inputs/flags (while V120 and
V112 internal states and factor outputs still differ from each other). *Probable inference:* internal state/filter roles and
packet fields are power/current-control intermediates; the 0x340168/0x329598
rounding constants are filter corrections; the final routines allocate
battery/phase commands. *Unproven:* physical identity/sign/scale of each
`3B7/3BD/3C4` feedback field, exact DS pass rate/timing, exact runtime flag
values in historical Passive windows, causal attribution of any specific
branch to the observed 10–50 W non-repeatability or Labor/ARI difference,
and physical converter/PWM mapping.

### 9.15 DM mailbox modes, CHINT-derived PCC feedback, `3B7@26` and `3BD` channel sums (2026-12-21)

This section records the follow-up static trace of the DM→DS mailbox, the
DM CHINT meter master/decoder and the DS `3BD` helpers. All addresses are
C28x disassembly word addresses as in §9.10–§9.14; no device was contacted
and all feedback examples below are synthetic.

#### 9.15.1 DM→DS `0x4D03` packet modes and buffers

* **Builders / parsers / dispatch.** V120 DM builder `8E782` and V112 DM
  builder `8E958` build the `0x4D03` packet read by DS `88B02` (V120) and
  `88B0B` (V112). Word `0x16` is the mode byte; DM cycles it `0→1→2→3`
  from `p262@0D` (V120) / `p409@33` (V112). The DS input/output mailbox
  buffers are swapped between builds: V120 input `0x11600`, output
  `0x11640`; V112 input `0x11640`, output `0x11600`. Both parsers validate
  the checksum/tag (checksum word `0x27`, tag `0x4D03`) before dispatch.
* **Mode 0.** Writes the feedback/control field group `3B7@06/@08/@0A/@0C/
  @16/@00/@02/@04/@0E`, `3CC@3E`, `3DF@32/36/37/39` and calls `8F7AB`
  (V112 `8F152`), which writes `3C4@20/@21/@22` (V112 `3C4@18/@19/@1A`) and
  `3C4@26/@28/@2A` (V112 `3C4@1E/@20/@22`); when enable is 0 it also writes
  `3C2@16/@1C` (V112 `3C2@32/@2E`). The numerous mode-0 prefix differences
  between V120 and V112 were listed in §9.14.7–§9.14.8 and were not all
  re-classified physically.
* **Mode 1.** Copies the mode words into the DS `3E5`/`3E4` pages: V120
  words `0x17..0x21` → `3E5@24..2E`; V112 words `0x17..0x20` →
  `3E4@1A..23`.
* **Mode 2 (PCC/telemetry feedback).** DM words are:
  `0x17..0x19 = uint16(1000 × pf@2E/30/32)`;
  `0x1A..0x1C = i16(p17@16/18/1A)`;
  `0x1D..0x1F = i16(0.1 × p3B7@2A/2C/2E)`;
  V120 additionally packs two 32-bit values at words `0x20/0x21` and
  `0x22/0x23` (high word then low word, from `94277`/`9428B`). DS writes the
  scaled unsigned fields to `3B8@20/22/24`; it writes `3B7@14/16/18` (V112
  `3B7@10/12/14`) from words `0x1A..0x1C`; and it writes
  **`p45A@34/36/38 = 10 × i16(word 0x1D/0x1E/0x1F)`** (V120 `88C82..88C99`,
  V112 `88C70..88C87`). V120 also unpacks the 32-bit words into
  `3B7@1A/@1C`; V112 mode 2 has no such 32-bit write. Thus the `p45A` phase
  values are 10 W-quantised (`i16(0.1 × p3B7)` then ×10), not a direct raw
  register forward.
* **Mode 3.** Writes a raw uint16 (`0x17`) to `3C2@14` (V120) / `3C2@30`
  (V112), three `i16 × 0.01` fields (`0x18..0x1A`) to
  `p45B@10/@12/@14`, and V120 additionally word `0x1B` to `3B7@04`; V112 has
  no word `0x1B` write.

*Consequence:* mode 2 is not a read-only telemetry mirror. It writes DS
feedback (`3B7`, `3B8`, `p45A`) and must be included in any state/flag
comparison of V120/V112, but its exact mapping to grid vs LOAD/EPS vs
internal metering remains physically unproven.

#### 9.15.2 DM is the CHINT DTSU666 master; decoder and PCC accumulation

The Modbus RTU master for the CHINT meter lives in the **DM** firmware
(`ESHV_DM.bin`), not in ARM:

* **Transport setup.** V120 DM `9237C` initializes channel 1 TX buffer
  `0x1001E`, RX buffer `0x100C0`, callback `0x9429F`, length `0x80`;
  `93C61` initializes channel 0 DSP frame buffers `0xFD40`/`0xFEC0`.
  Request builder `930FF` emits FC03/FC04 frames: byte 0 slave address
  `@p1F@0D+1`, byte 1 function `3/4`, bytes 2–3 register address `AH`
  big-endian, bytes 4–5 count `XAR4` big-endian, bytes 6–7 CRC16 from table
  `939F3`/`9B71C`/`9B81C`; queues channel 1 via `9306D`. Response reader
  `901F7` checks response length/address/CRC, copies payload bytes, and has
  an `AA AA BB BB` special branch when `@p262@11==1`.
* **Scheduler.** V120 `8D570` queues `0x0006` count 2 (identifier/ratios),
  then `0x200C` count `0x16` (22 registers = 11 big-endian F32 values);
  state 2/4 use `0x000C` count `0x18` (`8E5FC`) and `0x080C` count `0x16`
  (`8F775`); retry counter `0x1000F` caps at 3. V112 has the equivalent
  request family in its scheduler around `8D716`; V120 is the fully
  instruction-verified decode below, and V112 auxiliary parser addresses
  remain a follow-up item.
* **Identity/ratio read `0x0006` count 2.** Parser `8D998` reads two I16
  words: `IrAt` (CT ratio) is stored as float at `0x10040[slot]`;
  `UrAt` (PT ratio) is stored as `0.1 × UrAt` at `0x7E0[slot]`.
* **Full read `0x200C` count 22 (`0x16`) — 11 big-endian F32 fields in
  order `Ia, Ib, Ic, Pt, Pa, Pb, Pc, Qt, Qa, Qb, Qc`.** Parser `8D998`
  decodes four values with scale `0.001 × IrAt` (`Ia, Ib, Ic, Pt`) and seven
  values with scale `0.1 × IrAt × (0.1 × UrAt) = 0.01 × IrAt × UrAt`
  (`Pa, Pb, Pc, Qt, Qa, Qb, Qc`). `Pt` and `Qt` are decoded but not consumed
  by the downstream `91726`/`90663`/`89952` calls. The two meter slots are
  selected by `p1F@15` (`0`/`1`); each per-field array has two slots and the
  `p16`/`p17` fields are sums over both slots.
* **Current/rational path `91726`.** Takes `al = p1F@15`, `r0=Ia`,
  `r1=Ib`, `r2=Ic`; writes per-slot arrays `3D8`/`3DC`/`3D0`; if
  `p18@11` is mode 3 or 7 it zeroes `p16@36/38/3A` instead; otherwise
  `p16@36 = sum(slot 3D8)`, `p16@38 = sum(slot 3DC)`, and
  `p16@3A = sum(slot 3D0)`.
* **Active-power path `90663`.** Takes `al = p1F@15`, `r0=Pa`, `r1=Pb`,
  `r2=Pc`; writes per-slot arrays `3D4`/`3E4`/`3E0`. It also reads internal
  DM `pf@06` (`0x3C6`, written by the clamped routine ending at `940E8`;
  clamp constants are approximately ±300) and computes:
  * `p17@26 = sum(slot 3D4) + (1/3) × pf@06`
  * `p17@28 = sum(slot 3E4) + (1/3) × pf@06`
  * `p17@2A = sum(slot 3E0) + (1/3) × pf@06`
  * `p17@2C = sum(all six slots) + pf@06`
  Mode `p18@11 == 3` or `7` zeroes `p17@26/28/2A/2C`.
* **Additional phase calculation `89952`.** Consumes `Pa,Pb,Pc,Qa,Qb,Qc`
  plus the internal arrays and writes `p3E3@00/04/08` (and related internal
  quantities); it is not on the `p45A` derivation below. Its exact physical
  role was not needed for this conclusion and remains unproven.
* **Accumulation/average to `p45A`.** V120 accumulator `8BABC` adds
  `p17@26 → p3B6@1A`, `p17@28 → p3B6@1C`, `p17@2A → p3B6@1E` and
  `p16`/other terms to other `p3B6`/`p3B7` fields, increments the 500-sample
  count (`p3B8@20`), and calls average routine `8D0DE` at ≥500; `8D0DE`
  scales `p3B6` by `1/count`, so V120 `p3B7@2A/2C/2E` are the 500-sample
  averages of `p3B6@1A/1C/1E`, and V120 mode 2 (`8BE7A`) sends
  `i16(0.1 × p3B7@2A/2C/2E)` to packet words `0x1D..0x1F`.
  **Correction (2026-12-22, verified by §9.16.2):** V112 uses different
  field addresses. V112 accumulator `8BA63` adds `p17@24/26/28` to
  `p3B6@14/16/18`; average `8CBF7` writes `p3B7@1E/20/22`; mode-2 helper
  `8C5A8` (branch `8C5EF`) sends `i16(0.1 × p3B7@1E/20/22)` to packet words
  `0x1D..0x1F`. DS `88B02`/`88B0B` mode 2 then writes
  `p45A@34/36/38 = 10 × i16(word)` in both builds (×10 → 10 W steps).
  V112 also accumulates `CALL(0x93804)` into `p3B6@1A` (separate total path
  `p35F@2E`, gated by `p35F@1B`), not into the phase `p45A` fields.

*Consequence:* the reported DM/DS phase power path is **mixed**: it contains
both CHINT-decoded phase-power samples and the internal clamped `pf@06/0C`
term, averaged over a 500-sample window and quantised to 10 W at the packet
boundary. It is not a pure internal corrected-power value and not a raw
CHINT register forward. **Update (2026-12-22):** §9.16.1 proves
`pf@06/0C` is the ARM-configured PCC power bias (`0x1069`), and §9.16.2
shows `p45A@34/36/38` is consumed by the DS reporting path, not by the
`87BA5`/`88507` battery-regulation input equations.

#### 9.15.3 Verified `3B7@26` and `0x5303` residual path

* **V120.** `3B7@26` is reset/written to `25.0` at `8A179` and used in a
  threshold/filter at `896BA`; it is not the V112 residual. V120 DS `0x5303`
  builder `8B7EB` writes packet word `0x14 = 0` explicitly, and the V120 DM
  parser ignores it. `p1C@26` exists in V120 DM too but is a local DM
  limit-control variable unrelated to DS.
* **V112.** DS reset clears `3B7@26` at `8A074`. Regulation `88507` computes
  it at `886C1..886C9` as **`3B7@26 = b − H`**, where `b = 3BD@16` (read at
  `886C1`) and `H` is the helper-bound result from `8AF50`. Negative values
  are multiplied by `1.065` (`3F8851EC`, `886CE..886D7`); if `F15A` is
  nonzero the value is clamped to at most `−200` (`886D9..`). The post-code
  at `886EB..88727` sets `3B7@28/@29` and may force `3B7@26 = −1.0` when
  `3C2@2A != 0`, `3C5@22` bits 7/9 are clear, `3E8@38 == 0`, and
  `L < 0.9`.
* **V112 `0x5303` builder `8B026` / DM parser `8B06E`.** Builder word
  `0x14` is `0` if `p3DE@36` bit 3 is set; else `0xFFFF` if
  `−10 < 3B7@26 < 0`; else `i16(0.1 × 3B7@26)`. DM parser at
  `8B153..8B15A` does `p1C@26 = 10 × i16(word 0x14)` (so sentinel `0xFFFF`
  → `−10.0`), and `898E0` uses `p1C@26` in a min/max limit clamp with
  `±0.02` thresholds that propagates into `p1C@14/@16`. Thus V112 has a
  verified DS→DM residual/limit channel with a sentinel encoding that V120
  lacks at this location.

#### 9.15.4 Structural origin of `3BD@16/@18` (per-channel helper sums)

* **Builder functions.** V120 DS `8A502` and V112 DS `8A40F` normalize and
  combine three product terms into `3BD@10/@12/@14`:
  * V120: `(1/count) × (p3C1@10 × p3E9@2C)`,
    `(1/count) × (p3C1@12 × p3E9@2E)`,
    `(1/count) × (p3C1@14 × p3E9@30)`;
  * V112: same forms with `p3E8@2C/@2E/@30`.
  `3BD@0E` is `0` when `3BD@14 == 0`, otherwise `3BD@10 + 3BD@12 + 3BD@14`.
  The builder then writes `3BD@16 = helper_A()` and `3BD@18 = helper_B()`.
* **Helper `3BD@16`** (`8EBF7` V120 / `8E8BA` V112): loops four 64-word
  channel structs at `0xF440` (V120) or `0xF400` (V112), state byte at
  `+0x3F`, substate at `+0x3E`, value `0xEF46[i]`. It includes a channel only
  when state is `1` or `2`, or state is `5` with substate `1`, **and**
  `0xEF46[i] > 0`; it returns the sum of included values.
* **Helper `3BD@18`** (`8F9F0` V120 / `8F704` V112): same four structs,
  includes state `3` or `4`, or state `5` with substate `2`, and sums
  `0xEF46[i]` **without** a sign filter.
* **Regulation consumers.** Both values are read in the DS regulation
  functions: V120 `87BA5` uses `3BD@18` in the filtered/ramp path and
  `3BD@16` in the `3C2@34` sum, the `3C2@3C`/factor branch and the
  `3B7@2E/@2F` post-allocation flag decision; V112 `88507` uses `3BD@18`
  in the filter `3C2@2C` and `3BD@16` in the `3C2@28` sum, the factor/scale
  branch, the residual `3B7@26`, and the `3B7@28/@29` post-allocation flag
  decision.
* **Physical identity.** `0xEF46[i]` and the per-channel state/substate
  values are DS internal channel/allocator state, not documented Modbus
  registers; their physical sign/scale and the meaning of the four state
  values remain unproven. What is verified is that they can discontinuously
  toggle `3BD@16` (including by sign/state filtering) without any Modbus
  schedule change.

#### 9.15.5 Extended offline simulation (hypothesis falsification, not calibration)

`/tmp/opencode/simulate_ds_passive.py --extended` now adds CHINT decoding,
slot-summed `p16`/`p17` → 500-sample average → `0x4D03` mode-2 `p45A`
modelling, the `3BD@16/@18` helper state rules, and parameter sweeps; the
reproducible CLI output is
`/tmp/opencode/simulate_ds_passive_extended_output.txt`. All simulation
inputs are synthetic and no result is a measurement of ARI or Labor. Key
results:

1. **Schedule/`Blo` alone does not separate the variants' final bounded
   command.** With zero feedback, both V120 and V112 produce the same
   `final_arg = −Blo` for every tested `Blo` (0…400) at `0/Blo/400`; V112
   additionally reports `3B7@26 = −1.065 × Blo` (e.g. `−53.25` at
   `Blo=50`). With synthetic nonzero feedback (`x=−10,y=5,c=0`), `Blo=0`
   gives V120 `−20` vs V112 `−30`, and `Blo=50` clamps both to `−50`.
2. **Feedback and branch flags change the result while bounded parameters
   stay fixed.** At `0/50/400`, sweeping synthetic `b = 3BD@16` from −50 to
   100 leaves both bounded outputs at `−50` for `b < 50`, then shifts V120
   to `−70` and V112 to `−80` at `b=50`, with V112 `3B7@26=−31.95` instead
   of `−53.25` at `b=0`; `count=2` gives V120 `−50` vs V112 `−80`;
   `bit3C5_9` switches both to `−88000`; `F15A` forces V112 residual
   `−200`. `c = 3BD@18` changes the pre-filter states (`f30`/`f2c`) even
   when the bounded steady output is clamped.
3. **`3BD` channel-state toggles are discontinuous.** A single synthetic
   `0xEF46=50` channel contributes 50 to `3BD@16` in states 1, 2, or
   5/sub1, and 0 in states 3, 4, or 5/sub2; negative values contribute 0 to
   `3BD@16` but do propagate in `3BD@18`. V112's residual then moves
   directly with that hidden channel state.
4. **CHINT mixing/quantisation is concrete.** With `IrAt=100`,
   `UrAt=100`, raw `Pa=1` decodes to 100 W and a 500-sample run yields
   `p45A@34=100`; `Pa=100` plus internal `A=60` yields `p17@26=120` and
   `p45A@34=120`; internal `A=60` alone yields `p17@26=20` and
   `p45A@34=20`. A 250-sample run at 100 W CHINT-derived plus 250 at 0
   yields `p3B7@2A=50`. `p45A` examples show 10 W steps (95→90, 99.9→90,
   100→100, 109.9→100; tabulated model uses truncating `i16`).
5. **Negative replay result sharpened.** The earlier constant-input replay
   already showed each model converges to a history-independent steady
   state; the new sweeps show that plausible hidden variations
   (`3BD` channel state, `3C5`/`F15A` flags, count/scale branches) are
   sufficient to move residual/output without any user schedule change.
   Therefore the observed ARI +10.8 W vs +50 W at identical `0/50/400`
   cannot be attributed to the schedule value alone; it requires a
   persistent internal state/flag/feedback or plant difference.

#### 9.15.6 Prioritized settings/influences and remaining unknowns

Ranked by static causal proximity to the observed low-power behavior:

1. **Firmware/DS regulation law (unconfigurable via reviewed Modbus).**
   V120 and V112 differ in state addresses, filters, residual/limit path and
   `3B7@26`; this remains the primary structural difference. No documented
   Modbus selector switches the V112 law to the V120 law.
2. **Hidden DS per-channel state/substate and `0xEF46` (`3BD@16/18`).**
   Highest-leverage internal input because `3BD@16` directly enters V112
   `3B7@26 = b − H` and both regulation branches; no reviewed register
   writes these fields. Exact physical meaning is unproven.
3. **Other internal flags/feedback (`3C4` enable/count/fields, `3C5@22`,
   `3C6@24/25`, `3DF`, `3DE`, `3E8/3E9`, `F15A`, `F15E`) and mailbox
   mode-0/2/3 fields.** Verified to switch branches or scale paths; runtime
   values in historical sessions are not captured in Modbus telemetry.
4. **Passive schedule `0x1110/0x1187/6` (Gdes/Blo/Bup).** Documented user
   control and verified to bound/clamp both variants; in the offline model
   `Blo=50` creates a 50 W lower bound and `Blo=320` changes the bound while
   the slow linear states alone do not retain history under constant
   feedback. It is a real influence on the command envelope, but not
   sufficient by itself to explain ARI 10.8 W vs Labor ~44–50 W.
5. **CHINT DTSU666 population/ratios/readings.** Verified to enter DM
   `p16`/`p17` → `p3B7@2A/2C/2E` → `0x4D03` mode-2 `p45A`/reported PCC
   path and to mix with internal `pf@06`; ratios/values therefore affect
   reported PCC with 10 W packet quantisation. Whether this path feeds the
   DS Passive regulation law itself (beyond reporting) was not established,
   and no configuration write was tested.

**Evidence classification for §9.15.** *Verified static:* `0x4D03` mode
dispatch/buffer swap and mode-2 field→DS destination mapping, including
`p45A@34/36/38 = 10 × i16(0.1 × p3B7)`; DM CHINT master request/response
functions and scheduler on V120; `8D998` ratio/11-field decoder scales and
slot sums; `91726`/`90663` formulas including `pf@06/3` contribution and
mode 3/7 zeroing; `8BABC` accumulation and `8D0DE` average mapping to
`p3B7@2A/2C/2E`; V112 `3B7@26 = b − H` computation, ×1.065/clamp/post-
override and `0x5303`/DM-parser `8B06E` word-`0x14` sentinel handling; `8A502`/
`8A40F` `3BD@0E/@16/@18` builders and helper state/sign filters; offline
extension outputs listed above. *Probable inference:* `p45A` is a
reported PCC-like phase-power feedback; `3BD@16/18` represent per-channel
power quantities; `0xEF46` is a channel power accumulator. *Unproven:*
physical identity/sign/phase label of CHINT-derived vs internal terms and
`pf@06`, why `p45A` and DS regulation inputs differ, runtime values of
channel state/`0xEF46`/flags in historical ARI/Labor windows, V112
auxiliary CHINT parser address mapping, and any causal uniqueness of a
specific firmware branch for the 10–50 W observation.

### 9.16 Completion addendum: ARM `0x20` protocol routes, corrected V112 PCC mapping, `p1C@26`, low-power branches and preserved-target replay (2026-12-22)

Method: read-only static disassembly of the same official `V120005` and
`V112351` ARM/DM/DS binaries, including repaired C28x decoders and the
offline model in `/tmp/opencode/simulate_ds_passive.py` (copied outside Git
to `.private-evidence/offline-simulation-20261222/`). No device, gateway,
production database, service or configuration was contacted or modified; no
firmware was migrated. This section corrects and extends §9.15.2/§9.15.5;
the earlier uncommitted research text is preserved and superseded only where
explicitly marked here.

#### 9.16.1 ARM→DM command `0x20` vs ARM→DS command `0x20` resolved

The earlier open question about two header-`0x20` builders is resolved by the
third frame byte, which selects the target DSP protocol:

* `55 AA 02 … 20 00 …` (protocol 2) is received/dispatched by **DM**.
  V120 receiver `0x910A3` synchronises on bytes `55 AA 02` and stores the
  incoming post-sync bytes starting at `FE00[1]`, so `FE00[3]` is frame byte 5
  (command `0x20`); the command dispatch at `0x8DB93` routes `0x20` to
  `0x88174`. V112 uses the swapped receive buffer `FD40`; its command-`0x20`
  handler is `0x87804` (same index relationship for the received frame).
* `55 AA 01 … 20 00 …` (protocol 1) is received by **DS**. V120 DS receiver
  `0x8DB45` explicitly checks `55 AA 01` (`0x8DB56..0x8DB5C`), so the second
  builder cannot write DM `pf`; V112 has the corresponding DS protocol path
  (`0x29F18`, called at init `0x16A2` and periodically at `0x5017E`).

**V120 complete periodic `0x1069 → pf@06` path (verified static):**

1. Config storage base is `0x04001900`; `+0x2A` = `0x0400192A` corresponds to
   documented register `0x1069` (PCC power bias). `+0x2E` (`0x106A`,
   PCC Purchase Control enable byte) and `+0x30` (`0x106B`, purchase power
   limit word) are adjacent fields.
2. ARM builder `0x2966C` (called at startup from `0x16A2`, and periodically
   from `0x43D6E` when a 16-bit counter at state `+0x20` reaches 300
   scheduler counts, compare `#0x12C`) builds a protocol-2 frame in buffer
   `0x0400118E`: `length=0x18`, source byte from `0x040003C9+4`, command
   `0x20`, sub-byte `0`. It reads `ldrh [0x0400192A]` and writes the high/low
   bytes to **frame bytes 0x17/0x18** (`0x297B4..0x297BC`); byte `0x19` is
   `0x106A`, and word `0x1A/0x1B` is `0x106B`. It computes CRC at
   `0x297D0` and sends the 30-byte frame through `0x2D894`.
3. DM handler `0x88174` reads `FE00[21]/[22]` (= frame bytes `0x17/0x18`),
   combines big-endian signed 16-bit, converts `i32tof32`, and calls
   `0x940E2`. That routine applies `maxf32 #0xC396` / `minf32 #0x4396`
   (decoded IEEE immediate values **±300.224121 W**, approx. the manual
   ±300 W limit) and stores **`pf@06`** at `0x3C6` (`0x940E8`). The next
   handler reads frame byte `0x19` into `0x94196`, coercing anything equal to
   1 to boolean `p19@0F` (purchase enable), and reads frame bytes
   `0x1A/0x1B` through `0x940D9` (×100, clamp ≥0) into `p19@2A`
   (purchase limit, ×100 W scaling).
4. The second V120 builder `0x2A96C` (startup `0x16D6`, periodic/state
   `0x5450E`) writes protocol 1 (`55 AA 01`), same command `0x20`, variable
   length, sourced mainly from `0x04000C74` status/config and channel state.
   It is a DS-destined status/config frame, not the `0x1069 → pf` frame.

**V112 complete counterpart (verified static):**

* Config base `0x04002F28`; `+0x2A` = `0x04002F52` (`0x1069`), `+0x2E` =
  `0x106A`, `+0x30` = `0x106B`. ARM builder `0x28C10` (startup `0x166E`,
  periodic `0x42634` under the same 300-count compare `#0x12C`) builds the
  protocol-2 frame in `0x200120B0`, length `0x18`, command `0x20`, and reads
  `ldrh [0x04002F28+0x2A]` into frame bytes `0x17/0x18`
  (`0x28D4E..0x28D58`), plus byte `0x19` from `+0x2E` and word `0x1A/0x1B`
  from `+0x30`. DM command-`0x20` handler `0x87804` (receive buffer `FD40`)
  performs the same signed-BE parse and calls `0x9381F`, which clamps with the
  same ±300.224 W immediates and stores **`pf@0C`** at `0x3CC` (`0x93825`).
  It stores `0x106A` boolean at `p19@0D` (`0x938C1`) and `0x106B` ×100 at
  `p19@24` (`0x93816`).
* V112 DS-protocol builder `0x29F18` is the proto-1 status/config counterpart
  and does not write DM `pf`.

Thus `pf@06`/`pf@0C` is **not a power factor and not an internal sensor**;
it is the ARM-forwarded, clamped PCC power bias register `0x1069`. The two
observed raw zeros (and lack of stored nonzero evidence) therefore imply a
zero bias term under the observed configurations, but cannot prove the
runtime config value after all possible paths without internal capture.

#### 9.16.2 Corrected V120/V112 CHINT-to-p45A chain and its separation from DS regulation

All field addresses below are C28x word addresses/page-offsets; V112 addresses
were verified independently and differ from the V120 offsets.

* **CHINT transport and decode (both variants).** DM is the Modbus RTU master
  on CHINT DTSU666. V120 scheduler `0x8D570` issues `0x0006` count 2 and
  `0x200C` count `0x16` (22 registers = 11 big-endian F32:
  `Ia, Ib, Ic, Pt, Pa, Pb, Pc, Qt, Qa, Qb, Qc`); state 2/4 uses `0x000C`
  count `0x18` and `0x080C` count `0x16`, retry counter capped at 3. V112
  scheduler `0x8D716` issues the same request families
  (`0x200C`/`0x80C`/`0x30`) into its own state page `p35D`.
  `0x0006` stores meter `IrAt` at `0x10040` and `UrAt×0.1` (V120 `0x7E0`,
  V112 `0xD754`). Full parser V120 `0x8D998` / V112 `0x8D141` (V112 checks
  answer length `0x2C`, loops four current/`Pt` fields and seven power/Q
  fields) uses scales `0.001 × IrAt` for currents/`Pt` and
  `0.1 × IrAt × (0.1 × UrAt)` for power/Q fields; each array has two slots
  selected by V120 `p1F@15` / V112 `p35D@0B`.
* **Current sums.** V120 `0x91726` stores `Ia/Ib/Ic` in arrays
  `3D8/3DC/3D0` and writes `p16@36/38/3A = sum(Ia/Ib/Ic)` (V120 mode
  `p18@11==3/7` zeroes them). V112 `0x90EF5` stores them in arrays
  `3E4/3D0/3DC` and writes **`p16@34/36/38 = sum(Ia/Ib/Ic)`** (V112 mode
  `p40C@0F==3/7` zeroes them).
* **Active-power mixing with PCC bias.** Let `K = pf@06` (V120) or `pf@0C`
  (V112), clamped ±300.224. V120 `0x90663` writes `r0=Pa,r1=Pb,r2=Pc` into
  arrays `3D4/3E4/3E0` and computes:
  * `p17@26 = sum(Pa) + K/3`
  * `p17@28 = sum(Pb) + K/3`
  * `p17@2A = sum(Pc) + K/3`
  * `p17@2C = sum(Pa+Pb+Pc) + K`
  * mode 3/7 zeroes `p17@26/28/2A/2C`.
  V112 `0x8FEFA` writes `r0=Pa,r1=Pb,r2=Pc` into arrays `3E0/3D4/3D8` and
  computes:
  * **`p17@24 = sum(Pa) + K/3`**
  * **`p17@26 = sum(Pb) + K/3`**
  * **`p17@28 = sum(Pc) + K/3`**
  * **`p17@2A = sum(Pa+Pb+Pc) + K`**
  * mode 3/7 zeroes `p17@24/26/28/2A`.
  The current code's V112 field rename therefore shifts both the phase field
  offsets and the total offset by two 16-bit words relative to V120.
* **500-sample accumulation/average and packet mode 2.**
  * V120 accumulator `0x8BABC` adds `p17@26/28/2A` to
    `p3B6@1A/1C/1E`, increments `p3B8@20`, and invokes average `0x8D0DE` at
    count ≥500; average scales by `1/count` and writes **`p3B7@2A/2C/2E`**.
    Mode-2 helper around `0x8BE7A` packs `i16(0.1 × p3B7@2A/2C/2E)` into
    packet words `0x1D/1E/1F` (the same helper also packs internal `p17@16/18/1A`
    into words `0x1A/1B/1C` and PF-page fields into `0x17..0x19`).
  * V112 accumulator entry `0x8BA63` adds `p17@24/26/28` to
    `p3B6@14/16/18`, increments `p3B8@14`, and invokes average `0x8CBF7` at
    count ≥500; average writes **`p3B7@1E/20/22`**. The mode-2 branch of
    helper `0x8C5A8` (entry around `0x8C5EF`) packs
    `i16(0.1 × p3B7@1E/20/22)` into packet words `0x1D/1E/1F`, and packs
    internal `p17@14/16/18` into words `0x1A..0x1C` (plus `pF` fields into
    `0x17..0x19`).
  * `0x4D03` mode-2 DS parser `0x88B02` (V120) / `0x88B0B` (V112) writes
    `p45A@34/36/38 = 10 × i16(packet word 0x1D/1E/1F)` (10 W quantisation);
    the same parser writes internal feedback `3B7@14/16/18` (V120) or
    `3B7@10/12/14` (V112) from words `0x1A..0x1C`, not from the CHINT-derived
    `p45A` phase average.
* **Separation of reporting/threshold paths from battery regulation.**
  * `p45A@34/36/38` is read by DS reporting builders V120 `0x86C62` /
    V112 `0x86C5C` (scaled to DS→DM report fields); DS also separately
    accumulates `p45A@1E/20/22/2A` at V120 `0x890CB..` / V112 `0x89AC4..`
    and forwards `×0.001` into `p45B@0A/0C/0E/16` (`0x89209..` / `0x89B93..`).
  * The DS battery regulation functions V120 `0x87BA5` / V112 `0x88507`
    do **not** read `p45A` or `p3B7@1E/20/22/2A/2C/2E`; their inputs are
    `3B7@00/02/04/06/08`, `3BD@16/18`, handler state regs (`3C2/3C4/3C5/
    3C6`) and fixed limits. Thus the CHINT+`K` reported PCC chain is a
    reporting/limit path, not directly the Passive regulation error term.
  * The DM phase forces do enter two DM limit routines: V120 `0x8AE3D` /
    `0x8C572` and V112 `0x8B40B` / `0x8C184` read `p17` phase values. V112
    `0x8B40B` (and the V120 counterpart) normalises phase powers by phase
    voltages and applies a fixed 0.9 factor in limit calculation, storing a
    DM limit (`p1C@1A` etc.). Consequently `0x1069` can change DM
    reporting and DM-derived limits, while no direct path to DS `88507`
    battery command is established.

#### 9.16.3 V112 residual `3B7@26 → 0x5303 → p1C@26` and V120 difference

* V112 DS `0x88507` computes `3B7@26 = b − H` with `b = 3BD@16`, multiplies
  negative results by `1.065` (0x3F8851EC), clamps to ≤−200 only when `F15A`
  is nonzero, and post-code may force exactly `−1.0` when the flag/state
  conditions at `0x886EB..0x88727` hold (including `L < 0.9`).
* DS `0x5303` builder `0x8B026` encodes word `0x14` as: `0` if
  `p3DE@36` bit3 set; `0xFFFF` if `−10 < 3B7@26 < 0`; otherwise
  `i16(0.1 × 3B7@26)`. DM parser `0x8B06E` (at `0x8B153..0x8B15A`) writes
  `p1C@26 = 10 × i16(word 0x14)`. Therefore the sentinel maps **every**
  negative residual strictly between −10 W and 0 W to `p1C@26 = −10 W`;
  non-sentinel negative/positive values quantise to 10 W steps via truncating
  `i16`; values in `(−0.1,0)` also hit the sentinel, while small positives
  truncate to `0`.
* **Only consumer of `p1C@26` in audited V112 DM code** is the min/max limit
  reduction in `0x898E0` (`0x89845..0x89927`): values below `−0.02` are
  candidates for the lower bound accumulators `r5`/`p1C@16`, values above
  `+0.02` for the upper-bound accumulator `r4`/`p1C@14` (with threshold
  comparisons using ±0.02 constants, and optional `0x90B56` transform when
  `p40C@2D` bit15 is clear); results are written to `p1C@14/@16`.
  `0x8DAAD` consumes `p1C@14/@16` (multiplies by ~0.471 and divides by the
  average of the three phase voltages, floored at 50 V) to produce clamps in
  `p7@2C/@2E`. This is a DM limit/voltage-current bound path, not a direct
  DS battery target; whether the sentinel affects actual limits depends on
  the other runtime bounds and is not proven.
* **V120 comparison.** V120 `3B7@26` is reset/written `25.0` (`0x8A179`) and
  used in a threshold/filter at `0x896BA`, not as the V112 residual. V120
  DS `0x5303` builder `0x8B7EB` writes word `0x14 = 0`; the DM parser ignores
  it. V120 `p1C@26` is instead a locally computed positive limit
  (`0x8A296`, product of `p1B@0A` and related factors) inside the same
  min/max bound routine (`0x8A2EF..0x8A2FA`). Thus the DS→DM negative
  residual channel with the −10 W sentinel is a V112-specific structural
  addition.

#### 9.16.4 Low-power / low-PF branches relevant to the observed 6–8 A PCC / capacitive-Q regime

Verified branches (static; numeric constants in C28x IEEE/hex form):

* **Reported PCC/CHINT quantisation and zeroing.** Both builds average phase
  power over 500 samples, multiply by 0.1 and truncate to signed 16-bit in
  the `0x4D03` builder, then DS multiplies by 10; the Python model reproduces
  10 W step boundaries (e.g. 95→90, 99.9→90, 100→100, 104.9→100, 109.9→100
  in the truncating model). V120/V112 modes 3 and 7 zero current/power
  outputs (`p16`/`p17`) and thus produce zero PCC feedback in those modes;
  CHINT slot scaling depends on meter `IrAt/UrAt`, not merely `0x1062`.
  `0x1069` bias range is clamped ±300.224 W and split `/3` per phase; it is
  added to **reported** phase/total PCC powers and to DM limit calculations,
  not directly to the DS regulation variables.
* **DS state thresholds/deadbands (both versions).** Handler sets status bit
  `3C2@38 bit3` when `|Gdes + 3C2@14| > 9` (V120) and analogous V112
  status when `Gdes`/target difference exceeds 9 W. Regulation helpers use
  hysteresis/deadband counters of 500 passes, target dwell counters of 600
  passes, update divider 5 passes (or 50 when `3C5@22 bit6` set), and
  `±0.02`-class limit thresholds in the DM bound reduction. These are loop
  counts, not measured seconds (DS pass rate is unproven).
* **V112 residual/sign/hysteresis specifics.** In addition to the −10 W
  sentinel and negative ×1.065 scaling above, V112 post-code forces
  `3B7@26 = −1.0` when its flag conditions hold (including `L < 0.9`);
  V112 helper/factor gates use `L < 0.9`, `b < 300` and
  `−100 < x < −0.01` conditions (same fixed factor `±0.002` per pass in
  `0x8C3DC`, V120 `0x8C6FE`). V112 regulation uses the simpler
  `r1<P4 && r1>P5+200` / `r1>P4 || r1<P5` branch pair and immediate
  `P4>100`/`P5<−100` thresholds, whereas V120 uses the different
  `r1<0`, `r1>P5+200`, `r1≥r0−200`, `r1>0` branch tree. The V112
  limit routine `0x8B40B` also applies a fixed 0.9 factor when converting
  phase powers/voltages to limits.
* **No verified capacitive reactive-current or PF-sign compensation law.**
  The DS regulation equations consume active-power feedback variables
  (`3B7`, `3BD`) and fixed constants; no equation was found that reads a
  measured PF/Q term or applies a phase-specific capacitive reactive-current
  compensation. `0x1060` (PCC meter control) has no verified DS/DM path;
  `0x1038` Unbalanced Support is documented as per-phase current response
  but has no verified consumer in these audited DS routines. The observed
  6–8 A PCC current with near-zero active power and reactive Q cannot be
  attributed to a located firmware PF branch from static code alone; it
  remains a boundary/plant or untraced-DSP-path hypothesis.
* **Implication for ARI vs Labor tens-of-W behavior.** The static chain
  establishes multiple mechanisms that can create 10–50 W-scale differences
  at low power (10 W truncation/quantisation, V112 −10 W sentinel, V112
  forced −1 W residual, different regulation branch laws/state fields,
  CHINT+bias mixing in reporting/limit paths), but none is shown to
  deterministically produce the observed ARI +10.8 W vs Labor ~44 W at
  `0/50/400`. Since `p45A` is not a `88507`/`87BA5` input and observed
  `0x1069`/`0x106A/B` raw values are zero/unsupported, the persistent
  ARI/Labor difference remains attributable to unmeasured internal
  `3B7`/`3BD`/flag/channel state, DS pass timing, or plant/control-law
  differences, not to a demonstrated configured bias or CHINT difference.

#### 9.16.5 Documented/configurable influences: storage-to-algorithm status

| Setting / documented control | Verified storage → algorithm path | Verified effect / limits | Evidence status |
|---|---|---|---|
| PCC power bias `0x1069` | ARM periodic proto-2 command `0x20`: `0x2966C`/`0x28C10` → frame bytes `0x17/0x18` → DM handler `0x88174`/`0x87804` → clamp ±300.224 W → `pf@06`/`0x0C` → DM `p17` phase/total mixing (`0x90663`/`0x8FEFA`) → `p3B6`/`p3B7` → mode-2 `p45A@34/36/38` + DM limit routines reading `p17` | `±300 W` manual; firmware clamp ±300.224; per-phase `K/3`, total `K`; affects reported PCC and DM limits; no direct DS `88507`/`87BA5` input; raw reads 0 both (mask unsupported), no stored nonzero | **Static verified route; runtime bias value unverified** |
| Passive schedule `0x1187/6` (Gdes/Blo/Bup) | ARM handler `0x23540`/`0x21FB0` → runtime record → proto-1 `B2/00` frame → DS handler `0x8C5E8`/`0x8DC73` → regulation bounds/ramp/helper/factor | Documented user control; bounds/clamps active; V120/V112 handler merge/reset differences; `Blo` bounds command in both; no algorithm selector | **Static + physical command verified in earlier evidence** |
| Passive mode `0x1110=3` | ARM mode handler/dispatcher `0x22A98`/`0x21570` → Passive schedule frame (no DS mode opcode) | Selects ARM Passive schedule path; DS has no separate Passive-mode branch selector | **Verified static/previous physical store** |
| PCC Purchase Control `0x106A` | Same command-`0x20` frame byte `0x19` → DM `0x94196`/`0x938C1` boolean `p19@0F`/`0x0D`; consumed in DM purchase/limit routine `0x8C525`/`0x8C184` | Boolean (1→true, else false); DM limit/PCC arithmetic only; raw 0 both; not DS battery law | **Static verified; runtime disabled both** |
| PCC Purchase Power Control `0x106B` | Same frame word `0x1A/0x1B` → DM `0x940D9`/`0x93816` ×100, clamp ≥0 → `p19@2A`/`0x24`; same limit routine | ×100 W scaling; raw 0 both (mask unsupported) vs ARI LCD 3.0 kW conflict; runtime effective limit unverified | **Static verified; runtime ambiguous** |
| PCC Meter Control `0x1060` | V120 ARM persisted boolean field/UI response; no ARM/DM/DS consumer found; V112 response word unwritten/zero, no field/string | Cannot establish source-mode/fallback effect; V112 raw 0 is placeholder; no DM/DS path | **Static negative result; no algorithm link** |
| CT/PT ratio `0x1062` and meter ratios | `0x1062` read 40 both in telemetry; DM CHINT master separately reads meter `IrAt` (`0x0006`) and `UrAt` and scales currents/power by them | Direct firmware link from `0x1062` to CHINT decoder not found; physical CT/phase assignment/calibration unverified; ratios affect p45A scaling/quantisation | **No verified storage→decoder link; physical uncertainty** |
| Feed-in limits (`0x1105`/mode/firmware settings) | ARM mode/feed-in handlers derive schedules/limits before proto-1 frames in earlier trace; not re-traced end-to-end here; DS receives schedule values | No reviewed setting changes V120/V112 DS regulation equations; remote power control absent/0 in observations | **Partially traced / no selector** |
| Unbalanced Support `0x1038` | Storage read 1 both; no direct consumer found in audited DM `0x898`/`0x8D` or DS `88507`/`87BA5`; manual documents per-phase current response | May act in untraced ARM/other DSP path; not shown to alter DS active-power law; no write | **Unverified consumer** |
| Reactive/PF/feed-in reactive commands | No user PF/Q command path into DS equations found; DS uses active `3B7/3BD`; Q registers raw unsupported; fixed 0.9/±0.02 etc constants | No verified configurable reactive compensation selector; cannot rule out untraced DSP path | **Static negative result** |
| EPS/rating/BMS/calibration/grid-code | BMS/static limits and safety/mode state enter frames elsewhere; BMS charge limits differ (ARI 2.66 A vs Labor 13.33 A) and are far above 40–50 W; DS packet carries operating limits/state | Not shown to switch V120/V112 DS law; calibration/phase-map and grid-code runtime unavailable | **Unproven; hardware/state confounds** |
| DS fixed constants / hidden flags (`3C4`, `3C5`, `3C6`, `3C7?`, `3DF`, `3DE`, `3E8/3E9`, `0xEF46` channel states) | Not documented Modbus settings; written by DS state/mode functions and DM→DS mode packets | Verified to switch branches/filters/scales/3BD helpers; runtime values in historical windows unavailable | **Verified code branches; runtime values unknown** |

No reviewed manual/menu/EEPROM/Modbus selector was found that switches V112
DS regulation to V120 DS regulation. A firmware migration or manufacturer
definition remains the only documented route to changing that law; all
settings above are bounded influences/confounds, not confirmed remedies.

#### 9.16.6 Extended offline simulation and preserved A/B/C replay

The updated script `/tmp/opencode/simulate_ds_passive.py` (copied to the
private evidence directory with its assumptions/README and SHA-256) adds:

1. Variant-aware CHINT/`p17`/`p3B6`/`p3B7`/`p45A` modelling for V120 and
   V112, including the corrected V112 offsets and the exact ±300.224 W bias
   clamp; all synthetic examples reproduce the same phase semantics and
   10 W packet quantisation in both variants.
2. V112 `3B7@26 → 0x5303 → p1C@26` sentinel/quantisation model and the
   `L<0.9` post-code `−1.0` branch check.
3. Three preserved validation targets (A/B/C) from the raw Dec 2026
   evidence, explicitly reported-register targets rather than independent
   metering:
   * **A** = ARI 2026-12-19 08:52 S1: Passive `0/50/400`, battery `+10.82 W`,
     PCC raw `−55.16 W`, inverter `+7.45 W`, PV 0, SOC 59%, 7 °C, bus
     674.1 V.
   * **B** = ARI 2026-12-19 10:14 L12 after the `Blo=320` trigger: battery
     `+50.00 W`, PCC raw `−106.81 W`, inverter `−34.90 W`, SOC 58%, 7 °C,
     bus 677.7 V.
   * **C** = Labor 2026-12-21 20:22–20:26: Passive `0/50/400`, battery
     `+44.33 W`, PCC raw `−12.04 W`, inverter `−34.59 W`, PV 0, SOC 79%,
     23 °C, bus 687.48 V.

Model result (no fitted constants; `b` sweep and bias values are defined
synthetic sensitivity inputs): with zero synthetic feedback both variants
return `final_arg = −50` at `0/50/400` (V112 also reports
`3B7@26 = −53.25`), so the static bounded model matches the magnitude of
B/C only coarsely and cannot predict A's `+10.8 W` without additional state
or different branch inputs. Synthetic `b` in `{0…100}` shifts V120/V112
outputs by tens of watts and changes V112 residual; this demonstrates
non-identifiability from schedule alone, not a physical parameter value.
The bias sensitivity shows `K = ±100…300 W` changing phase `p45A` by roughly
`±30…100 W` per phase in the synthetic test, confirming `0x1069` is not
negligible for low-power reporting/limits if it were nonzero, but observed
raw/storage evidence gives `0` for both devices. Full numeric outputs are
preserved in the private evidence bundle; no arbitrary fitted constant is
claimed.

**Evidence classification for §9.16.** *Verified static:* file/buffer/protocol
routing of proto-2 DM vs proto-1 DS command-`0x20` builders; periodic
cadence compare and all V120/V112 bias/purchase frame bytes and DM store
addresses; corrected V120/V112 CHINT decode/current/power field maps and
accumulation/average/mode-2 packet offsets; separation of `p45A` reporting
and DS regulation inputs; V112 `3B7@26` sentinel/DM `p1C@26` path, ±0.02
bounds consumer and V120 differences; low-power thresholds/counters/factors
and fixed constants; settings table code paths; offline model outputs.
*Probable inference:* `p45A` is reported PCC-like feedback to DS/EMS and
`p17` limit consumers use phase powers; `p1C@26` sentinel can affect DM
limits only when not dominated by other bounds. *Unproven:* DS pass rate
and runtime timing; actual internal `3B7`/`3BD`/channel-state/flag values in
historical ARI/Labor windows; physical boundary/sign/phase of CHINT vs
internal P2; whether any untraced ARM/DSP path consumes `0x1060`/`0x1038`/
feed-in/reactive settings into regulation; causal uniqueness of the
observed tens-of-watts difference.

### 9.17 Active-power feedback provenance, limit-law comparison, 94.77 W PCC reconstruction, DS timing and external-control feasibility (2026-12-22)

Read-only follow-up to §9.16. All static statements below are from the same
official `V120005`/`V112351` DM/DS listings; all numeric evidence is from
preserved private experiments only. No device, gateway, production database,
service or configuration was contacted; no setting, firmware or electrical
change was made. Reproducible scripts, extracted ranges, JSON/CSV outputs and
the updated offline simulation live in
`.private-evidence/active-power-feedback-20261222/` and
`.private-evidence/offline-simulation-20261222-active-power-feedback/`; the
original `.private-evidence/offline-simulation-20261222/` bundle is unchanged
(SHA-256 `615352fa…b671` script, `d3945a61…e1bb` output).

**Evidence classification used below.** *Verified static:* exact instruction
addresses, packet field offsets, builder/parser arithmetic and branch
thresholds listed in the equations/tables. *Verified measured arithmetic:*
relations computed from preserved raw rows (explicitly distinguished from
physical truth). *Inferred semantics:* physical identities compatible with the
code/data but not proven by a dedicated sensor or internal capture. *Unproven:* runtime
internal DS states, physical channel labels, meter calibration/phase-angle
truth, DS pass rate in seconds and causal uniqueness.

#### 9.17.1 Active-power feedback signal flow and physical-variable interpretation

The DM/DS feedback is a **mixed internal-plus-CAN-plus-meter pipeline**, not
one measured grid power. The verified flow is:

```
V120 (V120005; 0x4D03 mode 0 + p45A reporting branch)
=========================================================================
DSP/CLA phase products P1_i, P2_i (P1 = inverter AC phase active power;
  P2 = internal second AC power product; V120 sign-preserving path)
CAN-A corrections (type 30/31/33 terms from page 0x25A)        CHINT DTSU666
        |                                                              |
        +--> X_Li = P1_i - P2_i + CAN31_i - CAN33_i                   |
        |      (main path 0x8930D..0x89359)                            |
        +--> p17@22 = P1 total + CAN correction                       |
        +--> p17@2C = total corrected P1-P2+CAN31-CAN33+K             |
        |            (K = pf@06 = clamped 0x1069 bias +/-300.224 W)   |
        |                                                  DM CHINT master
        |                                                  0x8D998 decode
        |                                                  Pa/Pb/Pc slots
        |                                                       |
        |                                       p17@26/28/2A/2C = sum(slot)+K/3
        |                                                       |
        |                                       500-sample average -> p3B7@2A/2C/2E
        |                                                       |
        |                                       0x4D03 mode 2 -> DS p45A@34/36/38
        |                                                       |
        |                                       DS type-1 frame -> ARM
        |                                       Modbus 0x0493/049E/04A9/0488
        |                                       (reported PCC; NOT 88507 input)
        |
        +--> p17@2E/30 (0x92A8E: three table values at 0x3F4..0x3F8;
        |              @30 = gated pF@38 when p19@0B bit2=1 else 0)
        |
        v
DM 0x4D03 mode-0 builder 0x8E782:
  word 0x0E = i16(0.1 * p17@30)        -> DS 3B7@08 = 10*i16(word 0x0E)
  word 0x11 = i16(0.1 * (p17@22 + p25A@18)) -> DS 3B7@00
  word 0x12 = i16(0.1 * p17@2C)        -> DS 3B7@02
  word 0x13 = i16(0.1 * p17@2E)        -> DS 3B7@06
  (other mode-0 fields: 3C4@20/@21/@22 enable/count, 3C4@26/@28/@2A =
   10*word 0x1E, 10*word 0x21, 10*i16(word 0x23);
   3C5@22 bit6 = (word 0x19 != 0); fallback 3C2@16/@1C = 10*word 0x1F/0x20)
        |
        +--> DS 3B7@00/@02/@06/@08 + hidden 3BD@16/@18 +
             3C4/3C5/3C6/3DF/3DE/3E8/3E9 state
        |
        v
DS 0x87BA5 Passive regulation -> 0x8AF8C helper bounds -> 0x8C6FE factor ->
0x876AA channel allocation / 3B7@2E/@2F flags
```

```
V112 (V112351; corresponding relocated addresses)
=========================================================================
DSP/CLA phase products P1_i, P2_i (P2 uses absf32 per phase -> sign loss;
  §9.12) ; CAN-A corrections from page 0x35F ; CHINT path same role
        |
        +--> X_Li path 0x89D5D..0x89DBB (relocated)
        +--> p17@20 = P1 total + CAN correction
        +--> p17@2A = total corrected P1-P2+CAN31-CAN33+K
        |            (K = pf@0C clamped 0x1069 +/-300.224 W)
        +--> CHINT p17@24/26/28/2A = sum(slot)+K/3
        |       -> 500-sample average p3B7@1E/20/22
        |       -> 0x4D03 mode 2 -> DS p45A -> ARM 0x0493/049E/04A9/0488
        |       (NOT 88507 input)
        +--> p17@2C (0x92945 equivalent sum of 0x3F4-based table values)
        |
        v
DM 0x4D03 mode-0 builder 0x8E958:
  word 0x0E = 0 hardcoded               -> DS 3B7@08 = 0 always
  word 0x11 = i16(0.1 * (p17@20 + p35F@34)) -> DS 3B7@00
  word 0x12 = i16(0.1 * p17@2A)         -> DS 3B7@02
  word 0x13 = i16(0.1 * p17@2C)         -> DS 3B7@06
  (3C4@18/@19/@1A enable/count, 3C4@1E/@20/@22 = 10*word 0x1E,
   10*word 0x21, p=10*word 0x23; 3C5@22 bit6 = (word 0x19 != 0);
   fallback 3C2@32/@2E = 10*word 0x1F/0x20 only if F15A bytes are zero)
        |
        v
DS 0x88507 Passive regulation -> 0x8AF50 helper -> 0x8C3DC factor ->
0x87BEB channel allocation / 3B7@26 residual (b-H; *1.065 if negative;
F15A clamp; post-code -1.0) / 3B7@28/@29 flags
```

**Verified field provenance and physical interpretation.** All addresses
below are C28x word addresses; `p17@22` etc are DM page-17 float fields.

| DS/feedback quantity | Verified static source / equation | Inferred physical interpretation | Evidence status / limits |
|---|---|---|---|
| `3B7@00` (DS `x`) | Mode-0 parser `88B02`/`88B0B`: `10*i16(packet word 0x11)`; V120 word = `i16(0.1*(p17@22+p25A@18))`, V112 = `i16(0.1*(p17@20+p35F@34))` | Total internal inverter AC active power (P1 total) plus CAN type-30 correction; quantised to 10 W steps with truncation | **Verified static**; total P1/CAN30 labels from main-path trace; physical sign/phase boundary inferred |
| `3B7@02` (DS `y`) | `10*i16(packet word 0x12)`; V120 `p17@2C`, V112 `p17@2A`: total corrected `P1-P2+CAN31-CAN33+K` (`K` = `pf@06/0C` = clamped `0x1069`, ±300.224 W) | Net internal inverter/grid-side corrected active power; includes internal second power product and CAN corrections | **Verified static** arithmetic; exact physical meaning of `P2`/CAN corrections and runtime values unproven; V112 `absf32` sign loss verified |
| `3B7@06` (DS `z`) | `10*i16(packet word 0x13)`; V120 `p17@2E`, V112 `p17@2C`; produced by `0x92A8E`/`0x92945` from a three-entry table based at `0x3F4..0x3F8` (one entry updated with `abs(r0+r1+r2)` per call) | Auxiliary/internal three-channel power feedback; likely channel or phase aggregate but not mapped to physical DC/PV/battery | **Verified static** table/sum arithmetic; physical labels and caller input origin unproven |
| `3B7@08` (DS `w`) | V120 `10*i16(0.1*p17@30)`, `p17@30 = pF@38` only when `p19@0B bit2=1`, else 0; V112 word `0x0E` hardcoded 0 | Gated internal feedback term; absent in V112 feedback | **Verified static**; physical identity of `pF@38` and gate semantics unproven |
| `3BD@16` (`b`) | `8A502`/`8A40F` calls helpers `8EBF7`/`8E8BA`: sum of `0xEF46[i] > 0` over four `0xF440`/`0xF400` channel structs whose state is 1/2 or state 5 substate 1 | Positive subset of per-channel internal DC/power-channel contributions | **Verified static** helper/filter; `0xEF46`/state labels inferred/unproven |
| `3BD@18` (`c`) | Helpers `8F9F0`/`8F704`: sum of `0xEF46[i]` over state 3/4 or state 5 substate 2, no sign filter | Second channel-state subset; fed to filter `3C2@2C` (V112) / `3C2@30` path (V120) | **Verified static**; physical channel assignment unproven |
| `p17@26/28/2A/2C` V120, `p17@24/26/28/2A` V112 (CHINT) | DM CHINT master decodes `Pa/Pb/Pc` with `0.1*IrAt*(0.1*UrAt)`; `90663`/`8FEFA` sum two slots and add `K/3` per phase, `K` total; 500-sample average -> `p3B7@2A/2C/2E` (V120) / `@1E/20/22` (V112) | Reported/mixed PCC-like phase power from CHINT + PCC bias; materially separate from DS `88507`/`87BA5` inputs | **Verified static + measured separation**; CHINT raw values/ratios/slot selection and physical CT boundary not captured |
| `p45A@34/36/38` | Mode-2 parser `88C82..`/`88C70..`: `10*i16(0.1*p3B7)` in 10 W steps; DS type-1 -> ARM `0x0493/049E/04A9/0488` | Modbus-reported PCC active powers, not a direct DS regulation input | **Verified static and measured**; not a calibrated meter |
| `3C4@20/@21/@22` (V120), `@18/@19/@1A` (V112) | Mode-0 parser `8F7AB`/`8F152`: enable=`word 0x1C & 1`, flag=`(word 0x1C>>1)&1`, count=`word 0x1D` with 0 coerced to 1; `3C4@26/@28` (V120) or `@1E/@20` (V112) = `10*word 0x1E/0x21`; `3C4@2A`/`@22` = `p` = `10*i16(packet word 0x23)` passed identically by both callers (`88BD3..88BD9`/`88BCA..88BD0`) | Packet-driven mode/state descriptor and hidden branch flags; changes schedule semantics, scale, fallback targets and branch gates | **Verified static**; physical meaning and source scaling of packet `0x23`/getter unproven |
| `3C5@22 bit6` | Mode-0 caller sets bit6 = `(packet word 0x19 != 0)` (`88BC4..88BC5`); divides update period 5↔50 passes | Hidden update-period selector | **Verified static**; not documented user control |

**Quantisation consequence.** Both DM mode-0 builders convert physical floats
by `i16(0.1 * value)` (truncation toward zero), and both DS parsers multiply
the signed 16-bit word by 10. Therefore `3B7@00/@02/@06/@08` have **10 W
resolution and up to 9.9 W truncation loss**; e.g. `79.9 W → 70 W`,
`80.0 W → 80 W`, `-79.9 W → -70 W` (updated simulation section L/M). V112
additionally drops the `3B7@08` term entirely (hardcoded zero). This is a
verified firmware mechanism for tens-of-watt-scale feedback error independent
of the physical plant.

**`p17@2E/30` provenance (limited conclusion).** `0x92A8E` (V120) and the
V112 counterpart `0x92945` take three supplied phase-like floats, accumulate
`abs(r0+r1+r2)` into one slot of a table indexed by an argument (`0..2`,
based at `0x3F4`), and set `p17@2E` to the sum of the three table floats;
V120 sets `p17@30 = pF@38` only when `p19@0B bit2` is set, else 0. V120 call
sites are `8D618`, `8DA91`, `8E6BB`, `8F80A`; the inputs are internal/CAN/
measurement-derived and their physical labels were not uniquely mapped.
Thus `3B7@06` (and V120 `3B7@08`) are real regulation inputs whose physical
meaning is **not proven** from the present evidence; classifying them as
“battery”, “load”, or “grid” would be speculation. No runtime capture of
`3B7`/`3BD`/`3C4` exists in Modbus telemetry.

#### 9.17.2 Mathematical algorithm and DM limit comparison

**Regulation equations (unchanged core from §9.14; now with explicit feedback
provenance and new limit-law checks).** Both variants are bounded stateful
controllers driven by `3B7`/`3BD`/hidden flags, not by `p45A`:

| Stage | V120 (`0x87BA5`) | V112 (`0x88507`) |
|---|---|---|
| Feedback filtering | `f30 ← f30 + 0.05*((y - packet2a - c) - f30)`; `f32 ← f32 + 0.05*((w - max(0, z+x-y)) - f32)` | `f2c ← f2c + 0.05*((y - c) - f2c)`; no separate `w` filter (and `w=0` from builder) |
| Hysteresis/deadband | `r1=f30` branches against `P5+200`, `r0-200`, `0`, `r0`, `P5`; counters 500 passes set/clear `3C6@26` | `r1=f2c`; `r1<P4 && r1>P5+200` → set, `r1>P4 || r1<P5` → clear; 500 passes set/clear `F26` |
| Target `Z` | Dwell 600 passes selects `min(Gdes,-r0)`, `max(Gdes,-P5)` or `Gdes+H` (`H`=`3C2@14`; alternate count/3DF branch) | Dwell 600 passes selects `min(Gdes,-P4)`, `max(Gdes,-P5)` or `Gdes+H` (`H`=`3C2@30`) |
| Update divider / Q | `3C2@2C` update every 5 passes (50 if `3C5@22 bit6`): `Q=Z+(y-x)+b+3C4@28`; slew `R24` toward Q by ±445/pass | `3C2@0B` divider: `Q=Z+(y-x)+b+3C4@20`; slew `3C2@20` by ±445/pass |
| Scale / integrator | `A3C ← clamp(Z+y, ±scale)`; `R1e ← clamp(R1e + 0.340168*A3C - 0.329598*A3C_old, (R24+x-b-3C4@28)±scale)` | `A24 ← clamp(Z+y, ±scale)`; `F14 ← clamp(F14 + 0.340168*A24 - 0.329598*A24_old, (R20-b)±scale)` |
| Helper bound / output | `arg` = `3C4@26` if `count>1` or `en=0`, else `R24+R1e`; `0x8AF8C` bounds ramp 0.7/pass from target bounds; return clamp; factor `0x8C6FE` ±0.002/pass; allocator `0x876AA` | `arg=R20+F14`; `0x8AF50` bounds ramp 0.7/pass; return clamp; V112 residual `3B7@26 = b - H`, ×1.065 if negative, F15A clamp −200, post-force −1.0 branch; factor `0x8C3DC`; allocator `0x87BEB` |
| Residual/sentinel | `3B7@26` is local/other (reset 25.0); `0x5303` word `0x14=0`; DM ignores | `0x5303` word `0x14 = 0` if `3DE@36 bit3`, `0xFFFF` if `-10 < residual < 0`, else `i16(0.1*residual)`; DM `p1C@26 = 10*i16(word)` (sentinel → −10 W) |

Thus both variants share the same nominal schedule targets and most
coefficients, but they are **not algebraically equivalent**: V112 drops the
`3B7@08` feedback path, uses a single `f2c` filter, has different hysteresis
targets/state fields, and adds the `3B7@26` residual/limit channel. In the
updated simulation, synthetic `3B7` truncation (e.g. `w=19.9` vs quantised
`10.0` W at `0/10/400`) changes V120 final output from `−19.9` to `−10.0`,
while V112 remains at `−10.0` because its `w` is always zero; hidden
`3BD@16=50` changes V112 residual from `−53.25` to `0.0` with no schedule
change.

**DM min/max limit-law comparison (`0x8A2EF..0x8A33B` V120 vs
`0x898E0..0x89927` V112).** `r4` accumulates an upper bound by `min`, `r5` a
lower bound by `max`; after reduction the classification byte `3C2@2C` is set
to 1/2/0. The exact per-field branch table (threshold constants
`+0.02 = 0x3CA3D70A`, `−0.02 = 0xBCA3D70A`) is:

| Variant/field | Branch in firmware | Meaning |
|---|---|---|
| V120 `p1C@20` | `>= -0.02` → upper `min(r4,v)`; `< -0.02` → lower `max(r5,v)` | signed field; negative values below −0.02 lower bound |
| V120 `p1C@22` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | positive values > 0.02 upper |
| V120 `p1C@04` | `>= -0.02` → upper `min`; `< -0.02` → lower `max` | signed |
| V120 `p1C@06` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | positive > 0.02 upper |
| V120 `p1C@1E` | unconditional lower `max(r5,v)` | no threshold |
| V120 `p1C@24` | `>= -0.02` → upper `min`; `< -0.02` → lower `max` | local low-power product `p1B@0C × sp8` |
| V120 `p1C@26` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | local low-power product `p1B@0A × sp6` (not DS residual) |
| V112 `p1C@1E` | `>= -0.02` → upper `min`; `< -0.02` → lower `max` | signed |
| V112 `p1C@20` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | positive > 0.02 upper |
| V112 `p1C@04` | `>= -0.02` → upper `min`; `< -0.02` → lower `max` | signed |
| V112 `p1C@06` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | positive > 0.02 upper |
| V112 `p1C@1C` | unconditional lower `max(r5,v)` | no threshold |
| V112 `p1C@22` | `>= -0.02` → upper `min`; `< -0.02` → lower `max` | signed |
| V112 `p1C@24` | `> +0.02` → upper `min`; `<= +0.02` → lower `max` | local low-power product |
| V112 `p1C@26` | **only** if `< -0.02` → lower `max`; otherwise ignored (no upper candidate) | DS `3B7@26` residual sentinel/negative channel |

Classification: V120 sets `3C2@2C=1` if `p1C@22>+0.02` or `p1C@06>+0.02`;
`=2` if `p1C@20<-0.02` or `p1C@04<-0.02`; else `0`. V112 sets `1` if
`p1C@20>+0.02` or `p1C@06>+0.02`; `2` if `p1C@1E<-0.02` or
`p1C@04<-0.02`; else `0`. Limits are then converted to current clamps by
`0x8E11D` (V120) / `0x8DAAD` (V112):
`I = 0.4714045 * P / V_phase`, where `V_phase` is the maximum of the three
phase voltages if `p18@39 bit8` (V120) / `p40C@2D bit8` (V112) is set,
otherwise their average (`×1/3`), floored at `50 V` (`0x4248`); bypassed when
`p1D@30==0 && pB@04<50` (V120) or the V112 equivalent; state/DC-bus clamps
and optional bit15 scaling follow; V120 writes `p7@2A` (upper) and `p7@2C`
(lower), V112 `p7@2C`/`p7@2E`.

**Low-power products (`sp6`/`sp8`) remain a bounded gap.** V120 builds
`p1C@04/@06/@24/@26` and V112 builds `p1C@04/@06/@22/@24` as products of
`p1B@0A/@0C` with values returned by DM helpers `0x86153`/`0x867C0` (V120)
or `0x866C0`/`0x867D7` (V112). These helper outputs are DM voltage/frequency/
limit-curve intermediate values, not CHINT measurements; their exact physical
definition and whether they bind `p7` current limits at 10–100 W are not
proven. What is proven is that V112 `p1C@26` is **not** that local product:
it is the DS residual channel with the `-10 W` sentinel, and the limit
reduction ignores it when `>= -0.02`; V120 `p1C@26` never receives the DS
residual. Whether either path binds actual current limits in the observed
low-power windows cannot be inferred without runtime DM/RAM capture.

#### 9.17.3 The 94.77 W reported-PCC difference reconstructed from preserved raw evidence

The earlier comparison quoted ARI L12 PCC raw `-106.81 W` versus Labor
`-12.04 W` at identical Passive `0/50/400`, a rounded difference of 94.77 W.
Recomputing the exact preserved windows defined below gives `-106.861 W` vs
`-12.030 W`, a difference of **94.831 W** (window-edge/rounding, not a
qualitative change). Scripts/output:
`analysis/compare_pcc_windows.py`, `analysis/analyze_pcc_balance.py`,
`output/pcc_window_summary.json`, `output/pcc_balance_analysis.json` and the
per-cycle CSVs. Windows: ARI 2026-12-19 10:14:02–10:25:13 UTC (B, 841
cycles) and Labor 2026-12-21 20:22:49.5–20:26:22 UTC (C, 271 cycles).

| Quantity (raw persisted rows; cycle means) | ARI B (V120) | Labor C (V112) | B − C |
|---|---:|---:|---:|
| Battery power `battery1_power` W | +50.024 | +44.333 | +5.690 |
| Battery V / A / V×I | 398.48 / 0.132 / 52.52 W | 405.30 / 0.120 / 48.68 W | +3.84 W (V×I) |
| Inverter AC total W (raw output-positive) | −34.958 | −34.576 | −0.383 |
| Reported PCC total W (raw export-positive) | −106.861 | −12.030 | **−94.831** |
| Reported system load `0x04AF` W | **71.879** | **0.000** | **+71.879** |
| LOAD/EPS total `0x0504` W | 171.795 | 196.889 | −25.093 |
| PV1/PV2 W | 0 / 0 | 0 / 0 | 0 |
| DC bus V | 677.748 (n=226) | 687.481 (n=70) | −9.73 |
| PCC currents L1/L2/L3 A | 7.58 / 7.81 / 7.80 | 6.95 / 6.76 / 6.81 | +0.63 / +1.05 / +0.99 |
| AC voltages L1/L2/L3 V | 226.3 / 224.0 / 228.0 | 229.7 / 231.0 / 231.1 | −3.4 / −6.9 / −3.1 |
| PCC apparent `V×I` L1/L2/L3 kVA | 1.715 / 1.750 / 1.778 | 1.595 / 1.562 / 1.573 | +0.12 / +0.19 / +0.21 |
| PCC phase P L1/L2/L3 W | −38.3 / −33.1 / −35.4 | −5.3 / −6.8 / 0.0 | −33.1 / −26.3 / −35.4 |
| PCC current angle from reported P/(V·I) L1/L2/L3 (°) | 91.28 / 91.08 / 91.14 | 90.19 / 90.25 / 90.00 | +1.09 / +0.84 / +1.14 |

Two verified data relations sharply constrain interpretation:

1. **ARI reported PCC obeys an exact balance with inverter and `0x04AF`.**
   Across ARI B, `pcc_raw - (inverter_raw - system_load)` has mean residual
   `-0.024 W` and 94.9 % of cycles within ±10 W quantisation (ARI 2026-12-19
   S1: 99.5 %; ARI 2026-12-21 Passive: 98.9 %). In other words, the reported
   PCC channel behaves as `inverter_output - system_load` (or equivalently
   `system_load = inverter_output - PCC_raw`): the reported system load is
   not independent of the reported PCC/inverter partition. On Labor C,
   `inverter_raw - pcc_raw = -34.576 - (-12.030) = -22.546 W` but `0x04AF`
   reads **0.000 W in 271/271 cycles**; the same algebraic quantity is
   negative on every cycle and is either clamped/unsigned or represents a
   different internal boundary. This is a verified arithmetic pattern, not
   yet a proven firmware equation; the mapping of Modbus `0x04AF` to an
   internal DS/DM variable was not traced in this pass. **Resolved
   2026-12-23:** the exact ARM equation is `max(0, inverter_total -
   PCC_phase_sum + external_generation)` in both V120005 and V112351, with
   zero clamp before the 16-bit store and no control consumer; see
   [`register-0x04af-origin-control-relevance-20261223.md`](register-0x04af-origin-control-relevance-20261223.md).
2. **The 94.8 W difference decomposes almost entirely into the `0x04AF`/PCC
   partition, not into battery or inverter AC total.** With raw sign
   convention, `inverter_raw` differs by only `−0.383 W`; the reported
   `0x04AF` difference is `+71.879 W`; using each unit's unclamped
   `inverter − PCC` value, the system-load-like difference is `+94.449 W`
   (`71.879 − (−22.546)`), and `94.449 − 0.383 = 94.831 W`. Battery power
   differs by `+5.69 W` (reported) / `+3.84 W` (V×I). LOAD/EPS differs in
   the **opposite** direction (`−25.1 W` on ARI). Thus the 94.77–94.83 W
   reported PCC difference is **not** explained by battery charging
   difference, inverter AC total, PV, or LOAD/EPS; it is concentrated in
   the reporting/partition between PCC and `0x04AF` (with a Labor
   negative-unclamped residual hidden by zero reading).

**Phase-level interpretation.** Both units show large PCC currents (6.8–7.8 A)
and phase apparent powers ~1.5–1.8 kVA per phase while reported active power
is only a few tens of watts (angle ≈90–91°), consistent with the known
capacitive/reactive current regime. The ARI/Labor active-power difference
(~30 W per phase; 94.8 W total) is only ~2 % of apparent power / ~1° of
phase angle. ARI also has ~13 % higher PCC current and ~3–7 V lower phase
voltages than Labor, so the `V×I` and phase-angle estimates differ physically
as well. Since the reported PCC active values pass through the DM
CHINT+`K`→`p45A`→DS→ARM chain (§9.17.1) and the raw CHINT registers,
`IrAt/UrAt`, slot selection and phase wiring were not captured, the evidence
cannot separate: (a) CHINT decode/ratio/slot/calibration or internal
`p45A` averaging differences from (b) actual phase-angle/capacitive-current
or load-boundary differences. The fact that `0x1069` bias was observed
zero/unsupported on both units argues against a configured nonzero `K`
explaining the gap, but raw mask unsupported prevents absolute proof.
**Correction to earlier wording:** the preserved ARI L12 `0x04AF`
(`active_power_load_system_reported`) mean is **71.88 W**, not 0–2 W (the
earlier Labor comparison table's “0–2 W” belonged to Labor's system load);
the corrected figures are in `output/pcc_balance_analysis.json` and are
reflected in the cross-document note below.

**Ranked explanations for the 94.77 W PCC difference (no causal uniqueness):**
1. **Reported PCC/system-load partition and CHINT/`p45A` path differences**
   — strongly supported by the exact ARI identity, the Labor zero clamp and
   the 10 W/500-sample mixing/quantisation chain; mechanism inside `0x04AF`
   was not yet statically traced at this pass (resolved 2026-12-23 in
   [`register-0x04af-origin-control-relevance-20261223.md`](register-0x04af-origin-control-relevance-20261223.md)).
2. **Phase-angle/current/CT/meter-ratio boundary difference in a large
   reactive-current regime** — supported by ~1° phase-angle and ~13 %
   current differences; requires synchronized CHINT/native/independent meter
   data to separate from (1).
3. **Actual load/plant configuration boundary difference** — ARI reports
   ~72 W system load vs Labor 0 W and Labor reports +25 W LOAD/EPS; direction
   is inconsistent with LOAD/EPS being the sole cause.
4. **Battery/inverter power/regulation difference** — only 5.7 W battery and
   0.38 W inverter total difference; cannot explain 94.8 W, though phase mix
   differs markedly (ARI inverter L1/L2/L3 −1/−65/+28 W vs Labor
   −20/−19/+2 W).
5. **Nonzero `0x1069` bias** — statically capable of shifting phase-reported
   PCC by `K/3`, but observed raw values zero both; unsupported unless an
   unobserved runtime value exists.

**Minimal targeted experiment for this hypothesis (proposal only; not
executed):** a single steady read-only capture (no writes, no mode change) at
each site under its current Passive/zero-PV condition, recording SOFAR
Modbus cycles, native CHINT DTSU666 raw registers (`IrAt`, `UrAt`, phase
`P/Q/I`, slot/phase mapping), and an independent calibrated AC meter/clamp
on the same PCC phases with explicit CT orientation and clock alignment;
include `0x04AF`, `0x0488/0493/049E/04A9`, `0x0504`, `0x04AF` and CHINT raw
frames. Compare `PCC` vs CHINT vs external meter and test the
`PCC = inverter - 0x04AF` identity across phases. This separates metering
path/ratio/angle from physical boundary without any configuration change.

#### 9.17.4 DS execution timing and observed transition delays

**Verified static timing structure.** Each variant calls its regulation
function from a single background-loop call site:
- V120 loop entry `0x8F154`; gate call `0x8803E` at `0x8F15F`; if gate returns
  zero, calls `0x8A2C8`, `0x8ADDC`, `0x9037C`, **`0x87BA5` at `0x8F167`**,
  `0x8D30D`; then common background functions and loop-back `0x8F188`.
- V112 loop entry `0x8EE54`; gate `0x88096` equivalent at `0x8EE5F`; if zero,
  **`0x88507` at `0x8EE67`**; loop-back `0x8EE88`.
- The gate routine (`0x8803E` V120) returns 0 only on its early path when
  `3C1@2C bit0 = 0` (it clears channel state); otherwise returns 1 and the
  regulation call is skipped. No `IDLE`, delay loop or software timer was
  found in the background loop; it calls ~17 functions per pass. Therefore
  the counter thresholds are **pass counts, not seconds** (500-pass
  hysteresis, 600-pass dwell, 5/50-pass divider, 0.7/pass ramp, 0.05/pass
  filter, ±445/pass slew, 0.002/pass factor, 500-sample CHINT average).
  Exact wall-clock pass rate depends on CPU clock, interrupt load and
  blocking peripheral calls and is **not statically calibrated**; no seconds
  per DS pass are claimed.

**Observed preserved timing (reported telemetry only; includes polling and
plant lag).** Preserved Modbus cycle intervals are ~0.77 s median (ARI L12
p10/p90 0.705/0.913 s, n=841; Labor C 0.716/0.846 s, n=271). Selected
command-to-reported-battery transitions in preserved raw rows:

| Experiment / command | Command UTC | Next sample | First target sample | Observed delay |
|---|---|---|---|---:|
| ARI 2026-12-19 `0/320/400` (Blo 320, Bup 400) | 10:12:39.283 | 10:12:40.117: 0 W | 10:12:42.882: 320 W | 3.60 s to target (2.91 s to first nonzero 70 W) |
| ARI 2026-12-19 `0/50/400` (Blo 50) | 10:14:01.706 | 10:14:02.483: 70 W | 10:14:04.689: 50 W | 2.98 s |
| Labor 2026-12-21 `0/100/400` (Blo 100) | 20:17:27.702 | 20:17:28.491: 0 W | 20:17:32.564: 100 W | 4.86 s (with transient 280 W at 2.79 s) |
| Labor 2026-12-21 `0/50/400` (Blo 50) | 20:17:57.132 | 20:17:57.918: 100 W | 20:17:59.929: 50 W | 2.80 s |
| Labor 2026-12-21 `0/50/400` repeat | 20:22:49.491 | 20:22:50.261: 60 W | 20:22:52.339: 50 W | 2.85 s |

The ARI pre-trigger window 10:04:18–10:12:39 (earlier schedule writes
including Blo 50/15/30/100 and Gdes 10/100/−53/400) had battery power
min/max/mean **0/20/7.48 W** (n=622), far below the written Blo values; the
10:12:39 trigger was followed by the 3.6 s transition to 320 W. This
confirms the DS response is stateful/branch-gated beyond simple schedule
tracking, but cannot distinguish DS pass rate from plant/current-loop and
telemetry delay. **Minimal timing experiment (proposal only):** with owner
authorization and read-only external fast logging, one already-planned
Passive `Blo` step at one site while capturing native SOFAR telemetry at its
fastest cadence and synchronized external AC/DC meters; to measure internal
pass rate specifically would require a non-invasive debug/JTAG trace or
manufacturer instrumentation (not authorized here).

#### 9.17.5 External-control feasibility and observability limits

The audited firmware provides **no direct external battery power/current
setpoint** beyond the documented Passive schedule path; everything else is
either reporting/limit-only or unobservable/internal.

| External-control route | Verified authority / effect | Feasibility for controlling charging demand | Remaining limits |
|---|---|---|---|
| Passive mode `0x1110=3` + schedule `0x1187/6` (Gdes/Blo/Bup) | Documented + physically written in preserved experiments; ARM→DS proto-1 frame → handler `3C4` targets/bounds; both variants clamp final command to bounds; `Blo` floor tracking observed | **Highest-authority documented route** (requires explicit write authorization; no write performed here) | Stateful/hidden-branch response (ARI pre-trigger 7.5 W vs 320 W after same/other schedules), variant-specific law, V120/V112 differences, 10 W feedback quantisation, no direct selection of V112 residual/3BD/channel state |
| External AC-side load/PV/DC-bus manipulation (no register writes) | Alters physical plant and indirectly internal P1/P2/3BD/feedback; DS closed loop then responds | **Indirect/unproven** as a demand setpoint; may shift charging but cannot guarantee magnitude or sign | DS feedback `3B7`/`3BD` states not visible; hidden channel/state hysteresis; measurement boundary/PCC mixing; plant/regulatory variant differences |
| PCC power bias `0x1069` (write) | ARM proto-2 `0x20` → DM clamp ±300.224 W → `pf@06/0C` → CHINT/p45A reporting + DM limits | **Not a DS battery law input**; would distort reported PCC/limits rather than directly set charge demand | Requires write; observed 0/unsupported; no verified `87BA5`/`88507` path |
| PCC Purchase Control `0x106A/B` (write) | Boolean/limit into DM purchase/limit routine; DM limits only | **Not a verified battery-demand controller** | Requires write; observed disabled/ambiguous; no direct DS law path |
| Unbalanced Support `0x1038` / reactive/PF settings | No audited DS `87BA5`/`88507` active-power consumer found; documented per-phase current response may live in untraced path | **No verified authority** over active charging law | Requires write; consumer unlocated; cannot exclude untraced DSP/ARM path |
| CHINT DTSU666 ratio/slot/readings / external meter | Affects reported `p45A`/Modbus PCC and DM limits; independent meter/CT/phase mapping can alter reported values | **Reporting/limit only; no proven direct DS charging authority** | DM master owns meter bus; ratios/wiring not exposed in SOFAR telemetry; changing ratio would be a write/configuration change not authorized |
| Firmware migration V120 ↔ V112 | Changes state map/equations/residual path | **Only documented route to change firmware law**; not external control and not authorized | Firmware/service change and revalidation required; production ARI/Labor not to be modified |

In short, an external controller can use the documented Passive schedule
(if writes are explicitly authorized) to set a charge-power envelope
`Gdes/Blo/Bup`, but cannot rely on an exact steady battery power because the
DS law is stateful and variant-specific, the internal feedback `3B7`/
`3BD`/`3C4`/flags are not observable in Modbus telemetry, and the reported
PCC path is a 10 W-quantised CHINT+internal/`0x04AF` partition rather than an
independent calibrated meter. A read-only external AC-side controller has no
proven deterministic authority over the internal DS target and must tolerate
unknown state/quantisation.

#### 9.17.6 Updated offline simulation and reproducible artifacts

The sibling bundle
`.private-evidence/offline-simulation-20261222-active-power-feedback/` adds
`--active-feedback` to a copy of the preserved simulator while leaving the
original bundle byte-identical. New output `active_feedback_output.txt`
demonstrates:
- exact V120/V112 mode-0 packet field equations and V112 hardcoded zero
  `word 0x0E`/`3B7@08`;
- 10 W truncation boundaries (e.g. `79.9→70`, `80.0→80`, `-79.9→-70 W`);
- synthetic feedback before/after quantisation at `0/10/400` changing V120
  output (`−19.9→−10.0 W` in the near-boundary case) while V112 `w=0` and
  residual response remains controlled by `b=3BD@16`;
- hidden channel-state `3BD@16/@18` effects and separation of CHINT/`p45A`
  reported PCC from DS regulation inputs.
The preserved raw-window reconstruction scripts and outputs are in
`.private-evidence/active-power-feedback-20261222/`:
`pcc_balance_analysis.json`, `*_cycles.csv`, `pcc_window_summary.json` and
`timing_summary.json`, with per-script SHA-256 lists. All simulation inputs
remain synthetic except the explicitly labelled raw-window statistics; no
fitted physical constants are claimed.

**Evidence classification for §9.17.** *Verified static:* V120/V112
active-power feedback sender/receiver fields and packet word equations,
10 W truncation, V112 `word 0x0E=0`, `3C4` parser count/enable/scale fields and packet `0x23`
mapping, DM limit reduction
threshold branch tables, V112 residual-only `p1C@26` handling, conversion
constant/voltage floor and DS call-site/gate/loop structure. *Verified
measured arithmetic:* ARI PCC/inverter/`0x04AF` identity in steady windows,
Labor `0x04AF=0` with negative unclamped residual, 94.83 W decomposition,
phase current/voltage/apparent/angle estimates and preserved command-to-
reported-battery delays. *Probable inference:* `3B7@00`/`@02` represent
internal inverter/grid-side active power; `3BD`/channel states are internal
channel power/state subsets; `0x04AF` is derived/clamped rather than an
independent whole-house load. *Unproven:* physical identity of `3B7@06/@08`,
`p17@2E/30`, `0xEF46` channel labels, runtime hidden flags/feedback, exact
`0x04AF` firmware equation, CHINT raw/ratio/phase boundary, DS pass rate in
seconds, and causal uniqueness of the ARI/Labor PCC difference. No
production ARI behavior, setting, firmware or service was changed; no
monitoring was started.

### 9.18 Passive minimum `Blo=50` discrepancy: reconstructed premise, corrected helper/factor/array model, downstream allocation and counterfactuals (2026-12-22)

Read-only follow-up to §9.14.8–§9.17. No device, gateway, production
database, service or configuration was contacted; no physical command,
inverter setting, firmware or deployment change was made. Raw windows were
reconstructed directly from the preserved private evidence by
`research/measurement/analyze_passive_minimum.py`; static equations were
re-checked against the same official V120005/V112351 DS listings. Reusable
version-controlled outputs are in `research/models/` and
`research/measurement/`; private extraction/JSON files remain under
`.private-evidence/passive-minimum-20261222/` and are not committed.

**Evidence classes used below.** *Verified measured arithmetic:* window
statistics, histograms, timestamps and readbacks computed from preserved raw
rows. *Verified static:* instruction-level addresses, branches, scaling,
thresholds and field sources in the DS/ARM listings. *Probable inference:*
physical roles/identities of internal registers not directly labelled by
Modbus telemetry. *Unresolved:* runtime internal flags (`3C5@22`,
`F15E`, `F146`, channel states, `3B7/3BD/3C4`, allocator counters) and
independent calibrated battery/AC boundary metering.

#### 9.18.1 Reconstructed premise from preserved raw evidence

`analyze_passive_minimum.py` reconstructs four preserved windows without
modifying raw rows. All four have passive mode `0x1110=3`, timeout group
`[0,0]`, zero fault/protection words, complete polling (no gap >5 s), and
direct schedule readbacks as shown:

| Window | Schedule readback `0x1187` raw | Duration / cycles | Battery mean (min–max) | Battery histogram (10 W bins) | Mean current / V×I | First60 / last60 W |
|---|---|---:|---|---|---|---|
| ARI S1 2026-12-19 08:52 | `[0,0,0,50,0,400]` (35 reads) | 444.737 s / 577 | **+10.815 W** (0–20) | 0 W ×74, 10 W ×382, 20 W ×121 | 0.0349 A / 13.846 W | 12.31 / 10.26 |
| ARI S2 2026-12-19 09:02 | `[0,0,0,100,0,400]` (25 reads) | 321.006 s / 413 | **+10.969 W** (0–20) | 0 W ×57, 10 W ×259, 20 W ×97 | similar low-current state | — |
| ARI L12 2026-12-19 10:14 | `[0,0,0,50,0,400]` (50 reads) | 671.294 s / 841 | **+50.024 W** (50–70) | 50 W ×840, 70 W ×1 | 0.1318 A / 52.516 W | 50.27 / 50.0 |
| Labor C 2026-12-21 20:22 | `[0,0,0,50,0,400]` (17 reads; restore `0/0/0` at end) | 212.545 s / 271 | **+44.333 W** (40–60) | 40 W ×154, 50 W ×115, 60 W ×1 | 0.1201 A / 48.681 W | 44.74 / 43.87 |

Additional verified checks:

* ARI S1 had 113 mode-3 reads, 34 scheduling-block corroborations, allowed
  feed-in/import `[0,0]`, BMS current limits `[266,1333]`
  (2.66 A / 13.33 A) and BMS alarms `[4096,0]` throughout; S1 slope was
  −0.0076 W/s with all 577 samples below 50 W. The 0/10/20 W histogram and
  V×I mean 13.85 W show a **settled, quantised low-power measurement**, not a
  ramp or schedule interruption artifact.
* ARI S2 is the decisive control: doubling Blo from 50 to 100 left battery
  power at 10.969 W (+0.154 W vs S1), including the same 0/10/20 W
  quantisation. Default DS regulation with settled `L=100>0.9` would produce
  `final_arg ≈ −100`, so either a non-default helper branch or an internal
  downstream/plant ceiling independent of Blo is required. Blo alone is not a
  guaranteed physical battery minimum.
* ARI L12 at the same 0/50/400 schedule reached +50.024 W after the earlier
  Blo=320 trigger; Labor C reached +44.333 W at the same 0/50/400 with the
  same mode/timeout/fault readbacks. The difference cannot be attributed to
  schedule or mode telemetry.
* E19 control-readback audit confirms ARI S1 schedule application at
  08:52:29.517 and no schedule write during the S1 window until 09:00:01;
  the preserve window starts 2.3 s after the verified write.

#### 9.18.2 Corrected static reset, helper and factor verification

The following corrections supersede specific details in §9.14.8 and the
pre-2026-12-22 simulator:

1. **Reset versus handler clamps.** Reset `0x89CB3` / `0x89BC8` writes
   `3C6@02 = +22000` and `3C6@04 = −22000` (`0x46ABE000` /
   `0xC6ABE000`), not ±88000. The schedule handler still clamps incoming
   Bup/Blo to ±88000 (`0x47ABE000` / `0xC7ABE000`). Starting from reset,
   the U/L ramps (`0.7/pass`) must traverse from ±22000 toward the schedule
   targets; this transient difference does not explain a 444 s settled
   window.
2. **Helper bound source selection (`8AF8C` V120 / `8AF50` V112), exact order:**
   * `3C5@22 bit9` set → upper = lower = `+22000`.
   * else `3C5@22 bit7` set **or** `F15E[0]` or `F15E[1]` nonzero →
     per-channel array path (below), upper `+22000`.
   * else `3C6@26 (F26) != 0` → upper = lower = `0`.
   * else `3C2@38 == 0` (V112 `3C2@2A == 0`) **or** `3E9@38 != 0` (V112
     `3E8@38 != 0`) **or** `L > 0.9` → upper = `U` (`3C6@02`), lower = `L`
     (`3C6@04`).
   * else → upper = `+3E6@08` (V112 `3E5@08`), lower = `−3E6@08`. The
     older simulator's synthetic `flags['scale']`/`array_sum` inputs are
     replaced by the actual `3E6/3E5@08` state word and per-channel arrays.
   * Bound states `B_up`/`B_lo` (`3C2@12`/`3C2@2C` V120; `3C2@0E`/`3C2@12`
     V112) each ramp `0.7` toward their selected source; the returned helper
     value is `clamp(arg, B_lo, B_up)`.
3. **Per-channel array path (`F146`/`F14E`) verified instruction by
   instruction.** The helper's array loop processes four channel entries,
   but the recomputation loop condition `(index & 0xFFFE) == 0` is true
   only for entries 0 and 1; entries 2/3 keep their prior `F14E` unless
   `L > 0.9`. When `L > 0.9`, all four `F14E[r]` are written with `L`;
   when `L <= 0.9`, `F14E[0] = max(arg − F146[1], 0)` and
   `F14E[1] = max(arg − F146[0], 0)`. The summation loop then adds:
   * `F146[r]` if `bit7` is set or `F15E[r] != 0`;
   * otherwise `F14E[r]` only for `r ∈ {0,1}`; entries 2/3 are skipped.
   The total is capped at `+22000` and becomes the lower source; upper
   source is `+22000`.
   `F146` population (`0x887C0`/`0x889D0`, confirmed in the same feedback
   path) is `F146[i] = max(3C5@04 × EF00[i], 0.001)` (floor constant
   `0x3A83126F = 0.001`); `EF00[0..3]` and `3C5@04` are DS internal
   per-channel feedback/value sources, not Modbus telemetry. `F14E` starts
   from reset/initialisation and persists across passes.
4. **Why `flag38` is not the handler's 3DF@38 bit.** Handler `8C5E8` writes
   bit 3 of `3DF@38`, not `3C2@38`. The helper/factor gate byte
   `3C2@38` (V112 `3C2@2A`) is updated by status function `9037C` (V112
   `9006B`) to 1 only when all of `3C5@22 bit12`, `3DB@0D != 0`,
   `3DF@33 == 2` and `3C2@39 bit0` are set; otherwise it is cleared to 0.
   At settled `Blo=50/100` (`L>0.9`), helper source remains U/L regardless
   of `flag38`/`flag3e9`; the only difference when `flag38=0` is the factor
   helper's bypass (`factor=1`), which is the same effective result as the
   `L>0.9` increment path.
5. **Derating factor `8C6FE` V120 / `8C3DC` V112.** If `flag38 == 0` or
   `3C5@22 bit7/bit9` or `flag3e9` is set, factor is forced to 1 and the
   input passes unchanged. Otherwise:
   * replacement `val ← −min(b,100)` occurs only when `b <= |y−x|` **and**
     `L <= 0.9` (boundary `L=0.9` still allows replacement; `b` is
     `3BD@16`, `x/y` are `3B7@00/@02`);
   * factor increments by `+0.002` (clamped `[0,1]`) if `b >= 300`, `L >= 0.9`,
     `x >= −0.01` or `x <= −100`; otherwise decrements by `−0.002`;
   * output is `factor × val`.
   At settled `Blo=50/100`, `L > 0.9` makes the factor increment toward 1
   and blocks `−min(b,100)` replacement, so factor/flag branches alone
   cannot explain a steady low-power output at `L≈50/100` unless the helper
   lower bound or downstream state differs.
6. **Flag writers (static capability, not proven runtime state):**
   `8C0CA` V120 / `8D154` V112 decode command-`0x20` flag-word bits into
   `3C5@22 bit7` (bit8), `3C5@22 bit13/14` (bits9/10),
   `F15E[0/1]` (bits11/12) and `F15A[0/1]` (bits13/14), with low-byte bits
   0–3 updating per-channel `F257/F217` bit1, gated by `3E9@37 == 0`.
   The V120 ARM periodic protocol-1 command-`0x20` builder `2A96C` sets
   bits 8–10 of flag word `0x040003E6` (`Gdes/Blo/Bup` bytes plus flags);
   no inspected writer sets bits 11/12, so `F15E` is code-reachable but
   likely zero under this periodic builder unless another writer changes
   that word. `bit9` (`3C5@22 bit9`) is driven by DS feedback function
   `8B5D2` (and the corresponding V112 feedback loop) from per-channel `state==4`/`EF00`
   thresholds, not by the Modbus schedule. `F26` is the 501-consecutive-pass
   hysteresis flag; at constant Passive `P4=P5=0` it does not turn on.
   No reviewed documented Modbus setting directly selects these internal
   flag branches.

#### 9.18.3 Downstream trace beyond `final_arg`

`final_arg` is the signed regulatory scalar after helper clamping and
derating/factor update; it is **not** a direct battery-watt command and is
not the Modbus battery-power measurement. Static downstream trace:

* **V120 `0x876AA` / V112 `0x87BEB`** receive `final_arg` and first call
  per-channel initialisation (`0x8B739` V120 / `0x8B665` V112) and feedback
  update (`0x888F9` V120 / `0x88731` V112). `888F9/88731` updates a global
  state `3C6@0C` by `±0.05` per pass (clamped `[0,1]`, direction from
  `EF08 > F19C` comparison over state-4 channels) and per-channel factors
  (`F2D6`/`F108` V120; `F296`/`F1C8` V112) from channel feedback, count
  `3C5@17`, and limits; it uses `1/count` logic and can vary with channel
  availability without changing the schedule.
* The allocator then writes charge/discharge limit pair
  `3CF@26/@28` (V112 `3CE@26/@28`):
  * special branch (`3B7@1E !=0` V112 `3B7@16`, or `3DF/3DE@36/37` bits 5/6,
    or mode `3DF@33/3DE@34 == 1`) → `@26 = −22000`, `@28 = +22000`, offset
    state cleared;
  * otherwise offset `3C2@3A` (V112 `3C2@22`) updates by ±5 per pass,
    clamped `[0,22000]`, from comparing `3B9@1E` with `3B7@2C − 10`
    (V112 `3B7@24`); for `final_arg > 0`: `@28=min(final_arg,22000)`,
    `@26=−440−offset`; for `final_arg <= 0`: `@28=+440`,
    `@26=max(final_arg−offset,−22000)`.
  Thus at offset 0 a charge request `final_arg=−50` gives `3CF@26=−50`;
  the allocator does not attenuate Blo=50 there; a positive offset makes
  `@26` **more** negative (more charge magnitude), not less. Special branch
  can replace the limit with ±22000.
* **Per-channel loop / current references.** Only channels whose state byte
  (`0xF47F`/`0xF43F`, stride `0x40` in four channel structs) equals 3 or 4
  enter the allocator body. Per-channel record fields are updated and
  per-channel helpers `0x89571` V120 / `0x891BC` V112 run a channel state
  machine with counters (`F0F4`, `F0EC`, `F0F0`, `F0F8`, `F0C8`, `F110`),
  thresholds (25/170/200/300/440/780 W-scale constants in the listing),
  per-channel limits/factors (`F2C8`, `F2D8`, `F2D6`, `F257` bits 2/3/8),
  and write reciprocal reference `F45A/F41A = F248×F2D6 / max(EF00,1)`.
  Channel state/composition and BMS/converter availability therefore
  directly constrain delivered power while the Modbus schedule remains
  `0/50/400`.
* **Further limiters and control consumers.** V120 `0x91A02` consumes
  `3CF@26/@28` as the lower/upper bounds on `3CF@24/@2A` (with base
  `3CF@2E×3CF@20`; in mode 3DF@33==1 it substitutes fixed 360/−120 bounds);
  `0x91B0C` and related channel loops compute per-channel current/power
  references from `3B9@1E`, `EF00/EF40/EF48`, `3C5@22` bit13/14 and
  `F440` record fields. V112 has the parallel per-channel path around
  `891BC`/`3CE`. These are intermediate converter/current references, not
  the battery telemetry value.
* **Where battery power is measured.** Preserved telemetry fields
  `battery1_power`, `battery1_current`, `battery1_voltage` (and BMS
  realtime/current limits) are reported by inverter/BMS registers, not
  read from `final_arg`/`3C6`/`3CF`. Their 10 W histogram bins and the
  difference between telemetry mean and `V×I` (S1 10.82 vs 13.85 W; L12
  50.02 vs 52.52 W; Labor 44.33 vs 48.68 W) quantify only reported-arithmetic
  mismatch/quantisation; no independent calibrated DC shunt/meter is
  preserved, so an exact physical conversion from `final_arg` to battery
  telemetry cannot be closed here.

#### 9.18.4 What `Blo` is and counterfactual offline tests

`Blo` is a **conditional schedule lower-bound target**, not a guaranteed
physical minimum and not a direct converter command: the handler stores it
as `Tlo` and the regulation ramps `L` toward it; under the default helper
branch with settled `L>0.9`, the helper clamps the internal argument to
`L` and factor=1, giving `final_arg = −H` (e.g. `−50` at Blo=50). That
chain is conditional on helper flags, per-channel state/factors,
allocator limits, converter/BMS availability and measurement
quantisation. ARI S2 (`Blo=100`, battery still ~10.97 W) falsifies treating
Blo as a guaranteed physical floor; Labor C (+44.33 W at Blo=50) also shows
target and measured power differ. The verified code contains no reviewed
documented user register that directly sets the helper flags/array path or
channel state; internal command `0x20` flag bits are the only located
writer of `F15E/F15A/3C5@22` high bits, and `bit9`/`F26`/channel states are
DS internal feedback states.

Counterfactual results from `research/models/simulate_ds_passive.py
--passive-minimum` (explicit internal inputs only; no fitted physical
constants; deterministic expected output checked in Git):

| Scenario (steady 0/Blo/400 unless noted) | Verified model result | Interpretation |
|---|---|---|
| Default flags, Blo=50 | helper 50, `final_arg=−50`, factor 1 | matches L12 50 W magnitude; contradicts ARI S1 |
| Default flags, Blo=100 | helper 100, `final_arg=−100`, factor 1 | contradicts ARI S2 ~10.97 W |
| `flag38=0/1`, `flag3e9=1` at L>0.9 | same U/L helper 50/100, factor 1 | cannot explain S1/S2 |
| `F26=1` | helper 0, `final_arg=0` | rules out F26 alone for +10.8 W |
| `3C5@22 bit9=1` | helper 22000, `final_arg=−22000` | extreme charge request; implausible alone at ~11 W |
| `bit7=1`, `F146=[12.5,12.5,12.5,12.5]` | helper 50, final −50 at Blo=50 **and** Blo=100 | array path ignores Blo; matches L12/Labor scale but not S1 |
| `bit7=1`, `F146=[12.5,0.001,0.001,0.001]` | helper 12.503, final −12.503 at Blo=50 **and** 100 | one active/qualified channel share; ~1.69 W from S1 mean, within 10 W telemetry bin; S2 ~10.97 also same order |
| `F15E=[1,0,0,0]` | lower = `F146[0] + Blo` (62.5 at F1460=12.5/Blo=50; 112.5 at Blo=100) | Blo-dependent mixed path |
| `F15E=[1,1,0,0]` | lower = `F146[0]+F146[1]` (25 with 12.5 each), independent of Blo | exact `F15E[0/1]` gating bypasses Blo |
| `F15E=[1,1,1,1]` | sum all F146 (50), independent of Blo | array-sum path |
| `F15E=[0,0,1,0]` | default U/L (50/100), F14E untouched | entries 2/3 alone do not select array path |
| Allocator `final=−50`, offset 0 | `3CF@26=−50`, `@28=440` | downstream does not reduce Blo=50 via offset limit |
| Allocator `final=−12.503`, offset 0 | `3CF@26=−12.503` | carries reduced array-path request |
| Channel states `[4,4,4,4]` vs `[4,0,0,0]` (equal share count 4) | structural delivered 50 vs 12.5 W | verified state 3/4 selection + illustrative equal split; explains ARI-vs-Labor scale pattern but not S2's Blo-independence by itself |

**Unreproducible without hidden runtime state or measurement calibration.**
No single verified internal change with fixed schedule reproduces all four
windows exactly using only observed telemetry: ARI S1 10.815 W and S2
10.969 W are stable across Blo=50→100, pointing to a Blo-independent
per-channel/array lower bound (e.g. `bit7/F15E` `F146/F14E` path) or a
Blo-independent downstream channel/plant ceiling; L12 50.024 W and Labor C
44.333 W are consistent with the default 50 W target with channel/feedback
derating and 10 W reported quantisation. `F146` depends on unobserved
`3C5@04` and `EF00[0..3]`; channel states, helper flags (`bit7`,
`F15E`, `bit9`, `F26`), per-channel factors and allocator counters are not
in Modbus telemetry. No arbitrary fitted constant is inserted; the 12.5 W
single-channel value is the exact 50/4 schedule share and the remaining
differences are bounded as missing internal-state/telemetry uncertainty.
PCC discrepancy remains a separate DM/CHINT reporting-boundary issue
(§9.17), not explained by this battery regulation branch.

#### 9.18.5 Reproducible artifacts and validation

* `research/models/simulate_ds_passive.py` now uses reset ±22000, exact
  helper branch order/per-channel `F146/F14E` semantics, actual
  `3E6/3E5@08`, separated handler/helper `flag38`, verified factor boundary
  rules, allocator `876AA/87BEB` limit equations and channel-state
  counterfactual; new CLI mode `--passive-minimum`.
* `research/models/test_ds_passive_invariants.py` contains 21 focused
  invariant tests (reset/handler, helper gates/array gating/floor,
  factor bypass/replacement/boundaries, default vs array schedule
  independence, V112 residual, allocator limits/offset/special branch,
  channel selection).
* Deterministic expected outputs:
  `research/models/expected/{simulate_ds_passive_extended_output.txt,active_feedback_output.txt,passive_minimum_output.txt}`;
  `research/verify_research.sh --public` checks all three and runs the
  invariant tests; `--all` also re-runs, when preserved private evidence exists,
  `analyze_passive_minimum.py` and asserts the reconstructed S1/S2/L12/Labor
  means and schedule readbacks.
* **Next decisive evidence:** read-only runtime capture of internal DS
  state/flags (`3C5@22` bits 7/9/13/14, `F15E/F15A`, `F146/EF00`,
  `F257/F217` channel flags, channel states, `3C2@38/3A`, `3B7/3BD`) or
  manufacturer description of the command-`0x20` flag word; synchronized
  independent calibrated battery DC and AC/PCC metering to separate
  regulation target, converter delivery and telemetry quantisation. No
  setting/firmware change is justified without that evidence.

### 9.19 Operated Labor Self-use R/C/capacitor experiment on 2026-12-22 (preserved production window)

After the static/offline work through §9.18, the operator performed a physical
State-dependent Self-use experiment on `inverter_lab`: Phase A delta capacitors
disconnected and external loads disconnected; Phase B three nominal 40 W bulbs
(120 W nominal) added with capacitors disconnected; Phase C bulbs removed and
capacitors reconnected. This analysis is read-only over a preserved production
window; no command, setting, firmware, service or electrical change was made by
the analysis.

The dedicated report is
[`labor-selfuse-rc-load-experiment-20261222.md`](labor-selfuse-rc-load-experiment-20261222.md),
with reusable scripts `research/measurement/preserve_production_window.py` and
`research/measurement/analyze_labor_rc_experiment.py` and sanitized plots under
`docs/research/assets/labor-selfuse-rc-load-20261222/`.

Key findings cross-checked against §9.14–§9.18:

* Automatic transition detection finds capacitors-off between **11:16:26.989
  and 11:16:28.986 UTC** (Vienna 12:16:26.989–12:16:28.986), bulbs-on around
  **11:17:59.264–11:18:00.255 UTC**, bulbs-off around **11:21:11.051–11:21:12.041
  UTC**, and capacitors-on around **11:21:26.005–11:21:27.826 UTC**. Guarded
  stable windows are baseline pre-5min (11:10:44–11:15:44 UTC), Phase A
  11:17:11–11:17:58, Phase B 11:18:03–11:21:09, and Phase C 11:21:36–11:25:44.
* Phase A (no capacitors, no loads): battery −38.30 W (V×I −40.36 W), inverter
  AC +56.81 W, LOAD/EPS 0 W, PCC active −0.21 W; self-consumption is ~38–40 W
  DC or ~57 W AC-side reading, with ~18.5 W residual between them.
* Phase B (120 W nominal bulbs, capacitors off): battery change −120.12 W,
  inverter change +120.35 W, `0x04AF` change +119.49 W, but LOAD/EPS 0x0504
  reads only 90 W. The measured active-power step agrees with 120 W nominal
  better than the 90 W register; nominal power is not assumed exact.
* Phase C (capacitors reconnected, no bulbs): battery **+77.67 W** (V×I
  +80.36 W; 249/249 cycles positive), inverter **−59.64 W**, LOAD/EPS 161.08 W,
  PCC active +0.56 W, PCC mean current 7.45 A. Reconnecting capacitors
  transitions discharge→charge within ~2–4 s (battery +200 W transient at
  11:21:30.956 UTC; inverter −140 W at 11:21:31.819 UTC).
* `0x04AF` again behaves as an unsigned/clamped `max(0, inverter−PCC)`
  partition (Phase B 176.72 W = inverter−PCC; Phase C clamped 0 in 249/249
  cycles; baseline 0.67 W vs negative unclamped −10.17 W), confirming the
  clamped/partitioned character inferred in §9.17 but not proving its internal
  firmware equation.
* DC-bus total stayed 685.2–695.4 V; phase means baseline 692.19 V,
  A 690.00 V, B 688.79 V, C 692.21 V (<0.6% spread; B−C −3.42 V). The single
  internal transition snapshot (11:21:31 UTC) gave positive half-bus 347.0 V,
  negative half-bus 346.9 V, balance current 0 A.
* Energy-balance residual `P_bat + P_inv − P_pv` was positive in **every**
  condition: baseline 17.55 W, Phase A 18.51 W, Phase B 18.74 W, Phase C
  18.03 W (V×I: 20.32/16.45/15.74/20.72 W). The P-register residual does not
  depend on capacitor connection within uncertainty (C−A −0.48 W, naive 95%
  CI [−13.9, +13.0]); Phase C is therefore not required for the ~18 W residual.
* Phase C qualitatively reproduces prior Labor capacitive-charging behavior
  (large ~7 A PCC current at near-zero active PCC, zero `0x04AF`, positive
  zero-PV battery charging, negative inverter AC, ~160–200 W LOAD/EPS, positive
  residual) but not the same magnitudes as the 2026-12-21 Labor C window
  (+44.33 W battery, −34.58 W inverter, 196.89 W LOAD/EPS, 687.48 V bus), and
  it also differs from the pre-experiment capacitor-connected baseline (+28.36 W
  battery, −10.81 W inverter, 193.05 W LOAD/EPS). Capacitor-connected is not a
  unique operating point; hidden converter/channel control state remains
  unobserved and no causal uniqueness is claimed.

### 9.20 Self-use mode 0 under asymmetric phase active power, P1/P2/headroom/LOAD provenance, and matched ARI zero-PV Self-use comparison (2026-12-22)

Read-only follow-up to §9.19 continuing from commit `0e2de67`. It uses the
preserved Labor 2026-12-22 Self-use R/C bundle and all preserved ARI
CSV/auxiliary exports under `.private-evidence/` plus static disassembly of
the same V120005/V112351 binaries. No device, gateway, production database,
service, firmware, configuration or electrical state was changed; no new
experiment was performed. Raw evidence remains outside Git. The dedicated
report with full tables and plots is
[`labor-selfuse-phase-control-and-ari-comparison-20261222.md`](labor-selfuse-phase-control-and-ari-comparison-20261222.md);
reusable analyzer is
`research/measurement/analyze_selfuse_phase_asymmetry.py`; offline model
extension is `research/models/simulate_ds_passive.py --self-use` with
expected output `research/models/expected/selfuse_output.txt`.

**Naming correction.** This subsection reserves **P1_i/P2_i** for the two
DSP/CLA per-phase active-power product sets. Earlier exploratory wording that
called a configured ceiling “P1” or described P2 as a single DM-local total is
superseded here: limits are called `L`, `m` or `d`. The older §9.13 summary in
`advanced-ems-phase-regulation-investigation.md` is therefore corrected by
the verified CLA/headroom analysis below.

#### 9.20.1 Per-phase conditions, transitions and mask qualification

All 2,726 Labor cycles succeeded; stable sample counts are baseline 298,
Phase A 47, Phase B 183, Phase C 249. Capability masks are identical in every
cycle: AC block `0x0480/4 = [0,49944,25356,24895]` =
**`0x0000C318630C613F`**, and LOAD mask `0x0500/4 = [0,0,7196,7327]` =
`0x000000001C1C1C9F`. Bits for inverter phase active registers
`0x048F/049A/04A5` are **clear/unsupported**; total `0x0485`, PCC total
`0x0488`, PCC phases `0x0493/049E/04A9`, system load `0x04AF`, external
generation `0x04AE`, and LOAD `0x0504/050C/0514/051C` are supported. Phase
active values are therefore retained as **mask-unsupported diagnostic
display** (`diagnostic_mask_unsupported_phase_active_power`, see
`capability.py`/`derived.py`), not as independent calibrated phase metering.

| Metric (mean; `n` below) | Baseline pre-5 min (298) | Phase A (47) | Phase B (183) | Phase C (249) |
|---|---:|---:|---:|---:|
| Inverter L1 / L2 / L3 active power (W) | −14.83 / −5.34 / +10.17 | +15.11 / +13.62 / +15.96 | +53.83 / +54.10 / +59.34 | +25.06 / −74.98 / −9.52 |
| Inverter total (W) | −10.81 | +56.81 | +177.16 | −59.64 |
| Phase spread `max−min` mean (W) | 25.00 | 4.04 | 7.81 | 100.04 |
| Signed phase sum `ΣP` / `Σ|P|` mean (W) | −10.00 / 30.47 | +44.68 / 44.68 | +167.27 / 167.27 | −59.44 / 109.56 |
| Total − phase-sum mean (W) | −0.81 | +12.13 | +9.89 | −0.20 |
| Negative phase counts L1/L2/L3 | 285/147/1 | 0/0/0 | 0/0/0 | 0/249/179 |
| LOAD/EPS L1/L2/L3 reported (W) | 52.48/70.60/70.00 | 0/0/0 | 30/30/30 | 110/10/41.08 |
| LOAD raw words L1/L2/L3 | 5–6 / 7–8 / 7 | 0/0/0 | 3/3/3 | 11 / 1 / 4–5 |
| LOAD total raw word | 19–20 | 0 | 9 | 16–17 |
| PCC currents L1/L2/L3 (A) | 6.92/6.76/6.91 | 0.32/0.31/0.36 | 0.30/0.28/0.34 | 7.50/7.55/7.29 |
| PCC active total (W) | −0.64 | −0.21 | +0.44 | +0.56 |
| Battery P / V×I (W) | +28.36 / +31.12 | −38.30 / −40.36 | −158.42 / −161.42 | +77.67 / +80.36 |
| System load `0x04AF` (W) | 0.67 | 57.23 | 176.72 | 0.00 |
| Residual `P_bat+P_inv−P_pv` (W) | +17.55 | +18.51 | +18.74 | +18.03 |

The `total − phase-sum` offset in positive Phase A/B is explained by
independent truncation: three positive phase fields each lose up to 10 W
(mean ~5 W) while the separately built total loses once. In signed Phase C
the truncation errors mostly cancel (−0.20 W). `Σ|P|` and `|ΣP|` are distinct
and only the latter appears in V112 headroom.

Transition reconstruction (detection intervals UTC / Vienna CET; see §9.19):
capacitor disconnect 11:16:26.989–11:16:28.986 / 12:16:26.989–12:16:28.986;
bulbs on 11:17:59.264–11:18:00.255 / 12:17:59.264–12:18:00.255; bulbs off
11:21:11.051–11:21:12.041 / 12:21:11.051–12:21:12.041; capacitor reconnect
11:21:26.005–11:21:27.826 / 12:21:26.005–12:21:27.826. Within reconnect:
battery first positive and LOAD/EPS first nonzero at 11:21:28.402
(12:21:28.402); LOAD/EPS ≥160 W and mixed inverter signs `L1>0,L2<0` at
11:21:29.330 (12:21:29.330); battery +200 W overshoot at 11:21:31.343
(12:21:31.343); inverter total −140 W at 11:21:32.333; first full
`L1>0,L2<0,L3<0` cycle at 11:21:34.346 (12:21:34.346); guarded Phase C from
11:21:35.826. Profiles: Phase C has persistent L2 inversion (249/249 cycles)
and L3 negative in 179/249 cycles, whereas Phase A/B are all nonnegative.

#### 9.20.2 P1/P2 exact equations and aggregate distinction

* **P1_i:** CLA task 5 signed `V1_i × I1_i` window average; maps to ARM
  inverter telemetry total `0x0485` and phases `0x048F/049A/04A5` in 10 W
  registers.
* **P2_i:** separate internal ADC/calibration product group `V2_i × I2_i`,
  not CHINT and not proven to be LOAD/EPS or net grid current. V120 stores
  signed `P2_i = (1/N)Σ_k p2_i(k)`. V112 applies `absf32` to each phase's
  **window-accumulated sum** before scaling (`0x89C9A/C/E`), i.e.
  `P2_i = |(1/N)Σ_k p2_i(k)|`.
* **Corrected phases:** V120 main path
  `X_i = P1_i − P2_i + CAN31_i − CAN33_i`; V112 main path
  `X_i = P1_i − |P2_i|` (CAN terms enter downstream nodes per §9.13.5).
* **Shared slot accumulator:** both variants pass the corrected values to
  `0x90663` (V120) / `0x8FEFA` (V112), which sums two meter/internal slots
  and adds clamped bias `K` (`pf@06/0C`, ±300.224 W) as `K/3` per phase and
  `K` total. Meter-parser paths also call the same accumulators with decoded
  phase power. Runtime slot occupancy/order and any nonzero `K` are not
  observable in Modbus telemetry; preserved `0x1069` reads are zero/unsupported
  but do not prove runtime `K=0`. `p17` outputs are therefore mixed slot sums,
  not a clean physical meter.

| Aggregate | V120 | V112 | Traced use |
|---|---|---|---|
| `ΣP1_i` signed | yes | yes | P1 total/reporting; headroom input |
| `|ΣP1_i|` | no | yes | V112 headroom |
| `Σ|P1_i|` | not found | not found | **not** used in traced aggregates |
| `ΣP2_i` signed | yes | no | V120 corrected total and grid-limit helper |
| `Σ|P2_i|` | signed P2 / per-phase max(0) in LOAD builder | yes | V112 corrected total, LOAD reporting, grid-limit helper |

The grid-limit helper `0x934D7`/`0x92C51` also uses
`L = min(1.100110054·d, max(m−S,0))` with signed `S=ΣP2` (V120) vs
`S=Σ|P2|` (V112), feeding AC current limits (`0x8E11D`/`0x8DAAD` →
`page7` references → current control/ePWM6–11). That helper is distinct
from the phase-residual headroom `H` below.

#### 9.20.3 Headroom equations and Phase C test

```
V120 0x89952: L = min(p1B@0e, p1C@10)
  Pterm = LPF_0.059(signed ΣP1_i)   [steady-state = ΣP1_i]
  H120 = max((L − Pterm)/3, 10 W)
V112 0x8AAC5: L = min(p1B@0c, p1C@12)
  Pterm = |ΣP1_i| (raw absf32 of signed sum)
  H112 = max((L − Pterm)/3, 10 W)
```

Both floor corrected residual phases to magnitude ≥10 W preserving sign
(zero → −10 W) before max-abs/spread scaling. Measured Phase C means give
`ΣP1 = −59.44 W`, so `H120 − H112 = 2|ΣP1|/3 = 39.63 W` until the 10 W floor
binds. With floor max-abs 74.98 W and spread 100.04 W:

| Synthetic ceiling `L` (W) | `H120` (W) | `H112` (W) | `H120−H112` (W) | Residual tests binding? |
|---:|---:|---:|---:|---|
| 0 | 19.81 | 10.00 | 9.81 | both bind |
| 100 | 53.15 | 13.52 | 39.63 | both bind |
| 200 | 86.48 | 46.85 | 39.63 | V120 spread; V112 both |
| 400 | 153.15 | 113.52 | 39.63 | **neither** |
| 2,000 | 686.48 | 646.85 | 39.63 | neither |
| 16,000 | 5,353.15 | 5,313.52 | 39.63 | neither |
| 40,000 | 13,353.15 | 13,313.52 | 39.63 | neither |

Both residual tests are non-binding for **`L ≥ 240.68 W` (V120)** and
**`L ≥ 359.56 W` (V112)**. Runtime `L` is unobserved; for kW-class mode
ceilings the sign-loss/headroom arithmetic is non-binding at the observed
Phase C residual spread. Only for very low runtime ceilings (<~0.24–0.36 kW)
could it change scaling. It is a phase residual/current scaling path, not a
direct DS battery-charge setpoint; causal attribution to the Phase C operating
point is not established.

#### 9.20.4 LOAD/EPS 3×30 W provenance and non-control role

V120 DM builder `0x88174`/`0x882FC..0x8834E` uses 500-sample-averaged P2
phases (`p3B7@18/1A/1C`) plus corrections, `max(0,...)`, `×0.1` and
`f32toi16`. V112 builder `0x87804`/later (`0x87999..0x87A41`) uses the
500-sample-averaged P2-derived fields `p3B7@12/14/16 × max(p35F@1c,1)`
(helper `0x93953`), `f32toi32`; ARM parser `0x24824` (`0x24952..0x249C4`)
divides each 32-bit field by 10 with truncation. Both ARM parsers form
`0x0504` as the 16-bit sum of the three truncated phase words
(`0x25F56..0x25F5A` V120 / `0x24B54..0x24B5A` V112), and response builders
`0x201A0`/`0x1ED9C` copy the LOAD/EPS structure (`0x04001768`/`0x04002E70`)
for display; formatting routines only read those offsets. No ARM mode-0 or
DS regulation function reads the LOAD/EPS fields.

Phase B `raw=[3,3,3] total=9` means each true P2-derived phase average lies in
`[30,40) W`; each phase truncates to 30 W before the total is summed, giving
90 W although three near-40 W phases produce the observed ~120 W inverter/
battery step. Phase C `raw=[11,1,4/5]` gives intervals `[110,120)`,
`[10,20)`, `[40,50)`/`[50,60)` W. It is unsigned/clamped, 500-sample-averaged
P2 reporting, not a direct load meter and not a signed phase-power measurement.
Raw total differs from separately read phase sums in **20/2,725 cycles**
(sequential Modbus block reads straddling a DM frame refresh; two stable Phase
C examples at 11:24:13.328 and 11:25:36.328), not a different total formula.
Synthetic negative P2 is clamped to 0 in the V120 builder but rectified by
V112 `absf32` before reporting, explaining nonzero LOAD/EPS reporting under
mixed-sign conditions without a real resistive load.

#### 9.20.5 Self-use mode 0 vs Passive paths

* **ARM mode 0:** V112 `0x159C` writes `Gdes=0, Bup=+Pmax, Blo=−Pmax`;
  V120 `0x1574` default is the same using Pmax helper `0x4875C` (V112 analog
  `0x46534`). V120 adds one conditional branch if
  `((byte[0x20014228+0x6a] >> 3) & 0xf) == 3` and
  `halfword[0x2001429c+6] == 0`:
  ```
  t = raw_inv_total(0x0485) − raw_pcc_total(0x0488)
      + raw_ext_gen(0x04AE)
  [if 32-bit t+0x13 wraps, t := 0]
  avail = max(0, t − dword[0x20014228+0x4e])
  Blo = −min(Pmax, avail)        # avail==0 yields Blo=0
  ```
  Bup stays `+Pmax`, Gdes=0. Config/status/threshold identities and unit
  scaling are unproven; Labor is V112 and does not execute this branch.
  **Resolved 2026-12-23:** exact gate/threshold origin, 10 W-unit scaling and
  apparent raw-count/Watt mismatch, discharge-side propagation, default
  `0x4051=1` disable state, historical/current activation assessment and
  numerical law comparison are in
  [`selfuse-conditional-branch-0x15a2-20261223.md`](selfuse-conditional-branch-0x15a2-20261223.md).
* **Shared/ bypassed paths:** both mode-0 handlers bypass ARM Passive mode-3
  (`0x2730C`/`0x26968`) and the `0x1187` write path, and emit the same
  `B2/00` schedule frame (dispatcher `0x35760`/`0x3580C`, builder
  `0x37A54`/`0x37A90`, sender `0x2F44C`/`0x2E248`, DS parser
  `0x8B2E2`/`0x8B2A9` → `0x8DAE5`/`0x8D716`). DS handlers
  `0x8C5E8`/`0x8DC73` and regulation `0x87BA5`/`0x88507` plus
  helper/factor/allocator are **shared**; no separate Self-use DS law was
  found.
* **Per-phase/AC-side path:** DM/CLA corrected phase residuals/headroom
  (`0x89952`/`0x8AAC5` → `page3E3@00/04/08`) and grid limits feed the
  AC current-reference/ePWM6–11 chain; import/export and charge/discharge
  direction come from `3B7` feedback, hidden `3BD`/flags and schedule bounds.
  Battery requests go through DS allocator `0x876AA`/`0x87BEB` →
  `3CF/3CE@26/28` and channel state-3/4 records → DS converter stages; exact
  physical PWM/channel mapping is unproven.
* **Unbalanced Support/per-phase actuation:** DM per-phase current control
  exists, but no direct consumer of `0x1038` was found in audited DS/DM
  regulation; both sites stored `0x1038=1`, one ARI write was rejected
  `0x04`, and effective per-phase support is unverified. There is no reviewed
  writable signed per-phase active-power setpoint.
* **LOAD/EPS:** reporting/display only as above; not a Self-use control input.

#### 9.20.6 Offline simulation extension

`simulate_ds_passive.py --self-use` models `p1_p2_phase_model`,
`headroom_model`, `load_eps_phase_word/load_eps_registers`,
`selfuse_mode0_schedule`, and symmetric-mode0-vs-Passive DS comparison under
identical synthetic feedback. Example deterministic results: mixed-sign
synthetic P2 `(30,−20,40)` with P1 `(25,−75,−10)` gives V120 corrected total
−110 W vs V112 −150 W; LOAD near-40 W phases report `[3,3,3]` total 90 W;
mode-0 `(0,−400,+400)` returns `final_arg=0` at zero feedback vs Passive
`(0,50,400)` −50 W; synthetic `(x=−60,y=−220)` gives +380 W (V120) vs +320 W
(V112) under mode-0 bounds. No fitted hidden quantities or physical
validation are claimed; expected output and invariants are tested by
`verify_research.sh`.

#### 9.20.7 Matched ARI zero-PV Self-use comparison and search limits

Preserved ARI data were scanned for verified mode + zero-PV intervals (same
mode observations within ≤90 s, every included cycle PV total ≤0.1 W, 5 s
guards, no interpolation). Production snapshot
`experiment-20261219T102453Z-production-snapshot` contains two verified ARI
Self-use zero-PV windows and two Passive zero-PV windows:

| ARI window UTC | Vienna local | Mode | n | Battery W | Inverter total W | Inverter L1/L2/L3 W | LOAD/EPS W | `0x04AF` W | PCC current A | Residual P W |
|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|
| 08:47:40.965–08:51:55.069 | 09:47:40.965–09:51:55.069 | Self-use 0 | 255 | **−63.88** | **+75.80** | +41.33/−28.39/+60.55 | 171.77 | 79.69 | 7.683 | +11.92 |
| 09:25:02.794–10:03:45.484 | 10:25:02.794–11:03:45.484 | Self-use 0 | 2298 | **−51.67** | **+73.93** | +28.59/−23.90/+68.11 | 171.05 | 75.41 | 7.690 | +22.26 |
| 08:52:18.860–09:24:35.709 | 09:52:18.860–10:24:35.709 | Passive 3 | 2463 | +9.68 | +8.38 | −2.85/−22.04/+38.52 | 166.87 | 62.27 | 7.644 | +18.06 |
| 10:04:11.784–10:25:02.264 | 11:04:11.784–11:25:02.264 | Passive 3 | 1555 | +43.30 | −27.18 | +0.64/−63.17/+32.80 | 172.75 | 69.14 | 7.741 | +16.08 |

Additional preserved evidence: `experiment-20261219T085229Z-090729Z`
contains the earlier Passive schedule experiment with zero PV (08:52–09:07,
mode 3; 1,122 cycles in the scanned guarded mode window; schedule changes
inside S1/S2); `experiment-20261219T144857Z-state-dependent-passive` contains
zero-PV Passive windows in its wider export but its 14:49 and 15:08 Self-use
phases have PV ≈179–191 W, so no zero-PV Self-use window there. Passive
windows are **not** substituted for Self-use comparison.

Labor Phase C differs sharply from both ARI Self-use windows: similar high
PCC current (7.45 A vs 7.68/7.69 A) and LOAD/EPS magnitude (161 W vs 171 W),
but **opposite battery sign** (+77.67 W vs −63.88/−51.67 W) and inverter sign
(−59.64 W vs +75.80/+73.93 W), different phase mix, system load 0 vs
~75–80 W, and ARI V120005 vs Labor V112351 firmware. The ARI long-window
battery-minus-Labor-C difference is −129.3 W and inverter difference
+133.6 W. Zero-PV Self-use with connected capacitors is therefore not a
unique charging operating point; capacitor connection alone does not
determine battery/inverter direction. Existing energy-balance residual is
positive in both sites (Labor ~18 W; ARI ~12–22 W), so no new energy-balance
closure is implied.

#### 9.20.8 Viewer feasibility and recommendation

Viewer/supported commands can read/display telemetry and, with explicit
owner authorization, apply restricted operating-mode, Passive `0x1187/6`
schedule, remote power block, feed-in limitation or remote on/off commands.
It **cannot** switch capacitors/loads, write a Self-use `±Pmax` schedule,
change V120 firmware to V112, or issue a signed per-phase active setpoint;
Unbalanced Support `0x1038` is not physically commissioned and one write was
rejected `0x04`; extended ten-word Passive semantics are not physically
verified/offered. Passive mode 3 changes the control mode and uses a user
schedule rather than Self-use symmetric bounds, and historical Passive
responses are stateful/non-repeatable. Therefore **the Viewer cannot reproduce
Labor Self-use Phase C at ARI via supported commands**; Passive or power-limit
writes are not equivalent reproduction and no speculative regulation is
proposed. Natural ARI Self-use zero-PV windows can be monitored/recorded
read-only with mask/provenance flags; any future controlled physical
comparison would require separate authorization plus independent calibrated
AC/DC metering.

#### 9.20.9 Evidence classification

* **Verified static:** P1/P2 CLA equations and V112 per-phase `absf32` on
  window sums; V120/V112 corrected phases; V120 filtered signed vs V112
  absolute-total headroom; absence of `Σ|P1_i|` in traced aggregates; separate
  grid-limit helper; LOAD/EPS builder/parser/ARM-sum path and reporting-only
  ARM/DS references; ARM mode-0 schedule records and V120 conditional branch;
  shared `B2/00`/DS regulation/helper/allocator; no direct `0x1038` DS
  consumer; mask bits.
* **Verified measured arithmetic:** four-condition per-phase means, spreads,
  raw-word histograms and conversion intervals; transition onset ordering;
  LOAD total/read exceptions; ARI zero-PV Self-use/Passive windows and
  opposite-sign comparison; residual means.
* **Unproven / unavailable:** physical board net of P2 (direct-CT System A vs
  internal grid/load current vs other AC sensing), runtime P2_i, p17 slot
  occupancy/order and `K` bias, V120 config/status/threshold/Pmax identities,
  runtime `3B7/3BD/3C4/3C5/3C6/3DF/3DE/3E8/3E9` state, converter/PWM channel
  mapping, runtime headroom ceiling `L`, and causal uniqueness of the
  Labor/ARI sign difference. No production change or firmware/config/electrical
  action is authorized by this analysis.

### 9.21 Supported-command control authority to reproduce Labor's zero-PV capacitor-connected positive-charging near-zero-PCC point (2026-12-22)

> **Correction (2026-12-22, §9.22):** the combined zero-PV matrix in this
> section mixed a pre-trigger Gdes sweep with a post-trigger Blo sweep, treated
> unmeasured post-trigger Gdes/Bup/Q cells as if they supported a rank-one
> conclusion, and consequently over-stated result C. §9.22 separates matrices
> by operating state, shows from verified DS equations and preserved Dec20
> snapshots that Gdes can lift a lower-bound-limited request toward Bup, and
> revises the classification to **B — missing measurements/experiments**.
> The preserved measurements and Q/current findings below remain valid; the
> unconditional rank-one/C interpretation is superseded.

Dedicated report: [`ari-supported-command-control-authority-20261222.md`](ari-supported-command-control-authority-20261222.md).

Read-only identification over all preserved 2026-12-18..22 ARI physical
experiments and the preserved 2026-12-22 Labor capacitor-only reference. No
device, gateway, service, production database, configuration, firmware,
electrical wiring, capacitor or load was changed; no new experiment was
performed. Reusable analyzer:
`research/measurement/analyze_control_authority.py`; synthetic tests:
`research/measurement/test_control_authority.py`. Generated sanitized plots
are under
[`assets/ari-control-authority-20261222/`](assets/ari-control-authority-20261222/).
All numeric quantities below are reported inverter/device telemetry unless
explicitly labelled otherwise; no synchronized independent calibrated AC/DC
meter exists for these experiments.

#### 9.21.1 Evidence inventory, readback provenance and independent-meter boundary

* The preserved control-audit SQLite snapshot is the complete 2026-12-17..
  21 history: **80 sessions** (43 ARI `inverter_home` restored physical
  sessions, 35 ARI preparation-only sessions, 2 Labor `inverter_lab` restored
  sessions), **335 physical-command rows** (333 applied and 2
  `modbus_exception` rows), **31 refused audit events** (no transmission).
  Applied immediate FC03 readback matches are **333/333 true**, outcome
  `write_acknowledged_readback_verified` for every applied command. ARI
  command counts by UTC day are Dec17 61, Dec18 98, Dec19 63, Dec20 98 and
  Dec21 8 (plus 7 Labor Dec21 commands); no Dec22 ARI command or bundle
  exists.
* Original-state replay from captured session originals through every
  applied write/restore matches the captured state on all tracked fields
  (mode, schedule, remote power block, feed-in block, remote on/off) with
  **0 mismatches** for both devices. Auxiliary polling independently
  corroborates schedule/mode/flags transitions in 50/55 covered ARI Dec19
  checks and 7/8 covered ARI Dec21 checks; the six unverified checks are
  final schedule restores immediately followed by a mode restore before the
  next auxiliary poll (immediate FC03 readback was nevertheless verified).
* Preserved decoded time series cover Dec19 ARI (3 snapshot exports,
  1,151 + 8,043 + 13,513 source cycles deduplicated to **16,465 unique
  cycles**, 08:23:39–15:11:28 UTC, zero overlap value conflicts) and the
  Dec21 20:10–20:46 UTC window (2,462 ARI + 2,256 Labor cycles). Dec18 and
  Dec20 have **no preserved full time series**; only command-time
  pre-write electrical snapshots exist (267 ARI command snapshots across
  Dec18–21). Those snapshots preserve instantaneous values and command
  readbacks but cannot reconstruct settled pre/post windows, phase-current
  means or independent settling; they are used for context/Q-mapping and
  never as settled response fits.
* Reported PV interface power is a binary-ish condition in these files
  (roughly 180–220 W when nonzero, 0 W in zero-PV windows), including at
  night/evening snapshots. It is treated strictly as **reported PV interface
  power**: zero vs nonzero telemetry, not asserted solar irradiance. All
  Dec18/20 and Dec21 ARI command snapshots/windows report nonzero PV; the
  only preserved zero-PV ARI control sweeps are Dec19.
* **Independent measurement audit:** no synchronized calibrated AC/PCC meter,
  DC battery shunt, native CHINT capture or Emonio recording exists for any
  2026-12-18..22 ARI command experiment. The prior 2026-12-14 summarized
  Emonio reference (`emonio_compare.json`, 29 VALID 5 s records) is
  non-contemporaneous and its raw CSV is absent under the private evidence
  root; it is not used to validate these command points. The Dec22 Labor
  bundle is likewise inverter-reported only. All "equivalent measurable
  electrical behavior" statements below are therefore reported-telemetry
  statements unless marked unproven.
* **Sign conventions:** battery power positive = charging; inverter AC active
  positive = output/discharge toward AC system; **reported PCC active uses
  raw SOFAR register/decoder sign: positive export, negative import**.
  Control-audit snapshot `metrics.pcc_total_w` is the preserved
  import-positive normalizer and is converted once by multiplying by −1
  (stored as `pcc_active_power_total_raw_w` in CSV/JSON). Residual DC power is
  `P_battery + P_inverter − P_pv1 − P_pv2`.

#### 9.21.2 Reconstructed verified operating points

**Zero-PV ARI (Dec19, guarded 5 s/5 s state-run windows or 5 s-after/1 s-before
command windows; all cycles in each row have reported PV = 0):**

| Window (UTC) | Class / setting | n | Bat W | Inv total W | Inv L1/L2/L3 W | PCC raw W | LOAD/EPS W | `0x04AF` W | PCC L1/L2/L3 A | DC bus V | Residual P W |
|---|---|---:|---:|---:|---|---:|---:|---:|---|---:|---:|
| 08:47:35–08:52:05 | Self-use 0 (early) | 261 | **−63.72** | **+76.51** | +41.53/−28.20/+60.80 | −0.15 | 171.72 | 79.85 | 7.62/7.77/7.67 | 673.25 | +12.80 |
| 09:24:51–10:03:58 | Self-use 0 (long) | 2313 | **−51.76** | **+73.79** | +28.56/−23.91/+68.04 | −0.42 | 171.08 | 75.37 | 7.50/7.84/7.73 | 671.07 | +22.02 |
| 10:57:49–10:59:10 | Self-use 0 (restore fragment) | 70 | −52.43 | +63.71 | +39.71/−29.00/+51.71 | −11.29 | 170.29 | 77.86 | 7.70/7.87/7.60 | 679.17 | +11.29 |
| 11:04:03–11:04:46 | Self-use 0 (restore fragment) | 32 | −35.94 | +70.00 | +43.12/−30.31/+57.81 | −7.81 | 174.06 | 75.31 | 7.66/7.78/7.72 | missing | +34.06 |
| 08:52:29–09:00:01 | Passive `0/50/400` (pre-trigger) | 579 | +10.79 | +7.37 | +10.12/−45.72/+43.89 | −55.20 | 171.99 | 62.47 | 7.55/7.80/7.76 | 674.03 | +18.17 |
| 09:02:00–09:24:49 | Passive `0/100/400` (pre-trigger) | 1736 | +9.26 | +9.12 | −7.41/−13.25/+36.08 | −53.59 | 165.18 | 62.76 | 7.32/8.05/7.50 | 673.69 | +18.38 |
| 10:04:18–10:12:39 | Passive pre-trigger sweep Blo 15–100, Gdes −53..400 (8 windows) | 141/103/12/128/31/33/65/68 | +1.82..+12.63 | +0.23..+10.0 | mixed-sign | −50.61..−58.71 | ~164–175 | ~50–69 | ~7.3–7.64 | ~678–681 | ~13–20 |
| 10:12:39–10:13:20 | Passive `0/320/400` (triggered) | 46 | **+320.0** | **−306.30** | −91.30/−160.22/−43.04 | **−377.17** | 177.39 | 70.00 | 7.65/7.87/7.88 | 678.91 | +13.70 |
| 10:13:20–10:13:33 | Passive `0/240/400` | 8 | +240.0 | −221.25 | −60.00/−130.00/−20.00 | −300.00 | 180.00 | 78.75 | 7.65/7.84/7.87 | 679.95 | +18.75 |
| 10:13:33–10:14:01 | Passive `0/66/400` | 27 | +69.26 | −56.30 | −3.33/−75.19/+23.33 | −131.48 | 180.00 | 74.44 | 7.63/7.82/7.87 | 681.10 | +12.96 |
| 10:14:01–10:57:47 | Passive `0/50/400` (triggered) | 3283 | +50.0 | −32.17 | +1.33/−66.60/+26.46 | −104.24 | 174.99 | 72.08 | 7.62/7.81/7.76 | 678.65 | +17.83 |
| 10:59:38–10:59:58 | Passive `0/330/400` (triggered) | 17 | +330.0 | −305.29 | −70.00/−164.12/−60.00 | −380.00 | 180.00 | 75.29 | 7.72/7.82/7.72 | 679.92 | +24.71 |
| 10:59:58–11:04:01 | Passive `0/50/400` repeat (triggered) | 299 | +50.0 | −30.87 | +6.76/−70.30/+22.31 | −103.78 | 178.46 | 72.91 | 7.67/7.80/7.76 | 681.74 | +19.13 |

Key zero-PV facts: (i) Self-use can show near-zero PCC raw active power
with high PCC current (~7.5–7.9 A/phase) and high LOAD/EPS (~171 W), but its
battery is **discharging** and inverter is **outputting** in every preserved
zero-PV Self-use window. (ii) Positive battery charging in Passive mode
occurred only after the history/state trigger at 10:12:39 (`Blo=320`): before
the trigger, writes of Blo 15–136 and Gdes −53..+400 W left battery at
~1.8–12.6 W and PCC import ~51–59 W; after the trigger, identical Blo=50/100
tracks 50/100 W and PCC import grows with charging. The trigger state
persists across the later 10:59 session. (iii) Every triggered zero-PV
Passive point with positive battery charging has **negative/importing raw
PCC active power** from ~−104 W at 50 W charging to ~−380 W at 330 W charging.
(iv) Residual `P_bat + P_inv` stays positive ~+13..+25 W in these windows
(consistent with prior residual arithmetic; not an independent energy
balance).

**PV-reported nonzero operating points (not substitutable for zero-PV
target):**

| Window (UTC) | Setting | n | Reported PV1 W | Bat W | Inv total W | PCC raw W | Load W |
|---|---|---:|---:|---:|---:|---:|---:|
| 2026-12-19 11:07:12–11:12:01 | Passive Blo 350→200, Gdes −100..+100, Bup400 | 14–47 each | 183–208 | 350 / 200 / 200 / 200 / 200 / 310 / 200 | −161.8 / −0.7 / −3.8 / −1.5 / −3.2 / −125.0 / −18.1 | −235.3 / −75.0 / −76.3 / −74.3 / −72.4 / −199.8 / −90.2 | ~170–186 |
| 2026-12-19 11:24:13–11:25:24 | Self-use flags3 Q=0/−1000/+1000 raw | 19/23/23 | 190–200 | +86.84 / −32.61 / −67.83 | +82.63 / +126.52 / +54.78 | −11.05 / −3.91 / −2.61 | 180 / 180 / 172.61 |
| 2026-12-19 14:52:33–15:05:08 | Passive Blo50/100, Bup400→200→400, Gdes0 | 228–253 | 177–189 | 98.77 / 92.94 / 100.39 / 100.0 / 81.31 | +74.11 / +73.15 / +68.65 / +68.77 / +83.49 | −0.95 / −1.53 / −0.70 / −1.93 / +3.76 | 168–175 |
| 2026-12-21 20:27:30–20:44:57 | Passive Blo 200→110→150→170→120, Bup400 | 22/100/9/16/1190 | 181.5–190.8 | 200.91 / 110.0 / 150.0 / 170.0 / 120.0 | −31.36 / +65.8 / +20.0 / +10.0 / +63.24 | −105.0 / −0.20 / −40.0 / −48.75 / −4.17 | 175/179/180/180/168 |

The Dec21 ARI Passive sequence shows near-zero raw PCC at Blo=110/120 W with
positive battery charging **only while reported PV1 is ~182–191 W**; Dec21
also confirms that after triggering, reported battery tracks Blo almost
exactly in PV-supported state too. No zero-PV ARI point reaches the Labor-like
combination of positive battery charging and near-zero reported PCC.

**Dec18/20 snapshot-only sessions (pre-write instantaneous snapshots;
no settled windows):** Dec18 contains Passive Blo/Bup sweeps
(06:49/07:18/07:22/08:18/08:21/08:59/09:03/10:21/19:58/21:18/21:23), Q-target
steps (`aaf4cc04` Q raw +210/+411/−234 at 06:52–06:54; `63e7c166` Q −542 at
07:24–07:32; `32049732` Q +38/+88 then Passive at 16:11–16:16), PF flags6
PF=98 (`bc19d742`), active export/import 90 % (`fb7b756b`, `4291b2dd`),
active input 50 % (`0349efd9`), feed-in mode1 100 W (`54678d5a`) and a
mode-only session. Dec20 contains Passive Blo/Bup/Gdes sweeps
(`eaa68ad7`, `461232bd`, `d0474baa`, `0b59ff35`, `60c3d0e1`, `8feb06cf`),
Q steps (`ab61efd9`: −1000/+1000/0/−500/+500 then feed-in/mode tests;
`4ea01d3f`, `daca27fa` PF/Q plus Passive), feed-in limits and active limits
(`daca27fa` flags1). All these snapshots report nonzero PV (~120–220 W) and
lack phase-current/FULL-window fields. They provide context (for example
Q->reactive mapping below) but no settled zero-PV sensitivity evidence.

#### 9.21.3 Supported local sensitivity matrix, rank/conditioning and uncertainty

**Blo zero-PV triggered branch (6 guard-stable command windows, Blo
50–330 W):** OLS slopes (reported telemetry, W per W):

* Battery `P = +1.226 + 0.99612·Blo` (95 % CI slope
  `[0.98365, 1.00859]`, R² 0.99992, residual SD 1.37 W);
* Inverter AC `P = +14.919 − 0.98645·Blo` (CI `[−1.03527, −0.93763]`,
  R² 0.99873, residual SD 5.35 W);
* Raw PCC `P = −58.761 − 0.98874·Blo` (CI `[−1.04198, −0.93550]`,
  R² 0.99850, residual SD 5.83 W).

Equivalently versus battery power: raw PCC = `−57.51 − 0.99278·P_bat`
(CI slope `[−1.03746, −0.94810]`, residual SD 4.87 W) and inverter AC =
`+16.16 − 0.99043·P_bat` (residual SD 4.53 W). Thus within the triggered
state every +1 W of reported battery charging moves inverter AC and reported
PCC by roughly −1 W (PCC more negative/importing): a **single coupled
direction**, not independent control of charging and grid exchange.

**Gdes zero-PV pre-trigger matched sweep (Blo=30 W, Bup=200 W, Gdes −53, 10,
100, 400 W):** slopes are practically zero and 95 % CIs include zero on all
three outputs:

* Battery `+0.00173 W/W` (CI `[−0.04986, +0.05333]`, R² 0.010);
* Inverter `−0.00165 W/W` (CI `[−0.00657, +0.00328]`, R² 0.508);
* Raw PCC `+0.00294 W/W` (CI `[−0.05282, +0.05869]`, R² 0.025).

PV-supported corroboration at Blo=200/Bup=400 W, Gdes −100..+100 W
(PV1 ~198–208 W) gives battery slope exactly `0.0` (all six points exactly
200 W reported battery), inverter slope `−0.00448 W/W` (CI
`[−0.05336, +0.04440]`) and raw PCC slope `+0.01254 W/W` (CI
`[−0.03034, +0.05541]`). No detectable Gdes authority over battery/PCC was
observed in any matched sweep; its role in firmware state remains
unproven beyond this local zero result.

**Bup PV-supported contrasted pairs** (all tested Bup 200–400 W exceeded Blo
50/100 W and observed charge; no zero-PV isolated Bup contrast exists):

| Pair | ΔBup W | ΔBat W | Slope Bat W/W | ΔInv W | Slope Inv W/W | ΔPCC raw W | Slope PCC W/W |
|---|---:|---:|---:|---:|---:|---:|---:|
| Blo50 Bup400→200 (14:52→14:55) | −200 | −5.84 | +0.0292 | −0.96 | +0.0048 | −0.58 | +0.0029 |
| Blo100 Bup200→400 (14:59→15:02) | +200 | −0.39 | −0.0020 | +0.12 | +0.0006 | −1.23 | −0.0062 |
| Blo50 Bup400 repeat drift control (14:52→15:05) | 0 | −17.46 | — | +9.38 | — | +4.70 | — |

The repeat of the same Blo50/Bup400 setting drifted battery by −17.46 W and
raw PCC by +4.70 W over 12.5 min, much larger than the ±5.8 W pair contrast,
so Bup is **not identified/nonbinding in the tested range** rather than a
measured zero.

**Q full-scale step (Dec19 11:24–11:25 UTC, fixed Self-use flags=3, Q mode;
PV1 ~190–200 W; reported telemetry):**

| Q raw (%) | n | Bat W | Inv AC W | PCC raw W | Inv reactive var | Inv currents L1/L2/L3 A | PCC currents L1/L2/L3 A | Reported total PF | `0x04AF` W | Residual P W |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|
| 0 (0 %) | 19 | +86.84 | +82.63 | −11.05 | 0.0 | 1.11/1.33/1.34 | 7.46/7.75/7.79 | −1.000 | 84.21 | −20.53 |
| −1000 (−100 %) | 23 | −32.61 | +126.52 | −3.91 | +8996.5 | 12.08/11.96/12.03 | 20.47/20.90/21.00 | −0.014 | 135.22 | −106.09 |
| +1000 (+100 %) | 23 | −67.83 | +54.78 | −2.61 | −9000.0 | 14.46/14.66/14.70 | 6.17/5.94/6.01 | +0.0097 | 59.13 | −202.61 |

Within 60 s after restore (flags=0/Q=0), reported battery returned to mean
+92.36 W, inverter +82.36 W, PCC raw −0.36 W, `0x04AF` 75.45 W; Q effect
timing follows the command but active response is not a clean linear
sensitivity. Relative to Q=0, full-scale Q gives battery Δ −119.5 W and
−154.7 W (non-antisymmetric, both signs lower reported charging), inverter
Δ +43.9 W / −27.8 W, raw PCC Δ +7.1 W / +8.4 W (all within ~10 W
quantization), while reported reactive flips roughly ±9 kvar and phase
currents redistribute drastically.

Across 25 observed Q-mode/inverter-reactive pairs (Dec19 time series +
Dec18/19/20 snapshots), the reported mapping is **sign-inverted**:
`Q_var/Q_raw` median `−9.99`, range `−10.0..−8.997`, with clipping/saturation
at **±9000 var** for ±1000 raw (`+210→−2100`, `+411→−4110`, `−234→+2330`,
`−542→+5420`, `+88→−880`, `+38→−380`, `±500→∓5000`, `±200→∓2000` var).
Thus the Q mode is a real reactive-current command (large phase-current
redistribution consistent with vector addition/cancellation against the
delta-capacitor current), but it is not a verified active-power command axis.

**Supported local active matrix summary (zero-PV Passive context; W/W for
Gdes/Blo; Bup/Q unavailable for zero-PV Jacobian):**

| Input | Battery P | Inverter AC P | PCC raw P | Status / uncertainty |
|---|---|---|---|---|
| Gdes W | +0.00173 `[−0.0499,+0.0533]` | −0.00165 `[−0.0066,+0.0033]` | +0.00294 `[−0.0528,+0.0587]` | measured no significant local effect; PV-supported corroboration battery slope 0 |
| Blo W | +0.99612 `[+0.9836,+1.0086]` | −0.98645 `[−1.0353,−0.9376]` | −0.98874 `[−1.0420,−0.9355]` | supported **state-conditional** (triggered branch); pre-trigger cluster battery 1.8–20 W (mean 8.98) and PCC −58.7..−50.6 raw |
| Bup W | not identified | not identified | not identified | tested 200–400 W nonbinding above charge; repeat drift 17.5 W > pair contrast; no zero-PV isolated test |
| Q raw | not supported as zero-PV active Jacobian; PV-reported full-scale Δbat −119.5/−154.7 W | PV-reported Δinv +43.9/−27.8 W | PV-reported Δpcc raw +7.1/+8.4 W | strong reactive current/phase-current authority; active authority nonmonotonic/confounded; no zero-PV Q test |

Numeric Gdes+Blo 3×2 matrix: singular values **1.71550 and 0.0037768**,
point-estimate rank 2, **condition number 454.2**; every Gdes slope CI
includes zero and Gdes magnitudes are only ~0.1–0.3 % of Blo. Uncertainty-
aware **robust active rank = 1**; with all four declared inputs Bup/Q are
unidentified, so the full four-input active matrix is rank-deficient and the
only robust direction moves battery, inverter and raw PCC together.
Independent charging-vs-grid control is therefore not available in the
supported local model.

**Q/PF active-vs-meter discussion (reusing existing Q evidence; no new Q/PF
experiments):**

* Q adjustment plainly changes **phase-current distribution**: PCC current L1
  rises 7.46→20.47 A at Q=−100 % and falls to 6.17 A at Q=+100 %, while
  inverter current rises 1.11→12.08/14.46 A; this is consistent with physical
  reactive current adding to/cancelling the capacitive current vector.
  Reported inverter reactive reaches +8.997/−9.000 kvar with symmetric
  polarity reversal. Q does not keep reported PCC active power constant by
  control; it simply leaves it near zero within 10 W quantization in this
  PV-matched window.
* Reported active quantities under Q are **not independently resolved**.
  In the Dec19 step, PV/load were nearly stable, reported inverter AC remains
  positive output, reported raw PCC stays near zero, yet reported battery
  swings from +86.8 W (Q=0) to −32.6/−67.8 W (±100 %) and residual degrades
  from −20.5 W to −106.1/−202.6 W. This could reflect real reactive-loss/
  derating or active control interaction, internal active-estimate coupling,
  or meter phase-angle/CT error at high reactive current; the same pattern
  is not consistent in Dec18/20 snapshots (e.g. `aaf4cc04` battery stepped
  140→70→20→30 W across Q +210/+411/−234; `ab61efd9` saw +100 W at Q=0,
  −110 W at Q=+1000 and +20 W at ±500 with PV/load/time drift), and no
  independent DC/AC meter exists. Prior non-contemporaneous 6.2 kvar Emonio
  phase sensitivity (~90–109 W per degree) shows the scale at which meter
  phase error can masquerade as active power; it cannot be used to fit these
  points. Therefore Q's active effect is **unproven** and not an independent
  active control authority; no claim is made that it is meter-only.
* PF mode is not equivalent to Q mode: Dec18/20 flags6/7 PF snapshots
  (PF raw 98/−5/−50/−100) report inverter reactive only −80..+140 var.
  Dec19 flags7 PF=−5 reports `power_factor_total_reported` −0.70 (not a
  simple −0.05 scaling), `inverter_reactive_power_total` mean −107 var,
  battery +289 W and inverter −139.8 W while feed-in limit was concurrently
  active; after feed-in disable battery +347 W/inverter −47.8 W under the
  same PF setting. PF semantics/scale and its active interaction remain
  unresolved and confounded by feed-in/state.
* No internal active/reactive limit registers are exposed at runtime;
  reported Q clipping at ±9000 var is an observable ceiling, not proof of
  internal active-limit behaviour. Active export/import limits (flag bit0)
  were only tested at 50–100 % while observed |inverter active| stayed
  ≤170 W in limit states (Dec18 90 %/90 %/50 % and Dec19 22:17 input 50 %
  snapshots; Dec19 11:16 100 % time-series window), far from binding; no
  clipping or independent active authority was observed. Feed-in limitation
  was exercised only with reported PV >0 (`fi1/0`, `fi1/100`, `fi1/200`
  windows/snapshots; concurrent PV/load/state changes), never at zero PV;
  it cannot be used as an independent charge/grid setpoint. Remote on/off
  raw 0 at Dec19 08:26 stopped the inverter (battery 0 W, inverter 0 W,
  PV 0 W over 37 cycles, PCC raw −17.3 W, LOAD/EPS 160.5 W); it is an
  operational stop, not a charging/grid-control setpoint.

#### 9.21.4 Offline experimentally supported reachable-region model and plots

The model is deliberately a **union of observed state branches**, not a
fitted hidden-state controller or a memoryless transfer function:

1. **Triggered zero-PV Passive branch** (Blo 50–330 W, 6 windows):
   reported battery ≈ `1.23 + 0.9961·Blo`; raw PCC ≈
   `−57.51 − 0.9928·P_bat`; inverter AC ≈ `16.16 − 0.9904·P_bat`; residual
   ~+14..+25 W. Supported band uncertainty shown in the plot is
   ±max(10 W LSB, 1.96·residual scatter), explicitly not calibrated physical
   uncertainty. Domain: Blo 50–330 W, triggered history, zero reported PV,
   Gdes 0/Bup > Blo; positive charge drives raw PCC strongly negative
   (importing).
2. **Pre-trigger low-charge Passive branch** (15 zero-PV windows: Blo
   15–136 W, Gdes −53..+400 W): battery **1.82–20.0 W** (mean 8.98 W), raw
   PCC **−58.71..−50.61 W** (mean −54.07 W), largely insensitive to Blo/Gdes
   before the historical trigger. Blo=50/100 gave ~8–13 W before the Dec19
   Blo=320 trigger and +50 W after, a verified history gate.
3. **Zero-PV Self-use branch** (4 windows): battery **−63.7..−35.9 W**
   (discharging), inverter +63.7..+76.5 W, raw PCC −11.3..−0.15 W with PCC
   current ~7.5–7.9 A. Near-zero PCC occurs only with negative battery power;
   Self-use has no writable battery/grid setpoint.
4. **Labor capacitor-only reference (Dec22 Phase C, 249 cycles):** battery
   **+77.67 W** (V×I +80.35 W), inverter **−59.64 W** (phases
   +25.06/−74.98/−9.52 W), raw PCC **+0.56 W**, LOAD/EPS 161.08 W,
   `0x04AF` 0 W, PCC currents 7.50/7.55/7.29 A, DC bus 692.21 V, residual
   +18.03 W, PV 0 W. It has Labor-like near-zero PCC/high capacitor current
   with opposite battery/inverter signs to ARI zero-PV Self-use and lies
   outside the ARI zero-PV Passive branch (which predicts ~−135 W raw PCC at
   +78 W battery); independent physical metering is absent.
5. **PV-reported Dec21 ARI Passive points** (open markers, Blo 110–200 W,
   PV1 181–191 W): near-zero PCC raw at +110/120 W battery exists only with
   nonzero reported PV and is **excluded** from the zero-PV reachable region.
6. **Unsupported/extrapolated regions:** zero-PV positive battery charging
   with |raw PCC| ≤10 W (0 ARI observations inside; target count = 0),
   battery/Blo >330 W, positive charging in Self-use, zero-PV Q/PF/Gdes
   active decoupling, Bup below/near operating charge, and any independent
   physical energy-balance claim without calibrated meters.

Plots (deterministic SVG checked byte-for-byte by `verify_research.sh`):
[reachable region battery vs reported PCC](assets/ari-control-authority-20261222/01_battery_vs_reported_pcc_reachable_region.svg),
[supported sensitivity matrix/rank](assets/ari-control-authority-20261222/02_control_authority_sensitivity_matrix.svg),
[Q-step active power and phase currents](assets/ari-control-authority-20261222/03_q_step_active_power_and_currents.svg).

#### 9.21.5 Classification and exact limitation

**Result: C — demonstrably insufficient.**

* **Not A:** no supported command pair demonstrates independent authority over
  battery charging and grid exchange, and no zero-PV ARI operating point
  combines positive battery charging with near-zero reported PCC; no
  independent meter confirms physical equivalence.
* **Exact limitation:** the supported/documented active API is a scalar
  aggregate Passive schedule (`Gdes`/`Blo`/`Bup`) with only **one robust
  active direction** (Blo, state-conditional; rank 1; battery, inverter AC
  and raw PCC coupled ≈1:−1:−1). Gdes shows no measurable local effect over
  −53..+400 W zero-PV and −100..+100 W PV-supported; Bup is unidentified/
  nonbinding in tested 200–400 W; Q/PF strongly changes reactive current and
  phase-current distribution (PV-supported) but has no verified active DS-law
  path, nonmonotonic/confounded reported active changes, and no zero-PV
  experiment; active limits/feed-in were nonbinding or PV-confounded; no
  signed per-phase active setpoint exists in the supported commands (prior
  §9.14/§9.17 static results; Unbalanced Support write rejected once `0x04`).
  Firmware V120→V112 is a fixed control-law/measurement-boundary difference,
  not a command axis and not a justified physical energy-balance fix.
* **Why not B:** further experiments/meters could refine causal attribution
  of Q-current active coupling or close the physical energy balance, but the
  preserved matched zero-PV Blo/Gdes/Bup sweeps plus verified readbacks/
  static command paths already demonstrate the absence of independent
  charge-vs-grid authority. The missing independent AC/DC metering is a
  hard boundary for any physical claim, not evidence of hidden command
  authority. No bounded external controller is proposed.
* **Evidence classification:** *Verified measured arithmetic:* inventory/
  readback counts, state replay, all reported-window means/slopes/CIs,
  history-gated Blo branch, Gdes near-zero slopes, Bup contrast/drift, Q
  reactive mapping ±9000 var, phase-current redistribution, target count 0,
  reachable branch fits, plots. *Verified static (prior sections retained):*
  scalar Passive command path, no direct Q/PF/feed-in active DS consumer,
  absence of documented per-phase active setpoint, V120/V112 difference.
  *Unproven/unavailable:* independent physical AC/DC energy balance,
  physical truth vs meter phase-angle/CT error under Q, untraced DSP
  reactive/active coupling, runtime internal states, universal Gdes/Bup
  behaviour outside tested states, Dec18/20 settled post-step windows
  (time series absent), and causal uniqueness of Labor Phase C. No
  production software, device, firmware, electrical or configuration action
  is authorized.

### 9.22 State-specific control-authority correction and V112351 migration compatibility assessment (2026-12-22)

Two read-only investigations following §9.21: (A) a state-separated correction
of the control-authority matrix, firmware-equation check for Gdes/Bup/Q, and a
minimal experiment design; (B) a reopened comparison of all preserved
manufacturer firmware archives against the actual ARI/Labor inventories.
No device, gateway, service, production database, configuration, firmware,
electrical wiring, capacitor or load was changed; no command or update was
transmitted or installed. Reusable tools:
`research/measurement/analyze_state_specific_authority.py`,
`research/firmware/assess_v112351_migration.py` and their synthetic tests.
Sanitized outputs are in
[`assets/ari-control-authority-20261222/`](assets/ari-control-authority-20261222/)
(including `04_state_specific_sensitivity_matrices.svg`) and
[`assets/ari-migration-20261222/`](assets/ari-migration-20261222/) (full
20-requirement matrix CSV and inquiry text). A formatted technical inquiry is
[`sofar-v112351-support-inquiry-20261222.md`](sofar-v112351-support-inquiry-20261222.md).

#### 9.22.1 Correction to the §9.21 mixed-state matrix and classification

The §9.21 zero-PV Gdes slopes were measured at Blo=30/Bup=200 **before** the
Dec19 high-Blo transition, while the Blo slopes came from Blo 50–330 **after**
the transition. Those operating states have different hidden/gated DS
behaviour; combining them as rows of one Jacobian was invalid. The corrected
state-separated evidence gives:

* Pre-trigger zero-PV state: Gdes and Blo both show weak/undetectable local
  response; Bup and Q are unmeasured.
* Post-trigger zero-PV state: only Blo is measured; Gdes, Bup and Q were not
  independently varied there. They are **unknown**, never zero; the matrix rank
  cannot be concluded to be one (measured rank lower bound is 1).
* PV-supported Passive state: Blo tracks strongly; Gdes has a
  direction/threshold effect (below-threshold no effect, positive Gdes above
  threshold can lift charging to Bup), and Bup binding is a hard cap; Q is
  unmeasured in Passive.
* Self-use: Passive Gdes/Blo/Bup schedule is inactive (not applicable, not
  zero); zero-PV Q/PF was not tested.

Verified DS equations show why treating post-trigger Gdes as zero was wrong:
Gdes enters Z (`Gdes + H`) upstream of the helper clamp
`H_out = clamp(arg, B_lo, B_up)` where `B_lo/B_up` ramp toward Blo/Bup. While
the active Blo lower bound pins the output, negative/small Gdes has zero local
output derivative, but positive Gdes above a state-dependent threshold raises
the request off the Blo floor toward Bup. Preserved Dec20 PV-supported
snapshots confirm this direction: at Blo=350/Bup=400, Gdes=-300 held 312 s
reported battery 350 W; Gdes=+300 held 111 s reported battery **400 W** (=Bup);
Gdes=+100/0 reported 350 W. This is not a calibrated threshold or proof of
independent real-power/grid authority, but it invalidates the unconditional
"Gdes has no authority" and rank-one conclusions. The corrected overall result
is **B — missing measurements/experiments**: a small matched zero-PV
post-trigger test with independent metering is required (design in §9.22.5).
No bounded external controller is proposed.

#### 9.22.2 State-specific sensitivity matrices

Outputs are reported battery P, inverter AC P and raw PCC P; inputs Gdes,
Blo, Bup (W) and Q raw. `unknown` is explicit missing measurement; `N/A` means
the schedule input is inactive in Self-use. Values in brackets are 95 % CIs.
The full matrix table is also plotted in
[`04_state_specific_sensitivity_matrices.svg`](assets/ari-control-authority-20261222/04_state_specific_sensitivity_matrices.svg).

| State | Input | Battery P | Inverter AC P | Raw PCC P | Status / context |
|---|---|---|---|---|---|
| Self-use (mode 0) | Gdes/Blo/Bup | N/A | N/A | N/A | Passive schedule inactive; no writable Self-use battery/grid target. Zero-PV Self-use windows (4) had battery −63.7..−35.9 W, inverter +63.7..+76.5 W, raw PCC −11.3..−0.15 W, all discharging. |
| Self-use | Q raw | **unknown** under zero PV | **unknown** | **unknown** | PV-supported Q step observed (battery +86.84/−32.61/−67.83 W at Q=0/−1000/+1000; PCC raw −11.05/−3.91/−2.61 W) but nonmonotonic/confounded and no independent meter; no zero-PV Q test. |
| Passive pre-trigger zero-PV (Blo 15–136 W, mean battery 8.98 W) | Gdes | +0.00173 `[−0.0499,+0.0533]` | −0.00165 `[−0.0066,+0.0033]` | +0.00294 `[−0.0528,+0.0587]` | Matched Blo=30/Bup=200, Gdes −53..400 W; no detectable local response in hidden low-charge branch. |
| Passive pre-trigger zero-PV | Blo | +0.0611 `[+0.0026,+0.1196]` | −0.0304 `[−0.0863,+0.0256]` | +0.0252 `[−0.0165,+0.0669]` | 15 schedule windows; weak low-branch slope (R² 0.28) confounded with history/Gdes, far from triggered ≈1 W/W; not a normal schedule-tracking state. |
| Passive pre-trigger zero-PV | Bup | **unknown** | **unknown** | **unknown** | Observed charge 1.8–20 W far below tested Bup 200/400 W; no fixed-Blo/Gdes Bup sweep. |
| Passive pre-trigger zero-PV | Q raw | **unknown** | **unknown** | **unknown** | No Q/PF command applied in Passive. |
| Passive post-trigger zero-PV (Blo 50–330 W) | Gdes | **unknown** | **unknown** | **unknown** | No independent Gdes change occurred after the zero-PV trigger; pre-trigger and PV-supported Gdes tests are different states. |
| Passive post-trigger zero-PV | Blo | +0.99612 `[+0.98365,+1.00859]` | −0.98645 `[−1.03527,−0.93763]` | −0.98874 `[−1.04198,−0.93550]` | 6 windows; R² 0.9985–0.9999; state/history-gated. Rank lower bound 1, full rank unknown; §9.21 cross-state rank-one claim withdrawn. |
| Passive post-trigger zero-PV | Bup | **unknown** | **unknown** | **unknown** | All triggered windows used Bup=400 W with Blo≤330 W; never bound. |
| Passive post-trigger zero-PV | Q raw | **unknown** | **unknown** | **unknown** | Never tested in this state. |
| PV-supported Passive | Blo | +0.99998 `[+0.99713,+1.00284]` | −0.9552 `[−1.0673,−0.8432]` | −1.0021 `[−1.1034,−0.9008]` | 11 established-tracking windows (Dec21 n=5 + Dec19 b51 n=6; PV1 ~182–208 W). Dec21-only slopes: battery +1.0084, inverter −1.0921, PCC −1.1281 (wider CIs due n=5). |
| PV-supported Passive | Gdes | no single linear slope | −0.00448 `[−0.0534,+0.0444]` | +0.01254 `[−0.0303,+0.0554]` | Dec19 Blo200/Bup400 Gdes −100..+100 W: battery exactly 200 W throughout (below/at threshold; lower-bound pinned); Dec20 snapshot Blo350/Bup400 Gdes +300 raised battery to 350→400 W (Bup cap), +100/0 stayed 350 W. Direction/threshold/nonlinear regime. |
| PV-supported Passive | Bup | piecewise bound; **unknown** slope | **unknown**/static bound | **unknown**/static bound | Nonbinding when above request; binding cap observed at 400 W; Bup=Blo pins output; zero-PV post-trigger binding unmeasured. |
| PV-supported Passive | Q raw | **unknown** | **unknown** | **unknown** | No clean Passive Q-only test; Q/PF snapshots in Dec18/20 are mode/feed-in confounded. |

#### 9.22.3 Independent Gdes changes during established Blo tracking

Search over all preserved command histories (19 unique independent Gdes changes
with fixed Blo/Bup and dwell ≥8 s; full CSV in
`gdes_independent_changes.csv` from the analyzer) finds **no zero-PV
post-trigger Gdes change**; all established-tracking changes are PV-reported:

| When / source | Fixed Blo/Bup W | Gdes step W | Hold s | Observed under first setting | Interpretation |
|---|---|---:|---:|---|---|
| Dec18 07:20:43,07:20:53 snapshots (`6e756953`) | 137/206 | 0→55→22 | 10/27.5 | bat ~140–160 W, inverter 50→40 W, raw PCC 0 | PV-supported snapshot; weak/ambiguous (battery slightly above Blo, short holds, no time series). |
| Dec19 11:07:49,11:08:06,11:08:31 time series (`b51eb781`) | 200/400 | 0→−50→−100→+100 | 17/24.8/45.7 | bat exactly 200 W every step; inverter −0.7/−3.8/−1.5/−3.2 W; raw PCC −75.0/−76.3/−74.3/−72.4 W | Negative Gdes below lower bound has no battery effect; +100 W is at/below threshold for this Blo/Bup; reported PCC small changes within drift/quantization. |
| Dec20 11:26:29–11:28:31 snapshots (`d0474baa`) | 200/400 | 0→−100→−150→−200 | 73/49/58.8 | bat 200 W all three; inverter −20/−10/−20 W; raw PCC −80/−70/−90 W | Snapshot-only; negative Gdes cannot lower battery below active Blo lower bound. |
| Dec20 11:44:43–11:51:46 snapshots (`0b59ff35`) | 350/400 | −300→+300→+100→0 | 311.7/111.2/46.5 | under −300: bat 350 W; under +300: bat **400 W (=Bup)**; under +100: bat 350 W; under 0: bat 350 W; raw PCC −230→−290→−250→−240 W with PV 200→170→190→190 W | Snapshot-only; positive Gdes above threshold lifts charge to Bup cap; PV/load drift and no settled time series prevent exact slope/threshold calibration. Corroborates verified DS equation direction. |
| Zero-PV pre-trigger Dec19 (`496607af`, `bc71b485`) | 15–60 / 200–400 | 0↔32, 0→10, 10→100, 100→−53, −53→400 | 30–108 | battery 1.8–10.9 W, raw PCC −50.6..−60 W | Hidden low-charge branch; no measurable response. |
| Zero-PV post-trigger Dec19 | 50–330 / 400 | **none** | — | — | **Unmeasured**; no Gdes change after the high-Blo trigger. |

#### 9.22.4 Verified firmware equations: Gdes under active lower bound, Bup binding, Q under zero PV

The static equations of §9.14.7–9.14.8 were re-examined and exercised only in
the offline synthetic model (`simulate_ds_passive.py`); synthetic feedback is
not a physical calibration.

* **Gdes while the Blo lower bound is active — YES, directionally upward.**
  In Passive `P4=P5=0`; after the >600-pass dwell both variants use
  `Z = Gdes + H` (V120 `3C2@14`; V112 `3C2@30`) and propagate `Z` through
  `R24/A3C/R1e` (V120) or `R20/A24/F14` (V112) into the helper argument. The
  helper outputs `H_out = clamp(arg, B_lo, B_up)`, with `B_lo/B_up` ramped
  0.7/pass toward Blo/Bup. When `arg < Blo`, output is pinned at Blo:
  changing Gdes a little changes internal integrator/slew state but not
  `H_out` (dH_out/dGdes = 0 locally), and negative Gdes cannot lower output
  below Blo. When positive Gdes raises `arg` above Blo, `H_out` rises with
  Gdes until Bup caps it. Factor/helper flags (`3C5@22` bits7/9,
  `F15E/F146` paths, `F26`, `flag38/3E9/3E8`, `3C4@20/@22`) and runtime
  feedback/scale can shift the threshold and mask the response; those are not
  observable in Modbus telemetry. Observed Dec20 +300/Blo350/Bup400→bat400 vs
  +100/0→350 is consistent with this chain; Dec19 Blo200 ±100 no change is
  consistent with the pinned/below-threshold side.
* **Synthetic counterfactuals (zero feedback, Blo=50/Bup=400):** both variants
  gave helper output W = 50 for Gdes ≤0, then 60 at +30, 100 at +50, 200 at
  +100, 400 at ≥+200. With synthetic feedback `(x=−10,y=5,b=50,c=0)` the
  pinned boundary shifted: V120 helper = 50/70/170/270/400 at
  Gdes=−50/0/+50/+100/+200; V112 = 50/80/180/280/400. These are illustrative
  equation checks, not fitted ARI thresholds.
* **Bup binding — hard upper cap, changes effective sensitivity.**
  `H_out = clamp(arg, Blo, Bup)`. With upper bound active (`arg ≥ Bup`):
  `dH_out/dBup = +1` (while request remains above Bup), while further
  increases in Gdes or Blo (below Bup) have zero effect on the requested
  output. If `Blo = Bup`, both bounds pin the output (synthetic check:
  Blo=Bup=50 gave helper 50 W for Gdes −200..+300; Blo=Bup=100 gave 100 W).
  In synthetic Blo350/Gdes300 sweeps, helper followed Bup 350→600 W until
  the unclamped request (~600 W in that synthetic case) was reached, then
  capped. Zero-PV post-trigger never bound Bup (Blo≤330 < Bup400), so Bup
  binding under zero-PV remains **unmeasured**; observed PV-supported
  battery400 at Blo350/Bup400/Gdes+300 and Blo=Bup=400 snapshots are
  consistent with the cap.
* **Q under zero-PV — cannot be treated as independent active authority.**
  No Q/PF target (`0x1108/0x1109`) enters the `B2/00` Passive frame or the
  traced DS `87BA5`/`88507` active-power equations (§9.14/§9.16/§9.17).
  Q/PF strongly changes reactive current and phase-current distribution in
  PV-supported tests, but active battery changes were nonmonotonic/
  confounded and reported PCC active stayed near zero within 10 W
  quantization; no zero-PV Q/PF test exists and no independent calibrated
  DC/AC meter exists. Q cannot supply sustained real energy; any active
  change would be reactive-loss/derating or phase-angle/CT/estimator
  coupling, not independent real-power/grid-exchange control. A zero-PV Q
  step with independent meter can quantify that coupling but cannot create
  an independent energy source.

#### 9.22.5 Smallest informative ARI experiment (design only; not performed)

The smallest experiment that resolves the remaining **zero-PV post-trigger**
unknowns is a single authorized maintenance session with independent metering
and no changes to capacitors/loads/config/firmware/protections:

1. **Independent measurement (mandatory):** synchronized calibrated 3-phase
   AC/PCC meter (or independent meter plus native CHINT receive-only capture)
   and independent DC battery clamp/shunt, alongside existing single-owner
   ARI telemetry; no competing RS485 master, preserve 20 ms gaps.
2. **Preconditions:** zero reported PV interface; Passive mode 3; grid state
   2; no active faults/BMS protection; stable load/SOC/temperature; explicit
   owner authorization and independent electrical shutdown ready.
3. **Establish triggered state:** authorized high-Blo step (e.g.
   Blo=320/Bup=400/Gdes=0) as in Dec19, then return to Blo=100/Bup=400/Gdes=0
   and wait until reported battery tracks 100 W (target state established).
4. **Gdes lower-bound block:** fixed Blo=100/Bup=400; Gdes = −100, 0, +100,
   +200, +400 W, each settled, with repeat Gdes=0 references. This maps the
   pinned region and positive-Gdes threshold up to Bup, and tests independent
   charging above Blo.
5. **Bup-binding block:** fixed Blo=100; compare Bup=120 vs 400 at Gdes=+200 W
   (and optional Blo=Bup=120 pin). Expected signature if binding: battery
   capped at Bup, dP_bat/dBup≈+1, Gdes/Blo requests have no effect while
   pinned.
6. **Zero-PV Q block:** stable Blo=100/Bup=400/Gdes=0; flags=0 baseline then
   flags=3 Q=0, −100 %, +100 %, restore. Only this zero-PV Q test is needed
   to classify reported active coupling versus independent-meter physical
   change; do not repeat PV-supported Q/PF sweeps.
7. **Decision/restoration:** accept no sensitivity from any cell without
   settled matched data and independent meters; restore flags=0/Q=0,
   schedule=0/0/0, mode=0 and verify exact readbacks. This experiment is a
   proposal only and requires separate authorization; none of it was run.

#### 9.22.6 V112351 migration compatibility reassessment (Task B)

Reopened comparison of the preserved manufacturer archives against actual ARI
(`HYD 10KTL-3PH`, V120005/01.36, country `[3328]`, safety `[1008]`, BMS raw
`10033`, logger reference 1.22) and Labor (`HYD 8KTL-3PH`, V112351/01.08,
country `[3328]`, safety `[608]`, BMS raw `10012`, logger reference 1.10)
inventories. Three current candidate archives plus the historical Labor
V100013 archive (context only; not a migration candidate):

| Archive | Date / SHA-256 | Contents and documented compatibility |
|---|---|---|
| V112351 Austria (`HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich).zip`) | 2024-04-07; `d614acb6...597f` | ESHV_ARM (450,560 B, V112351, 07 Apr 2024, hash `b35c119b...`), ESHV_DM (`4fb592ba...`), ESHV_DS (`edc9b261...`); `safety/013-000-1051.txt` (3,033 B; header `13,00,1051`, `CS:111,136`); **no ESHV_SAFETY.bin, no BDU/BMS/PCU, no release note/compatibility statement**. |
| V120005 2025 (`...2025-04-14_V120005.zip`) | 2025-04-14 (note 2025-04-16); `0212bf7a...8927` | ESHV_ARM (`71a34724...`), DM (`0dc709d1...`), DS (`470987de...`), ESHV_SAFETY (`5769523b...`, embedded 13,00/13,01,1008) + changelog. Models HYD 5/6/8/10/15/20KTL-3PH; compatibility LSW3_15_MQTT_270A_1.10+, BTS 5K V010028, BTS 5K-BDU V010010, Chint meter only; hardware changes NA. |
| V120005 2026 (`...2026-05-07_V120005 (BDU-V010011 BMS+PCU-V010033).zip`) | 2026-05-07 (notes 2024-11-11 / 2026-04-15); `366d65fe...bcf8` | **Identical ESHV binaries** to 2025 V120005 (SHA-256 equal) plus BTS-5K_BDU_G2 V010011 (`457f394e...`), HYD3-6K-HV_BMS V010033 (`5f2ef770...`), HYD3-6K-HV_PCU V010033 (`80082334...`) and notes. BDU note fixes EEPROM read/write; BTS 5K V010033 note lists compatibility HYD 5-20KTL-3PH **V120005** and ESI 3-6K-S1 V050023 only. |
| Historical Labor V100013 (`...V100013-13-10.zip`, context) | 2023-06-23; `3b4c8ab9...0c9a` | ESHV_ARM V100010/V040021/V000001; DM/DS V100013; ESHV_SAFETY 801 headers; many safety/*-0801.txt binary blobs + USB instructions; loose historical side folder BMS V010012 / PCU V010014 / BDU V010009; no model/battery compatibility release note. |

**Compatibility matrix (full 20 rows also in
[`firmware_migration_compatibility_matrix.csv`](assets/ari-migration-20261222/firmware_migration_compatibility_matrix.csv); statuses distinguish confirmed compatible, confirmed incompatible and unknown requirement):**

| Requirement | Classification | Key evidence / limitation |
|---|---|---|
| Inverter model/rated-power applicability | **UNKNOWN** | ARI 10KTL vs Labor 8KTL; V112351 filename says 5-20KTL family but archive has no model list/release note; V120005 note explicitly lists 5/6/8/10/15/20KTL. |
| Exact hardware revision `V001` | **UNKNOWN** | Both read coarse `V001`; no board revision compatibility table; V120005 currently installed/known on ARI. |
| 14-character serial read format | **PARTIAL** (format confirmed; generation unknown) | Both units read 14-char serials; V112351 on Labor reads a 14-char serial. No serial binding metadata. |
| Serial generation/preservation across migration | **UNKNOWN** | V120005 ARM contains `%.14s` and `%.20s` serial format strings; V112351 lacks those strings and uses older `Product SN` labels; no manufacturer statement that migration preserves/regenerates ARI serial. |
| ARM firmware combination | **UNKNOWN** | V112351 ARM 07 Apr 2024 hash `b35c119b...` differs from V120005 (`71a34724...`, identical between 2025/2026); exact Labor binary hash and ARI hardware approval unavailable. |
| DM firmware combination | **UNKNOWN** | V112351 DM hash differs from V120005; target mapping inferred; no paired ARI approval. |
| DS firmware / regulation-law identity | **UNKNOWN** | V112351 DS (hash `edc9b261...`) differs from V120005 DS (`470987de...`); §9.14 verified fixed law divergence; exact match to Labor installed DS build unproven. |
| ARM+DM+DS+safety archive layout/flash combination | **UNKNOWN** | V112351 lacks ESHV_SAFETY.bin and uses external `safety/013-000-1051.txt`; V120005 embeds ESHV_SAFETY.bin; no approval to mix layouts or flash order. |
| Austrian country/region identifier | **CONFIRMED COMPATIBLE** | Country raw `[3328]` (`0x0D00`, region 13/00) same on ARI/Labor; package headers 13,00 consistent; does not prove safety-version equivalence. |
| Safety-version identity (ARI 1008 vs Labor 608 vs package 1051 vs old 801) | **CONFIRMED INCOMPATIBLE** (identity/reproduction) | Available V112351 package supplies/references **1051**, not ARI current **1008** and not Labor installed **608**; old V100013 supplies **801**. Functional approval for 1051 is a separate unknown. |
| Austrian grid-code approval of safety 1051 on ARI | **UNKNOWN** | No standards/compatibility statement in archive; must confirm 1051 is valid for ARI Austria TOR-A cos phi/grid code and protection behavior. |
| BDU dependency (ARI LCD V010011) | **UNKNOWN** | V112351 (2024-04) predates BDU V010011 note (2024-11-11) and contains no BDU; 2026 V120005 package contains matching V010011 + note. |
| BMS dependency (ARI raw 10033 inferred V010033) | **CONFIRMED INCOMPATIBLE** (documented pairing) | V010033 release note explicitly pairs with HYD V120005 and ESI 3-6K-S1 V050023 only; V112351 archive predates and omits BMS-binary. |
| PCU dependency (ARI LCD V010033) | **CONFIRMED INCOMPATIBLE** (documented pairing) | Same V010033 pairing excludes V112351; 2026 V120005 package includes PCU V010033. |
| BDU/BMS/PCU firmware included in candidate package | **CONFIRMED INCOMPATIBLE** | V112351 contains only ARM/DM/DS + safety text; cannot provide ARI battery/BDU/PCU firmware components or full-stack recovery. |
| Logger/meter compatibility | **UNKNOWN** | V120005 requires LSW3 ≥1.10 and Chint meter; V112351 has no logger/meter statement (Labor 1.10 operation is empirical only; ARI 1.22 unconfirmed). |
| Manufacturer-supported downgrade from V120005 to V112351 | **UNKNOWN** | No downgrade restriction/procedure documented; V112351 predates current ARI safety/battery firmware and V120005 feature set; 2026 notes pair battery firmware with V120005. |
| Manufacturer-supported recovery/rollback | **UNKNOWN** | No manufacturer rollback/recovery procedure or approval; local V120005 archives are preserved but not manufacturer authorization; historical USB instruction only retries update from step 5. |
| Reproduce Labor installed DS implementation | **UNKNOWN** | Version string matches Labor V112351, but exact installed build/hash and regulated hardware/safety/battery stack differ; cannot claim identical implementation without manufacturer build/hash confirmation. |
| Reproduce Labor full regulation configuration/electrical behavior | **CONFIRMED INCOMPATIBLE** | Migration alone cannot change 10K vs 8K model, safety1051 vs Labor608, BMS/BDU/PCU V010033/V010011 vs Labor older/V010012, battery limits 35/35 vs 14/14 A, DOD 80 vs 90 %, dynamic limits 2.66/13.33 vs 13.33/13.33 A, masks/basic 0x1012, logger 1.22 vs 1.10, `0x1060` response 1 vs unpopulated 0; firmware cannot resolve physical energy-balance/measurement-boundary issues. |

**Serial-number generation finding:** ARI and Labor both report 14-character ASCII
serials (complete values withheld), but the two V120005 archives' ARM binary
contains explicit localized `Numero di serie:,%.20s` / `%.14s` format strings
whereas V112351 ARM lacks those format strings and retains older `Product SN`
labels. This establishes only format compatibility for 14-char readback; no
manufacturer documentation confirms that V112351 preserves the ARI serial
unchanged or supports the V120005-era 14/20-char generation/storage path.

**Diffusion/configuration conclusion:** V112351 migration is **NO-GO** now.
Even if hardware/safety approval were obtained, flashing the available
V112351 Austria archive would install safety 1051 (not Labor 608, not current
ARI 1008), lacks ARI's newer BDU/BMS/PCU V010011/V010033 stack (whose notes
pair only with V120005), and leaves hardware/model, battery limits/DOD,
masks, logger and stored configuration differences unchanged. It therefore
cannot reproduce Labor's full regulation implementation/configuration and must
not be assumed to resolve physical energy-balance or meter-boundary issues.

#### 9.22.7 Concise SOFAR technical inquiry (draft only; not sent)

Only unresolved manufacturer questions are listed in
[`sofar-v112351-support-inquiry-20261222.md`](sofar-v112351-support-inquiry-20261222.md)
(also plain text in
[`assets/ari-migration-20261222/sofar_v112351_support_inquiry.txt`](assets/ari-migration-20261222/sofar_v112351_support_inquiry.txt)):
exact HYD 10KTL-3PH V001/serial applicability and V112351 downgrade approval;
mapping/approval of safety 1008 vs 608 vs 1051 and missing ESHV_SAFETY.bin;
V112351 compatibility with installed BDU V010011 / BMS+PCU V010033 or required
battery firmware; serial preservation/generation; approved flash order,
interruption handling and V120005 rollback/recovery; logger 1.22/CHINT/01.08
compatibility; V112351/01.08 release notes and register-semantics changes; and
whether the archive binaries are the exact builds on the HYD 8KTL-3PH
V112351/608 reference. No physical or manufacturer action is implied.

#### 9.22.8 Evidence classification

* **Verified measured arithmetic (Task A):** 4 Self-use zero-PV runs;
  pre-trigger Gdes/Blo weak slopes/CIs; post-trigger zero-PV Blo slopes/CIs;
  PV-supported Blo tracking slopes; 19 independent Gdes-change records and
  Dec20 +300 W/Blo350/Bup400→battery400 W snapshot cap; Dec19 b51 Gdes
  below-threshold battery invariance; Q PV-supported phase-current/reactive
  mapping and zero-PV missingness.
* **Verified static/offline (Task A):** DS `B2/00`/handler equations, Passive
  `P4=P5=0` branches, `Z=Gdes+H`, helper clamp `B_lo/B_up`, factor/flag paths,
  Bup/ Blo binding equations, synthetic counterfactuals, absence of traced
  Q/PF active DS consumer and prior §9.14 Q/PF path results.
* **Verified measured/archive facts (Task B):** inventory values/masks/BMS/
  LCD evidence; archive hashes/contents/release notes; country/safety raw
  identifiers and headers 1008/608/1051/801; BMS/PCU V010033 pairing note;
  serial-format string presence/absence; absence of downgrade/recovery
  documentation.
* **Unproven/unavailable:** zero-PV post-trigger Gdes/Bup/Q sensitivities and
  exact Gdes threshold/offset; Bup binding under zero-PV; independent
  calibrated AC/DC meter for any command experiment; any Q physical-vs-meter
  attribution under zero PV; V112351 hardware/safety/serial/battery approval
  and exact Labor binary build identity; manufacturer downgrade/recovery
  authorization. No production code, device, firmware, electrical or
  configuration action is authorized.

### 9.23 ARI live operating-point investigation (2026-12-22): no sustained zero-PV charging/near-zero-PCC candidate; verified state-dependent Blo tracking, unresolved post-trigger Gdes sensitivity

Read-only preservation and analysis of the operator's live ARI
(`inverter_home`, V120005 / protocol 01.36) experiment. The operator reported
that the desired Labor-like behavior "may finally have been achieved" and was
actively using Viewer manual control. Monitor/gateway services, operator
sessions, inverter settings and physical wiring were never touched; no
command, restore, firmware, configuration or service action was performed by
this investigation. Reusable analyzer and synthetic test:
`research/measurement/analyze_ari_live_operating_point.py`,
`research/measurement/test_ari_live_operating_point.py`.

#### 9.23.1 Evidence preservation and session inventory

Two separate private evidence bundles were created with read-only SQLite WAL
snapshots (raw rows, raw words, timestamps, missingness preserved; no
interpolation; no credentials/configs copied; root and telemetry SHA-256
manifests verified):

| Bundle | Window / scope UTC | Preserved raw telemetry |
|---|---|---|
| `ari-live-operating-point-20261222T145520Z` | Initial 30 min snapshot, 14:25:00–14:55:20 | 1,332 cycles, 71,463 measurements, 11,610 blocks, 843 auxiliary snapshots, 1,450 auxiliary blocks, 1,447 auxiliary values, 23 System Log events, full read-only control-audit/System Log DB snapshots, recovery snapshots, API control/readiness/latest/activity state |
| `ari-live-operating-point-20261222T150530Z-followup` | Subsequent ~10 min observation, 14:55:20–15:05:30 | 741 cycles, 39,533 measurements, 6,293 blocks, 1,313 auxiliary snapshots, 2,249 auxiliary blocks, 2,241 auxiliary values, 2 System Log events, updated read-only control-audit/System Log DB snapshots, recovery snapshots, API status/control/readiness/latest/profiles/application state |

Combined unique window is **2026-12-22 14:34:27.162–15:05:29.281 UTC**
(15:34:27–16:05:29 Vienna local CET), spanning all 12 commands of session
`cc33d297-f367-4ee2-92a7-1823ba60627e` (started 14:45:55.792 UTC, ended
`ended_after_physical_restoration` at 15:03:38.810 UTC). A total of 2,073
preserved cycle rows cover 2,070 decoded measurement cycles; communication
outcomes were 2,060 success, 10 paused and 3 partial_failure (missing samples
kept missing). Every one of the 12 physical commands was FC16-transmitted,
acknowledged and immediately FC03-readback verified (`readback_match=true`);
the operator session performed exact restoration (schedule `0/0/0`, mode
`0`). Post-session status showed both devices online, no active control
sessions and no outstanding restoration obligations.

#### 9.23.2 Automated identification of the desired point: none sustained

Cycle qualification used the preserved raw/decoded telemetry with explicit
thresholds: reported PV total ≤0.1 W, `battery1_power > 0 W`,
`inverter_active_power_total < 0 W`, and reported PCC active total near zero
(primary strict `|PCC| ≤ 10 W`, one 10 W quantisation step; relaxed
`|PCC| ≤ 20 W`, two steps), requiring a sustained run of at least 10 s/3
cycles with ≤3 s gaps. Over 2,066 cycles containing PV/battery/inverter/PCC
values:

| Criterion count | Cycles |
|---|---:|
| PV zero (≤0.1 W) | 1,717 |
| Battery positive charging | 1,787 |
| Inverter AC negative | 1,241 |
| `|PCC| ≤ 10 W` / `≤ 20 W` | 370 / 424 |
| PV zero + battery positive + inverter negative | 1,219 |
| **All four, strict `|PCC| ≤ 10 W`** | **0** |
| **All four, relaxed `|PCC| ≤ 20 W`** | **1 transient cycle** |

**No sustained interval met all four criteria** (0 strict intervals, 0 relaxed
intervals). The single relaxed-matching cycle was at **14:43:47.446 UTC
(15:43:47 Vienna)**, before the operator session began, during Self-use mode 0
with inactive schedule: battery +20 W, inverter −10 W, PCC +20 W, PV 0 W,
LOAD/EPS 170 W (raw battery power `[2]` = 20 W, inverter `[65535]` = −10 W,
PCC `[2]` = 20 W). Adjacent cycles did not satisfy the criteria; it lasted one
cycle (~0.8 s), not a sustained operating point, and its Self-use schedule was
inactive.

All configured intervals were retained rather than discarded. The closest
sustained positive-charge/negative-inverter intervals were all **Passive mode
3**, and every one had a large negative reported PCC (not near zero):

| UTC interval / Vienna local | Duration | Mode; Gdes/Blo/Bup W | Battery W | Inverter total W | PCC total W | LOAD/EPS W | PV W | DC bus V |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| 14:48:01–14:48:17 / 15:48:01–15:48:17 | 16.1 s | 3; −100/350/400 | +350.0 | −327.5 | −399.4 | 180.0 | 0 | 678.1 |
| 14:48:17–14:55:31 / 15:48:17–15:55:31 | 434.3 s | 3; −100/150/400 | +150.0 | −129.2 | −201.8 | 180.4 | 0 | 678.5 |
| 14:55:31–15:02:45 / 15:55:31–16:02:45 | 433.7 s | 3; −100/100/400 | +100.0 | −82.6 | −153.2 | 175.7 | 0 | 678.3 |
| 15:02:45–15:03:37 / 16:02:45–16:03:37 | 51.6 s | 3; −100/110/400 | +110.0 | −95.9 | −170.0 | 170.0 | 0 | 677.9 |

The only sustained zero-PV/near-zero-PCC interval was instead **Self-use mode
0 after the operator's restoration** (15:03:38–15:05:29 UTC, 110.6 s), where
battery was discharging and inverter AC positive: last-60 s tail (n=42)
battery **−60.48 W** (V×I −62.99 W, current −0.16 A), inverter **+75.0 W**,
PCC **+0.24 W**, LOAD/EPS **170.48 W**, PV 0 W, DC bus **674.13 V**, PCC mean
current **7.78 A**. That is the opposite battery/inverter sign pattern to
Labor's capacitor-only charging reference. The earlier pre-session Self-use
context (14:34:27–14:45:55 UTC) also contained PV-reported input initially
(~106 W mean; PV later 0) and mostly discharging/positive-inverter behavior;
it is preserved in the same telemetry bundle.

#### 9.23.3 Chronological verified command and electrical timeline

Values are settled-state means over the state interval after a 5 s guard
(except the final mode-0 row, which uses the last 60 s tail because
variability persisted); 10 W active-power quantisation applies. Battery
positive = charging; inverter total positive = AC output, negative = AC-side
draw; PCC uses the preserved raw telemetry sign; LOAD/EPS is the reported
P2-derived consumption-positive total. Phases are L1/L2/L3. Vienna local is
CET (UTC+1).

| Vienna local (UTC) | Verified command change → immediate readback raw words | Battery P / I | Inverter AC total (L1/L2/L3) W | PCC total (L1/L2/L3) W | LOAD/EPS total (L1/L2/L3) W | PV; DC bus | Settling; stable duration |
|---|---|---|---|---|---|---|---|
| 15:46:01 (14:46:01) | Mode 0→3 (0x1110=[3]) | +10.0 W / 0.04 A | 0 (20/−60/40) | −50 (−10/−20/−20) | 180 (70/0/110) | 0 W; — | Not isolated; 6.1 s until next command |
| 15:46:07 (14:46:07) | Schedule 0/0/0→0/166/400 (0x1187=[0,0,0,166,0,400]) | +9.29 W / 0.031 A | +10 (20/−50.7/40) | −50 (−10/−20/−20) | 180 (70/0/110) | 0 W; 679.7 V | 1.27 s; 25.0 s |
| 15:46:32 (14:46:32) | Gdes 0→+103 (0x1187=[0,103,0,166,0,400]) | +8.89 W / 0.032 A | +10 (20/−50/40) | −50 (−10/−20/−20) | 180 (70/0/110) | 0 W; 679.7 V | 1.27 s; 17.9 s |
| 15:46:50 (14:46:50) | Gdes +103→−63 ([65535,65473,0,166,0,400]) | +13.57 W / 0.042 A | +9.31 (19.3/−50/40) | −50.7 (−10.7/−20/−20) | 180 (70/0/110) | 0 W; 679.3 V | 1.27 s; 25.5 s |
| 15:47:15 (14:47:15) | Gdes −63→−100 ([65535,65436,0,166,0,400]) | +12.57 W / 0.040 A | +10 (20/−50.6/40) | −50 (−10/−20/−20) | 180 (70/0/110) | 0 W; 679.6 V | 1.25 s; 30.2 s |
| 15:47:46 (14:47:46) | Blo 166→200 ([65535,65436,0,200,0,400]) | +15.71 W / 0.048 A | +8 (20/−50/40) | −50 (−10/−20/−20) | 180 (70/0/110) | 0 W; 679.6 V | 1.27 s; 15.4 s |
| 15:48:01 (14:48:01) | Blo 200→350 ([65535,65436,0,350,0,400]) | +350.0 W / 0.88 A | −327.5 (−90/−170/−60) | −399.4 (−130/−138.1/−131.3) | 180 (70/0/110) | 0 W; 678.1 V | 5.14 s; 16.1 s |
| 15:48:17 (14:48:17) | Blo 350→150 ([65535,65436,0,150,0,400]) | +150.0 W / 0.38 A | −129.2 (−28.5/−102.5/+1.1) | −201.8 (−68.6/−68.6/−64.6) | 180.4 (69.5/0/111.0) | 0 W; 678.5 V | 4.44 s; 434.3 s |
| 15:55:31 (14:55:31) | Blo 150→100 ([65535,65436,0,100,0,400]) | +100.0 W / 0.260 A | −82.6 (−13.8/−77.9/+10.3) | −153.2 (−53.0/−50.6/−49.7) | 175.7 (66.4/5.0/104.3) | 0 W; 678.3 V | 3.81 s; 433.7 s |
| 16:02:45 (15:02:45) | Blo 100→110 ([65535,65436,0,110,0,400]) | +110.0 W / 0.28 A | −95.9 (−20/−78.7/+1.3) | −170.0 (−59.3/−59.7/−51.0) | 170 (60/10/100) | 0 W; 677.9 V | 1.30 s; 51.6 s |
| 16:03:37 (15:03:37) | Restore schedule −100/110/400→0/0/0 ([0,0,0,0,0,0]) | — | — | — | — | —; — | No cycle; mode restore 1.4 s later |
| 16:03:38 (15:03:38) | Restore mode 3→0 (0x1110=[0]) | −60.48 W / −0.16 A (tail) | +75.0 (+30/−15.2/+59.5) | +0.24 (−0.5/+1.2/−0.5) | 170.5 (61.0/10/99.5) | 0 W; 674.1 V | Threshold-settled 17.96 s; 110.6 s, oscillatory (range battery −250…+80 W, inverter −20…+340 W, PCC −70…+240 W in 82 cycles) |

All command timestamps and raw readbacks above are verified audit records; no
register word was fabricated or inferred from telemetry.

#### 9.23.4 Comparison with the published Labor capacitor-only reference

Reference: Labor Self-use Phase C (2026-12-22, 249 cycles, capacitors only,
`docs/research/labor-selfuse-rc-load-experiment-20261222.md` and §9.19–§9.22):
battery +77.67 W (V×I +80.36 W, +0.20 A), inverter total −59.64 W
(+25.06/−74.98/−9.52 W), PCC +0.56 W (mean current 7.45 A), LOAD/EPS
161.08 W (110/10/41.08 W), PV 0 W, DC bus 692.21 V, residual
`P_bat+P_inv−P_V` +18.03 W.

| Metric | Labor Phase C | ARI Passive Blo=100 (closest charging) | Δ ARI−Labor | ARI Self-use tail 60 s (near-zero PCC) | Δ ARI−Labor |
|---|---:|---:|---:|---:|---:|
| Battery P / V×I (W) | +77.67 / +80.36 | +100.0 / +104.53 | **+22.33 / +24.17** | −60.48 / −62.99 | −138.15 / −143.35 |
| Battery current (A) | +0.20 | +0.26 | +0.06 | −0.16 | −0.36 |
| Inverter total (W) | −59.64 | −82.57 | −22.93 | +75.0 | +134.64 |
| Inverter L1/L2/L3 (W) | +25.06 / −74.98 / −9.52 | −13.78 / −77.93 / +10.30 | −38.84 / −2.95 / +19.82 | +30.0 / −15.24 / +59.52 | +4.94 / +59.74 / +69.04 |
| PCC total (W) | +0.56 | −153.23 | **−153.79** | +0.24 | −0.32 |
| PCC mean current (A) | 7.45 | 7.83 | +0.38 | 7.78 | +0.33 |
| LOAD/EPS total (W) | 161.08 | 175.69 | +14.61 | 170.48 | +9.40 |
| LOAD/EPS L1/L2/L3 (W) | 110 / 10 / 41.08 | 66.44 / 4.96 / 104.30 | −43.56 / −5.04 / +63.22 | 60.95 / 10 / 99.52 | −49.05 / 0 / +58.44 |
| PV (W) | 0 | 0 | 0 | 0 | 0 |
| DC bus (V) | 692.21 | 678.31 | −13.90 | 674.13 | −18.08 |
| Residual `P_bat+P_inv−P_V` (W) | +18.03 | +17.43 | −0.60 | +14.52 | −3.51 |

**ARI did not reproduce Labor's reported electrical operating point in any
sustained interval during this session.** The closest Passive charging states
match the sign pattern (battery charging, inverter negative, PV zero, residual
~17–23 W) and have similar LOAD/EPS and PCC current, but their reported PCC
active power is strongly negative (−153 to −202 W for Blo 100–150) rather than
near zero, and battery/inverter magnitudes track Blo instead of Labor's
+77.67/−59.64 W point. The near-zero-PCC state at the end is Self-use mode 0
with opposite battery/inverter signs (discharging, positive inverter AC) and
strong oscillation, not charging. The energy-balance residual remains
positive ~14–23 W across states, similar to Labor; no independent calibrated
AC/PCC or DC battery meter existed, so reported-register comparison is all
that is established.

#### 9.23.5 Command transitions, Blo/Gdes mechanism and causality limits

State-to-state settled deltas (from preceding interval; W unless noted):

| Command transition | Mode; Gdes/Blo/Bup after | ΔBattery | ΔInverter | ΔPCC | Settling / state effect |
|---|---|---:|---:|---:|---|
| Mode 0→3 | 3; 0/0/0 | small/transitional | — | — | Enabled Passive path; baseline changed |
| Schedule 0/0/0→0/166/400 | 3; 0/166/400 | ≈0 (9.3 vs 10.0 W) | +10 | 0 | Low-charge pinned branch ~9–10 W despite Blo=166 |
| Gdes 0→+103 | 3; +103/166/400 | −0.4 | 0 | 0 | No detectable effect (low-charge state) |
| Gdes +103→−63 | 3; −63/166/400 | +4.7 | −0.7 | −0.7 | Within drift/10 W quantization |
| Gdes −63→−100 | 3; −100/166/400 | −1.0 | +0.7 | +0.7 | No detectable effect |
| Blo 166→200 | 3; −100/200/400 | +3.1 | −2.0 | 0 | Still low-charge branch ~15.7 W |
| Blo 200→350 | 3; −100/350/400 | **+334.3** | **−335.5** | **−349.4** | High-Blo trigger; 5.14 s settling to 350 W |
| Blo 350→150 | 3; −100/150/400 | **−200.0** | **+198.3** | **+197.6** | Post-trigger 1:1 battery tracking; 4.44 s |
| Blo 150→100 | 3; −100/100/400 | **−50.0** | **+46.7** | **+48.6** | Post-trigger 1:1 tracking; 3.81 s |
| Blo 100→110 | 3; −100/110/400 | **+10.0** | **−13.3** | **−16.8** | Post-trigger 1:1 tracking; 1.30 s |
| Restore schedule + mode 0 | 0; 0/0/0 | ≈−170.5 (vs Blo110) | ≈+170.9 | ≈+170.2 | Ends Passive charging; final Self-use oscillatory |

Key mechanism findings:

* **State-dependent Blo tracking reproduced.** In the initial low-charge state
  (Mode 3, Blo 166/200, Gdes varied 0→+103→−63→−100), battery stayed
  ~9–16 W and inverter ~8–10 W despite large Gdes changes and Blo=166/200.
  A single high-Blo command to **Blo=350/Bup=400/Gdes=−100** triggered a
  transition to battery **+350 W**, inverter **−327.5 W**, PCC **−399.4 W**
  with ~5.1 s settling. Subsequent Blo steps at fixed Gdes=−100/Bup=400
  tracked battery nearly 1:1 (+150→+100→+110 W for Blo 150→100→110), with
  inverter/PCC moving opposite by comparable amounts. This is consistent with
  the previously established high-Blo/DS state-dependence and helper bounds
  (§9.14/§9.18/§9.22), not a new independent control law.
* **Previously missing post-trigger Gdes sensitivity is still unresolved.**
  All three independent Gdes transitions (0→+103→−63→−100 W, fixed
  Blo=166/Bup=400) occurred **before** the Blo=350 trigger, in the
  low-charge pinned state, and produced no detectable battery/inverter/PCC
  response beyond 10 W quantization/drift. After the trigger, Gdes remained
  fixed at −100 W; only Blo was varied (150, 100, 110) before restoration.
  Therefore this session supplies **no zero-PV post-trigger Gdes step** and
  cannot resolve the missing §9.22 Gdes sensitivity/threshold or distinguish
  whether a post-trigger Gdes change would lift output off the Blo floor toward
  Bup.
* **Correlation vs causality.** The sequence is an uncontrolled, single-pass
  operator experiment with no repeated matched transitions and no independent
  calibrated AC/PCC or DC battery meter. The Blo↔battery 1:1 relationship after
  the high-Blo trigger and the lack of Gdes response before it are verified
  reported-telemetry correlations/state-specific observations; they do not
  prove a unique hidden DS state, calibrate the trigger threshold, or close
  the physical energy balance. Q/PF (`0x1105` flags/Q/PF) and active
  export/import/feed-in limits stayed unchanged throughout (`flags=0`,
  Q_raw=0, PF_raw=100, export/import raw=1000, feed-in mode/limit=0/0,
  allowed feed-in/import=0/0, timeout=0/0, remote on/off=1, unbalanced
  support=1); no Q/PF or limit effect is claimed from this session.

#### 9.23.6 Reproducibility, restoration and Viewer profile

* **Initial captured configuration** (session original snapshot, 14:45:55.792
  UTC; raw readback words preserved): mode 0, Gdes/Blo/Bup 0/0/0 W
  (`0x1110=[0]`, `0x1184=[0,0]`, `0x1187=[0,0,0,0,0,0]`), remote power block
  flags 0 / Q 0 / PF raw 100 / export 1000 / import 1000, feed-in mode/limit
  0/0, allowed feed-in/import 0/0, timeout/action 0/0, remote on/off 1,
  unbalanced support 1, Q/PF flags 0.
* **Exact chronological command sequence** is the table in §9.23.3 (all 12
  commands readback-verified; raw words listed). Required preceding
  conditions for the observed post-trigger tracking are: Passive mode 3,
  zero reported PV, the high-Blo=350 trigger sequence before lower Blo
  steps, and operator-reported physical configuration (V120005, experimental
  DC input disconnected, delta capacitors only on LOAD, no additional LOAD
  consumers — reported context, not independently measured). The observed
  final settings alone are **not sufficient** to reproduce the intermediate
  states or trigger history.
* **Verified final settings** after restoration (15:03:37–15:03:38 UTC):
  schedule 0/0/0 W (`0x1187=[0,0,0,0,0,0]`), mode 0 (`0x1110=[0]`), other
  settings unchanged; session ended after physical restoration. Post-session
  status: no active sessions, no unresolved restorations, both devices online.
* **Observed stability/limitations:** Passive post-trigger states Blo 150,
  100 and 110 were stable for 434, 434 and 52 s respectively (battery exactly
  150/100/110 W; inverter/PCC quantized scatter). Final Self-use mode 0 after
  restoration was **not stable**: 82 cycles/110.6 s had battery mean −56.3 W
  (SD 53.6, range −250…+80 W), inverter mean +77.2 W (SD 56.0, range −20…+340),
  PCC mean +5.4 W (SD 47.5, range −70…+240), load ~170 W, PV 0; the last
  60 s still had battery range/persistent transitions. The 3 partial_failure
  and 10 paused cycles are retained as missingness. No sustained charging
  near-zero-PCC point was achieved.
* **Viewer configuration profile:** The existing Viewer supports saving a
  `control_configuration_profile_v1` from current persisted/verified readback
  (mode, Passive Gdes/Blo/Bup, remote power block incl. Q/PF/limits, feed-in
  limit, remote on/off; read-only/uncommissioned fields marked) and building
  an advisory reproduction plan; it never authorizes/transmits and cannot
  encode the preceding high-Blo trigger history, hidden DS state, capacitor/DC
  wiring or guarantee state reconvergence. One pre-existing acceptance
  baseline profile exists in the local store; **no profile of this
  experiment's Passive settings was saved**, and the restored final state is
  Self-use 0/0/0. A profile could preserve the exact final Passive settings
  only if captured while those settings are applied/verified, but it would not
  preserve the required preceding sequence or physical conditions.

#### 9.23.7 Evidence classification

* **Verified measured/audit:** two sealed bundles SHA-256 verified; 2,073
  preserved cycles / 2,070 decoded cycles; 12/12 physical commands FC16
  acknowledged and immediate FC03 readback matched; exact session restoration
  and end state; per-cycle criterion counts (0 strict, 1 transient relaxed
  cycle, 0 sustained intervals); all state-interval statistics, settling times
  and Labor differences above; final Self-use oscillation; unchanged Q/PF/
  limits/feed-in settings throughout.
* **Probable/consistent-with-static evidence:** post-trigger Blo≈1:1 tracking
  and pre-trigger low-charge pinning are consistent with the prior DS
  high-Blo/helper state model; not a new firmware-law proof.
* **Unproven/unavailable:** any sustained ARI point matching all four desired
  criteria; zero-PV post-trigger Gdes sensitivity/threshold (no such step was
  performed); Bup binding under zero PV; Q/PF/limit effects (not varied);
  physical capacitor/DC/load configuration measurement; independent
  calibrated AC/PCC or DC battery energy balance; unique causal hidden-state
  identity. No production software, device, gateway, firmware, electrical or
  configuration change was made by this investigation.

**Post-window supplemental observation (15:05:30–15:09:59 UTC).** Because the
operator resumed Viewer control after the 10-minute follow-up snapshot, a third
separate read-only snapshot
(`ari-live-operating-point-20261222T150959Z-supplemental`, SHA-256 verified)
preserved the new session and its telemetry without interfering. New session
`054ff3bb-7983-4d2e-a41a-d066a7102ade` started 15:07:47.476 UTC; six verified
commands followed through 15:09:48.697 UTC: mode 0→3 (15:07:50), schedule
0/0/0→0/100/400 (15:08:00), Blo 100→338 (15:08:36), Blo→100 (15:08:49),
Blo→304 (15:09:26), and Gdes 0→−100 with Blo→100 (15:09:48). Through the
15:09:59 cutoff there was still **no sustained candidate** (0 strict/relaxed
intervals; only the same single isolated pre-session relaxed cycle earlier at
14:43:47 UTC). The new post-high-Blo Gdes step at 15:09:48 produced
battery +100 W, inverter −105.7 W, PCC −155.7 W in the short 10.4 s observed
tail—still far from near-zero PCC. The session was still active with an
outstanding restoration obligation at the cutoff and was intentionally left
untouched; this supplemental snapshot is supplementary to the primary sealed
window and does not alter §9.23's findings.

### 9.24 ARI physical execution of the supervised 100 W charging preset (2026-12-22): historical SOFAR-reported point reproduced, independent grid import remains, path history not required

Read-only investigation of the operator's manual execution of the deployed
supervised preset (`activate_100w_charging`, commit `5c27368`) in session
`aa28b882-726b-46e9-96d9-94e112ffef35` (2026-12-22 15:31:08.443–15:34:06.072
UTC). Detailed report:
[`ari-charging-preset-physical-execution-20261222.md`](ari-charging-preset-physical-execution-20261222.md);
reusable analyzer `research/measurement/analyze_ari_charging_preset.py` and
synthetic test `research/measurement/test_ari_charging_preset.py`. No
physical write, service restart, configuration change, automatic experiment
or preset modification was performed by the investigation.

**Evidence preservation.** Three SHA-256-verified private bundles were made:
the main preset bundle
(`ari-preset-physical-execution-20261222T153458Z`: 2026-12-22 15:15:00–
15:34:58 UTC, 16 min 21.6 s before activation through 52 s after restoration;
1,234 cycles, 66,406 measurements, 11,038 raw blocks, 2,448 auxiliary
snapshots, full control-audit/System Log snapshots, recovery/API state), a
supplemental window bundle preserving `054ff3bb…` and `6bc55b5a…`
(15:00–15:16 UTC), and read-only Activity/System Log exports for the preset
window. Raw private evidence remains outside Git.

**Actual execution.** The session started from restored mode 0 / schedule
0/0/0 with the same remote-power/feed-in/timeout/unbalanced configuration,
SOC 83–84 %, 8 °C, PV 0 W and identical original snapshot as §9.23. All four
stages ran in order with exact raw words and immediate FC16/FC03 readback
match: mode 3 (`0x1110=[3]` 15:31:22.072), then `0x1187` `[65535,65436,0,350,0,400]`
(15:31:23.703), `[-100/150/400]` (15:31:30.069), `[-100/100/400]`
(15:31:35.235); preset completed 15:31:42.016 (20.429 s). No stage was
skipped or already at target. Command-to-all-metric settling was 5.80 s
(350 W), 4.43 s (150 W) and 3.82 s (100 W), matching §9.23's 5.14/4.44/3.81 s.
However, the preset response check uses battery/PV telemetry only and the
intermediate 150 W stage held only 5.17 s command-to-command (0.732 s after
all-metric settling; historical 434.3 s): it passed through the historical
point but was not genuinely sustained (its short tail also had transitional
`0x04AF`=116.7 W vs 72.8 W historical). The 100 W stage was sustained for
122.1 s settled (126.4 s until the operator's manual mode-0 command at
15:33:41.664). The existing Restore & finish sequence then restored the
original schedule/mode (0x0→0x3→schedule 0/0/0→0x0, restore verified
15:34:05.978; session ended `ended_after_physical_restoration`). State at the
snapshot was mode 0, schedule 0/0/0, no restoration obligation.

**Reconstruction and comparison (SOFAR-reported telemetry).** At 100 W the new
preset matches §9.23 closely: battery +100.0 W (V×I +104.09 W, 0.26 A,
400.3 V), inverter AC total −83.86 W (−7.17/−80.48/+3.73 W phases), PCC raw
total −155.78 W (−48.49/−50.96/−56.33 W), PCC mean current 7.764 A, calculated
S/PF 5249.7 VA/−0.0297, LOAD 171.7 W, `0x04AF` 72.05 W, DC bus 675.4 V,
residual `P_bat+P_inv−P_PV` +16.14 W (vs original −82.57/−153.23 W, residual
+17.43 W; new−original differences ≤2.6 W totals, ≤6.6 W per phase, −1.2 %
calculated S). At 350 W the settled tail (3 cycles, 1.83 s) gave +350 W,
−323.3 W inverter (−100/−160/−53.3), −400 W PCC, residual +25.0 W vs original
+350/−327.5/−399.4 W, residual +22.7 W. At 150 W the 3-cycle tail (1.98 s)
gave +150/−133.3/−210 W, residual +16.7 W vs original +150/−129.2/−201.8 W,
residual +20.8 W. Dec19 high-Blo zero-PV triggers Blo=320/330 settled at
+320/+330 W battery, −306/−305 W inverter, −377/−380 W PCC, residual
+13.6/+24.7 W; Dec19 Blo=66/50 tracked +69.3/+50.0 W with residual
+13.0/+15.1 W; Dec19 PV-supported Blo=350/100 had PV ~186 W and positive
inverter AC output/near-zero PCC only with that PV support. Labor Phase C
capacitor Self-use reference: +77.67 W battery, −59.64 W inverter, PCC raw
+0.56 W, calculated S 5175.15 VA, LOAD 161.08 W, DC bus 692.21 V, residual
+18.03 W. Supplemental sessions before the preset confirmed: `054ff3bb`
low-branch Blo=100/Gdes=0 ~+9.0 W, high-Blo=338 triggered +340 W, then
Blo=100 after trigger +100 W / −80 W inverter / −153 W PCC; `6bc55b5a`
after restoration at Blo=50 stayed low-branch ~+4.6 W (no persistent trigger
state across restoration).

**Independent operator-supplied Emonio evidence and energy balance.** The
operator reports independent Emonio ~100 W active grid import while the
battery charged ~100 W during this execution, versus an earlier favorable
~37.69 W import during ~150 W battery charging. No raw Emonio timestamps/
phase/CT/boundary record is available for this execution; these observations
are explicit operator-supplied external evidence. The 100 W Emonio import is
nonzero and consistent with AC-side grid supply of ~100 W battery charging;
the earlier ~37.69 W at 150 W cannot alone supply 150 W battery charging with
PV=0 (reported inverter AC draw ~129 W + residual), so it requires an
unmeasured path, timing/boundary/phase-angle error or battery-measurement
artifact and cannot establish near-zero-grid charging. Installation topology
places Emonio upstream of the transformer-fed DC branch and CHINT on the
inverter GRID branch; SOFAR PCC is a processed/mixed reporting chain with
mask-unsupported Q, and historical Emonio/SOFAR phase discrepancies at
~−6.2 kvar show a few degrees phase error can shift tens–hundreds of W per
phase. The reported AC partition `PCC_raw ≈ inverter_raw − 0x04AF` is exact
within ~0.1 W in both new and original 100 W states, and the positive
~+16–22 W DC residual persists across new/original/Dec19/Labor states; no
independent energy balance exists.

**Path dependence / firmware interpretation.** The omitted historical
pre-trigger commands (`0/166`, `+103/166`, `−63/166`, `−100/166`,
`−100/200`) were **not required** in this run: direct mode3→`−100/350/400`
still triggered the historical 350 W response from a clean restored
configuration. The high-Blo=350 trigger itself was retained. Starting
configuration was identical (minor SOC/voltage differences); Gdes stayed
−100 W post-trigger in both new and historical runs, so zero-PV post-trigger
Gdes sensitivity remains **unresolved**. The long 150 W dwell was **not
required** for the final 100 W reported state, but the intermediate stage was
not genuinely stabilized. Verified DS clamp/helper equations
(`Z=Gdes+H`; `clamp(arg,B_lo,B_up)`) and the existing offline model
(`simulate_ds_passive.py`, direct vs via-320 replay converging under tested
constant synthetic feedback) are consistent with the observed Blo-bound
1:1 tracking; hidden internal flags/channel states remain unobservable. No
measured evidence supports omitted commands/Gdes history/intermediate dwell
as the cause of the independent grid-import discrepancy.

**Classification A–F.** A historical register settings: **yes, exactly**.
B historical battery charging response: **yes at SOFAR-reported telemetry**
(350/150/100 W plateaus; 150 W only brief, not sustained; no independent DC
meter). C historical inverter AC operating point: **yes at reported totals/
phases within quantisation** (≤1–4 W total differences; no independent AC
terminal meter). D historical PCC operating point: **SOFAR-reported registers
yes; independent physical/favorable point not reproduced/verified** (new
−155.8 W reported vs operator Emonio ~100 W at 100 W; earlier favorable
~37.69 W at 150 W not reproduced; zero-grid not achieved). E historical
phase-specific distribution: **yes at reported phase/current/PF estimates**
(≤6.6 W per 100 W inverter phase; Q mask-unsupported; no independent phase
meter). F desired independent physical energy balance: **no / not
demonstrated** (Emonio ~100 W grid import at ~100 W battery charging; positive
DC residual persists; no synchronized independent AC/DC balance).

**Evidence classification and smallest next step.** Verified measured/audit:
three sealed bundles, 4/4 stage writes/readbacks/response events, complete
timing/operating-point/diagnostics/System Log mappings and exact restoration.
Verified calculated: V×I apparent/PF/nonactive, residuals, AC reporting
partition and settling/differences. Unproven/unavailable: raw synchronized
Emonio/CHINT/DC battery metering, physical phase-angle/CT boundary truth,
hidden DS flags/channel states, post-trigger zero-PV Gdes/Bup/Q sensitivity
and unique causal path dependence. The smallest scientifically justified
next investigation is read-only synchronized independent metering during the
existing authorized workflow: repeat the supervised preset and leave the
already-persistent final 100 W state in place ≥5 min (and optionally hold
manual 150 W ≥60 s), while recording Emonio P3 per-phase, receive-only native
CHINT GRID-branch and independent calibrated DC battery clamp/shunt data with
UTC offsets and raw SOFAR words. No setting, firmware, capacitor, preset or
service change is justified before that measurement.

### 9.26 Historical 100 W charging replay: complete per-command chronology, firmware timing boundaries and additive supervised preset (2026-12-22)

Read-only offline reconstruction of the preserved 2026-12-22 manual ARI
experiment (`cc33d297-f367-4ee2-92a7-1823ba60627e`, commands 336–347), the
automated preset (`aa28b882-726b-46e9-96d9-94e112ffef35`) and the two
preserved supplemental sessions (`054ff3bb…`, `6bc55b5a…`) was completed to
define the additive supervised **Historical 100 W charging** preset. All
inputs were existing preserved private bundles; the reusable analyzer is
`research/measurement/analyze_ari_historical_replay.py` with synthetic test
`test_ari_historical_replay.py` (sanitized output remains private; no
production database, device, gateway, service, acquisition or operator
session was touched during the active physical experiment). Per operator
direction no deployment, service restart or production configuration change
was performed.

#### 9.26.1 Verified manual command sequence and historical holds

Every original command was FC16 acknowledged and immediately FC03 readback
verified (`match=true`, exact raw words). The preset-defining first nine
commands through the completed historical 100 W dwell are:

| # | Audit ID | UTC command time | Raw words / target | Historical command-to-command hold |
|---:|---:|---|---|---:|
| 1 | 336 | 14:46:01.414 | `0x1110 [3]` Passive mode 3 (stored 0/0/0) | **6.074 s** |
| 2 | 337 | 14:46:07.488 | `0x1187 [0,0,0,166,0,400]` Gdes 0 / Blo 166 / Bup 400 | **25.009 s** |
| 3 | 338 | 14:46:32.497 | `[0,103,0,166,0,400]` Gdes +103 / Blo 166 / Bup 400 | **17.930 s** |
| 4 | 339 | 14:46:50.427 | `[65535,65473,0,166,0,400]` Gdes −63 / Blo 166 / Bup 400 | **25.521 s** |
| 5 | 340 | 14:47:15.948 | `[65535,65436,0,166,0,400]` Gdes −100 / Blo 166 / Bup 400 | **30.235 s** |
| 6 | 341 | 14:47:46.183 | `[65535,65436,0,200,0,400]` Gdes −100 / Blo 200 / Bup 400 | **15.405 s** |
| 7 | 342 | 14:48:01.588 | `[65535,65436,0,350,0,400]` activation Blo 350 | **16.063 s** |
| 8 | 343 | 14:48:17.651 | `[65535,65436,0,150,0,400]` intermediate Blo 150 | **434.324 s** |
| 9 | 344 | 14:55:31.974 | `[65535,65436,0,100,0,400]` final Blo 100 | **433.672 s** |
| — | 345 | 15:02:45.646 | `[65535,65436,0,110,0,400]` Blo 110 | 51.646 s |
| — | 346 | 15:03:37.292 | restoration schedule `[0,0,0,0,0,0]` | 1.408 s |
| — | 347 | 15:03:38.699 | restoration mode `[0]` | 0.110 s to session end |

The nine preset-defining holds sum to **1004.233 s** (16 min 44.233 s). The
final 100 W hold is the command-to-command interval to the historical Blo=110
command (433.672 s). Blo=110 followed the complete 100 W dwell and preceded
restoration; it is intentionally **not** a tenth replay stage, and the
historical preset ends after the verified 100 W dwell, leaving exact
restoration to the existing **Restore & finish** workflow. The five
pre-trigger commands 337–341 are explicitly documented verified stages
(not silently added) because the objective is complete temporal and internal
regulation-state reproduction; §9.24 already showed they are not required to
reach the 350 W trigger from a clean 0/0/0 state.

#### 9.26.2 Per-command electrical chronology and window evaluation

All twelve preserved commands were evaluated separately over the initial
fresh response, settling (all-metric battery/inverter/PCC tolerance ≥20 W),
first 30 s, first 60 s, one-minute intervals and complete settled interval;
missing/paused samples remain missing. Key settled-after-5 s means (SOFAR
signs; battery +charge, inverter +AC output, PCC raw −import) and timing:

| Audit ID / state | Hold s | First fresh s | Settling s | Battery W | Inverter total W | PCC raw total W | Load W | DC bus V | Residual P W |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 336 mode 3 (stored 0/0/0) | 6.074 | 1.251 | 5.093 | +10.00 | 0.00 | −50.00 | 180.0 | — (n=2) | +10.00 |
| 337 Blo166 Gdes 0 | 25.009 | 1.265 | 1.265 | +9.29 | +10.00 | −50.00 | 180.0 | 679.7 | +19.29 |
| 338 Blo166 Gdes +103 | 17.930 | 1.265 | 1.265 | +8.89 | +10.00 | −50.00 | 180.0 | 679.7 | +18.89 |
| 339 Blo166 Gdes −63 | 25.521 | 1.267 | 1.267 | +13.57 | +9.31 | −50.69 | 180.0 | 679.3 | +22.86 |
| 340 Blo166 Gdes −100 | 30.235 | 1.252 | 1.252 | +12.57 | +10.00 | −50.00 | 180.0 | 679.6 | +22.57 |
| 341 Blo200 Gdes −100 | 15.405 | 1.270 | 1.270 | +15.71 | +8.00 | −50.00 | 180.0 | 679.6 | +23.57 |
| 342 activation Blo350 | 16.063 | 1.283 | **5.139** | +350.00 | −327.50 | −399.38 | 180.0 | 678.1 | +22.67 |
| 343 intermediate Blo150 | 434.324 | 1.265 | **4.436** | +150.00 | −129.23 | −201.81 | 180.4 | 678.5 | +20.77 |
| 344 final Blo100 | 433.672 | 1.249 | **3.807** | +100.00 | −82.57 | −153.23 | 175.7 | 678.3 | +17.43 |
| 345 Blo110 | 51.646 | 1.297 | — (not in ref map) | +110.00 | −95.90 | −170.00 | 170.0 | 677.9 | +14.10 |

The pre-trigger low branch (337–341) stayed pinned at ~9–16 W battery and
~8–10 W inverter despite large Gdes changes, with only 10 W quantisation
scatter; the high-Blo=350 command then triggered the 1:1 Blo-tracking regime
within 5.139 s. The output settles to 350/150/100 W in 5.14/4.44/3.81 s;
each first fresh telemetry cycle appears ~1.25–1.30 s after the command
(consistent with acquisition cadence plus command/poll phase).

**Comparison with the automated four-stage preset (§9.24).** The existing
`Activate 100 W charging` preset reproduced the settled total points closely
(new − original): battery 0 W at all three stages; inverter total +4.17 W
(350 W), −4.10 W (150 W), −1.29 W (100 W); PCC raw total −0.62 W, −8.19 W,
−2.55 W; DC bus −3.50/−5.12/−2.86 V; load −20.0/−20.45/−4.0 W; residual
+2.33/−4.10/−1.29 W. Its timing differed materially: command-to-command
dwells were 6.367 s (350), **5.166 s (150)** with only **0.732 s** settled
tail before the next write, and 126.429 s (100 W to operator mode 0) with
122.614 s settled tail, versus historical 16.063/434.324/433.672 s. Its
150 W settled tail also showed transitional system-load/DC-bus values
(160.0 W load, 673.4 V DC vs historical 180.4 W, 678.5 V). Thus the existing
preset reached the historical 100 W reported point but neither sustained the
intermediate historical dwell nor reproduced the full temporal path.

**Supplemental preserved sessions.** `054ff3bb…` (15:07:47–15:10:48 UTC):
mode 3 then Blo=100/Gdes=0 stayed low-branch (+9.05 W battery, +10 W
inverter, −51.43 W PCC); Blo=338 triggered +340/−313.64/−373.64 W; Blo=100
after trigger settled +100/−80.0/−153.02 W; Blo=304 settled
+300/−287.08/−361.25 W; Blo=100/Gdes=−100 settled +100/−89.13/−155.22 W.
`6bc55b5a…` (15:12:16–15:14:36 UTC): after restoration and new session,
Blo=50/Gdes=0 remained low-branch (+4.63 W battery, +9.87 W inverter,
−56.40 W PCC), confirming no persistent high-Blo trigger state survived the
mode-0/restoration boundary. Both sessions ended restored. Later operator
telemetry/audit evidence remains preserved in production storage untouched;
it was not re-queried during the active control session.

#### 9.26.3 Firmware timing: confirmed static structure versus unproven wall-clock rate

**Confirmed static (prior disassembly §9.14/§9.17/§9.18, unchanged).**
V120 DS calls regulation function `0x87BA5` once per enabled main-background
loop pass from `0x8F167`; schedule handler `0x8C5E8` parses the B2/00
Gdes/Blo/Bup frame; helper bounds `0x8AF8C` ramps at 0.7/pass; filter gain
0.05/pass; output slew ±445/pass; factor 0.002/pass; hysteresis/deadband
counters 500 passes (updates on the >500 pass), dwell counters 600 passes
(updates on >600), sum-update divider 5 passes (50 only if `3C5@22 bit6`),
and CHINT 500-sample average. These are **pass counts, not seconds**. DS
startup `0x89CB3` resets state only at initialization; later Passive schedule
writes and mode transitions do not reset filters, counters, latches `F26`,
helper bounds or derating factor.

**Identical-schedule rewrite (static vs physical).** Re-writing identical
`0x1187/6` values re-enters `0x8C5E8` with flag 1 and rewrites
Gdes/targets/P4/P5 plus the `|Gdes+H|>9` status bit, but does not clear the
DS filters/counters/latches. It is therefore not a state reset and cannot be
assumed to be a watchdog keepalive (stored Passive timeout is 0/0 disabled;
no keepalive read/write is introduced). No preserved primary bundle isolates
a controlled identical-schedule rewrite, so its physical convergence effect
remains **unproven** and is not used by the historical preset.

**Confirmed reported timing observations.** Across original manual,
automated preset and supplemental transitions, reported battery reaches a
new Blo track in ~3–5 s after write, with the first fresh cycle at ~1.25–1.3 s
and full all-metric settling ~3.8–5.8 s; independent repeats (350/150/100)
agree within ~1 s. These values include telemetry cycle latency, RS485/poll
cadence, ARM→DS update and physical current-loop/plant response.

**Unproven / not inferable.** Exact wall-clock DS pass rate (CPU clock,
interrupt load and blocking calls uncalibrated), exact runtime internal
flags/counters/filters/feedback values, whether a specific >500/>600-pass
branch had elapsed during the 434 s holds, and whether identical-schedule
rewrite changes convergence. The long historical dwells reproduce the
observed temporal/internal-state path under supervision, but the preserved
evidence does not support claiming a deterministic DS timer or a unique
hidden-state explanation.

#### 9.26.4 Additive historical preset, automatic research record and validation

The new backend-declared preset `historical_100w_charging` — **Historical
100 W charging** — is additive; `activate_100w_charging` (**Activate 100 W
charging**) is unchanged. It declares the nine verified stages above with
their exact raw words and monotonic `hold_s` (6.074, 25.009, 17.930, 25.521,
30.235, 15.405, 16.063, 434.324, 433.672 s; total 1004.233 s), plus
per-stage historical settled reference metrics. It uses only the existing
authorized `propose → review → apply` path for every write, preserves
readback/uncertainty/audit/restoration controls, and refuses:

* non-restored starting configuration (requires mode 0, schedule 0/0/0,
  timeout 0/0);
* nonzero stored Passive timeout/action (no undocumented keepalive/reset);
* insufficient command budget (9 preset writes + projected restoration
  writes must fit with reserve), insufficient authorization/session time
  (`estimated_max_duration_s` 1030 s + 60 s restoration reserve), missing
  scopes, active session conflict, recovery/uncertain writes or wrong
  device/firmware.

Historical execution uses monotonic deadlines anchored at each command start:
verification time counts inside the hold and the runner **never advances
early when a target is reached**; stages 7–9 retain activation/intermediate/
near-100 W response verification, and all stages require fresh zero-PV
telemetry. Continuous supervision during holds stops on cancellation,
telemetry staleness/missing cycle/PV nonzero, authorization/session expiry or
restoration reserve, active/unmapped fault or incomplete fault coverage, BMS
protection bits, missing BMS protection words, non-positive charge-current
limit or explicit BMS charge-permission denial. No new write path, retry,
auto-restore, automatic physical experiment or extra device polling was
added.

On every historical execution the runner automatically preserves a local
private research record under the production-data sibling directory
`control-research-records/<record_id>/` (configurable for tests): immutable
`record.json` with per-stage command/readback/hold timing and evaluations,
gzipped raw persisted telemetry/auxiliary/control-audit/System-Log snapshots
for the experiment window (using existing measurement infrastructure,
read-only), `manifest.json` and `SHA256SUMS` (mode 0700/0600). Each stage is
evaluated separately over `initial_response`, `settling`, `first_30s`,
`first_60s`, `one_minute_intervals` (partial final interval flagged) and
`complete_settled_interval`, preserving missing counts. Six outcomes remain
explicit and distinct:

* **A** historical register sequence and monotonic timing reproduced;
* **B** historical battery response at SOFAR-reported telemetry (no
  independent DC meter);
* **C** historical inverter AC operating point at SOFAR-reported total
  (no independent AC terminal meter);
* **D** historical SOFAR-reported PCC operating point (no independent/favorable
  grid claim);
* **E** historical reported per-phase distribution (no independent phase
  meter);
* **F** independent physical energy balance — **null / not evaluated** unless
  synchronized independent evidence exists; reported residual is retained
  descriptively only. Grid-power optimization is not claimed.

UI keeps the existing button and preview defaults, adds a compact preset
selector, shows historical sequence/holds/timing basis/timeout policy, live
hold remaining, per-stage holds, six outcome states and local research record
status; restore remains manual through **Restore & finish**. Additive API
routes: `GET /api/v1/ems/devices/{device_id}/control/presets/records` and
`.../records/{record_id}` (read-only local record listing/get). Offline
synthetic validation in `tests/test_control_historical_preset.py` and
`tests/test_control_historical_preset_browser.py` covers definition/
preconditions/confirmation, exact nine-command sequence and raw words,
monotonic holds/no early advance, response verification, cancellation during
the long 150 W hold, stale/PV/BMS/fault/time-reserve supervision, partial
failure/no retry, restoration and audit chains, local record windows/
missingness/outcomes, preview/UI selection/outcome/restore. No physical
write, deployment or service restart was performed; production remains at
the previously observed deployed revision (`5c27368`) until explicit owner
permission. Supervised physical execution instructions are maintained in
`docs/interactive-physical-control.md` §38.

**Classification.** Verified measured/audit: all 12 original commands and
readbacks, preserved bundle manifests, automated preset/supplemental timing
and points. Verified static: DS pass-count structure, handler/helper
addresses, reset scope and identical-schedule rewrite non-reset. Unproven:
DS wall-clock pass rate, runtime internal state values, identical-schedule
rewrite physical convergence, independent physical energy balance, and any
causal firmware explanation beyond observed reported timing/state tracking.

### 9.27 Preset removal, latest manual experiments, extended Passive/SVG firmware authority and offline adaptive EMS (2026-12-22)

Full report: [preset-removal-latest-experiments-and-adaptive-ems-20261222](preset-removal-latest-experiments-and-adaptive-ems-20261222.md);
public EMS review/controller design:
[professional-ems-adaptive-controller-20261222](professional-ems-adaptive-controller-20261222.md);
register/firmware addenda:
[passive-mode-registers](passive-mode-registers.md) §9.27 and
[remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md)
§9.27. Reusable tools: `research/measurement/analyze_ari_manual_dec22.py`,
`test_ari_manual_dec22.py`, `research/models/adaptive_ems_controller.py`,
`test_adaptive_ems_controller.py`. No physical command, automatic experiment,
deployment/restart, firmware/configuration change or Emonio use occurred.

**Preset removal.** Both experimental charging presets
(`activate_100w_charging`, `historical_100w_charging`) were removed from
runtime modules/state/API/UI/orchestration/tests (4,463 net application lines
plus 2,154 preset-test lines deleted: `control/presets.py`, `control/research_record.py`, preset hooks in
`control/interactive.py`, five `control/api.py` routes, JS/CSS/API exports and
preset tests), with `control-research-records/` moved to private evidence.
Manual mode/Passive six-word Gdes/Blo/Bup, extended opt-in scope (hidden/not
offered), AC regulation, feed-in, remote on/off, snapshots, authorization/
readback/restoration, audit chains, charts/logs/history and general EMS
recording remain; historical `interactive_control_preset_*` audit mapping is
retained.

**Evidence and latest experiments.** Two SHA-256-verified bundles cover
14:34–18:23 UTC on 2026-12-22 (ARI 15,366 cycles, Labor 13,189). Audit has 20
sessions/225 commands on 2026-12-22, all 225 readback matches; 19 ended after
physical restoration and ongoing session `3e9180ff…` (mode3 / −100/50/400
persisted through 18:23; restoration outstanding) was left untouched.
Post-edad858 sessions: `e1a69fb2` four-stage preset reached final Blo100 (held
192 s: battery 100 W, inverter −75.3 W, raw PCC −152.2 W, LOAD 248 W, residual
+24.8 W; earlier 350/150 stages only ~5 s transitional) and restored;
`586fe4c4` historical preset reproduced low-branch Gdes sweep, Blo350 trigger
(battery 350 W, inverter −317 W, PCC −400 W), 150 W held 288 s (battery 150 W,
inverter −128 W, PCC −203 W), was cancelled before the final 100 W stage and
restored; `3e9180ff` reproduced low-branch sweeps then Blo300 trigger and
tracked Blo100/50 (Blo50 held 510 s: battery 50 W, inverter −29.7 W, raw PCC
−104.5 W import, residual +20.4 W). Pre-edad858 sessions 15:37–17:49 provided
repeated trigger/tracking confirmation and nine matched post-trigger Gdes
groups: battery slope **0.0000**; within-group inverter slope +0.0069±0.0091
and raw PCC slope +0.0044±0.0096 W/W (no practical effect; Gdes −500…+154 W
and ±150 W sweeps; Bup constant 400), resolving the prior unresolved
post-trigger Gdes question as null within reported telemetry resolution. Labor
Passive `0/50/400` gave ~46–50 W reported charging with raw PCC −6.1 W mean
(median 0) for Gdes 0 and 0.0 W for Gdes −100 (LOAD ~206–209 W, PV 0,
residual ~14–16 W). Negative Blo −151 gave only a transient discharge/export;
remote on/off 0 stopped operation (median 0 W, operational stop only); feed-in
[1,0] changed dispatch at PV 0 but mode/limit semantics remain unresolved;
zero-PV small-value Q/PF tests changed reported reactive/PF without a clean
active axis, and active limit raw 0/10 did not zero output.

**Firmware authority (static; no physical commissioning).** V120005
2025-04-14 (2026-05-07 BDU ARM/DM/DS identical hashes) and V112351:
readback fills only `0x1180–0x118C`; `0x118D–0x11BF` return zero residue and
have no handlers. Accepted Passive writes are only `0x1184/2` (persisted
timeout/action, action≤1; mode3 handler checks timeout/action; action1 restores
previous mode, action0 clears; watchdog `0x27710` arms only mode3+nonzero
expired timeout), `0x1187/6` (mode3 required; no range/`Blo≤Bup` check; RAM-only
no NVM write) and `0x1189/4` (Blo/Bup with Gdes=0). `0x118D/F` and scheduler
`0x1191–0x11A9` (including `0x11A9`) are absent in both builds and have no
runtime consumer; V120 `Scheduled` is EV-charger menu text, TOU/timed rules
use separate handlers `0x1111/15` and `0x1120/16` consumed by mode1/2.
B2/00 `[Bup,Blo,Gdes,P4,P5]` from ARM runtime record reaches DS parser
`0x8C5E8`/`0x8DC73`; P4/P5 (`0x3C6@06/@08`) are consumed by DS regulation
`0x87BA5`/`0x88507` and populated by other ARM handlers (e.g. peak-shaving
`0x1130`), not by `0x118D/F`, so Gdzup/Gdzlo naming is unsupported. Remote
`0x1105–0x110B` ARM handler accepts contiguous width 1–7, forwards seven words
to DM without bitmask validation and with no NVM write; inspected DM handler
`0x8FF66`/`0x8F571` consumes flag bits 0–2 only; bits 3/4/5/8 (SVG/night) are
not referenced there and `0x110C` is mask-unsupported, so SVG is excluded from
supported control (generic G3 docs are not HYD V120005 proof; never write
bits 3+). `0x1038` exception 4 is consistent with downstream `0x82` handshake
retry failure; `0x1023/2`, `0x1069`, `0x106A/2`, `0x1104/1` handlers exist
with physical/downstream effects partly unresolved. Passive schedule writes
being RAM-only reduces NVM wear concern, but change-only/deadband/dwell
discipline remains required given unproven hardware behavior.

**Updated controllability / adaptive controller.** Zero-PV Passive authority is
scalar/coupled (Blo rank 1; Gdes null post-trigger; Bup post-trigger and
independent physical energy balance still unmeasured). Offline adaptive EMS
model (not integrated into Viewer) combines safety/interlock/manual override,
observer branch classification, budget-constrained Pareto policy, deadband/
hysteresis/slew/dwell/write budget and explicit safe fallback/commissioning
probe gating. Synthetic scenarios: ARI-like budget 180 W converges in 2 writes
to Blo100/sustained 97.7 W/import 147.7 W with 0 over-budget cycles; Labor-like
anchored profile budget 60 W 2 writes → Blo90/87.7 W/mean import 38.2 W (Pareto
Blo50 point 50 W charge/0 W synthetic import); budget 0 explicitly infeasible
(no writes); low branch refuses repeated automatic probes (mode-only write);
noise test 3 writes/3,600 s; fault/comm-loss/manual override yield safe
fallback/yield. Read-only shadow replay classifies 175 preserved ARI intervals
with no action applied.

**Classification.** Verified measured/audit: bundle windows/counts, 225/225
Dec22 readbacks, session outcomes/active cutoff state, layered operating point
statistics, post-trigger Gdes matched slopes (battery exact 0; PCC/inverter
nonsignificant), Labor/US/A manual special interventions. Verified static:
all addresses/negative handler/consumer findings above. Unproven: physical
effect of every static path, timeout seconds/restoration physics, hidden DS
state, Bup post-trigger zero-PV, zero-PV Q/PF active decoupling, independent
calibrated AC/PCC/DC energy balance, exact SVG/grid-code behavior. No
production change, physical write, deployment or service restart.

**2026-12-23 DS sign-region / internal-variable follow-up.** The 70/441
synthetic sign-difference grid was decomposed exactly and extended to the
variable/control questions in
[`ds-regulation-sign-regions-20261223.md`](ds-regulation-sign-regions-20261223.md)
(analyzer `research/measurement/analyze_ds_regulation_regions.py`). Under the
zero-feedback baseline `V120 final_arg=clamp(x-2y,±Pmax)` and
`V112=clamp(2(x-y),±Pmax)`; **40** points are strict opposite directions
(`1<x/y<2`, `y!=0`) and **30** are boundary zero-vs-nonzero (`x=y` or
`x=2y`). The difference is the V120/V112 offset-recurrence coefficient on
`x`, not absolute/per-phase/filter/hysteresis arithmetic (which affect inputs
or transients). `3B7/3BD/3C4/3C5/3C6` origins/units/updaters are tabulated;
only `3B7@00` has a close Modbus proxy (`0x0485`), while `3B7@02` and the
hidden pages/flags cannot be reconstructed or bounded from existing Modbus
telemetry. Historical ARI (`x` proxy +74 W, discharge) and Labor Phase C
(`x` proxy -60 W, charge) already have opposite `x` signs, so their opposite
battery directions do not uniquely implicate the 70-point divergence; at
ARI's positive `x` the strict-divergence region predicts the opposite
(charge) direction. Passive `Blo=50/100/200/Bup=400` gives charge-side
`final_arg` in `[-400,-Blo]` across the full synthetic grid in both versions
(conditional on the default helper branch), physically supported by current
ARI Passive `0/200/400` (+200 W) and Labor `0/50/400` (+44.33 W). Supported
external EMS route: mode 3 Passive with reviewed `Blo=100` target and
independent AC/DC metering; no config selector reproduces V112 internals;
V112 migration remains NO-GO.

**2026-12-23 battery converter channel state machine follow-up.** Further
offline analysis of `F146/F15E/3C5@22 bit7/EF00` and downstream converter
current requests is in
[`battery-converter-channel-state-machine-20261223.md`](battery-converter-channel-state-machine-20261223.md)
(analyzer/test `research/measurement/analyze_channel_transition.py`,
`research/measurement/test_channel_transition.py`; model `--channel-state`).
Key additions: exact F146 individual-slot formula/floor; asymmetric F15E
selection/F14E rewrite; new ARM `2A96C` bit8-10 flag sources (bit8 from
`0x20001059`; inspected builder does not set F15E/F15A bits 11-14); full
verified allocator/channel-reference chain; preserved zero-PV ARI low branch
4.631-27.826 W with non-triggering Blo up to 209 W and low→tracking triggers
at Blo 250-350 W (one direct Blo240 tracking), reset across mode restore.
Two hidden-state mechanisms remain consistent (bit7/F15E alternative helper
path vs downstream channel-state/EF00/factor cap); no Modbus telemetry
distinguishes them. Reviewed matched-feedback follow-up is in
[`sofar_feedback_findings.md`](sofar_feedback_findings.md) and §10 of
[`ds-regulation-sign-regions-20261223.md`](ds-regulation-sign-regions-20261223.md).
