# Advanced EMS, phase regulation and external implementation investigation

> **Reconciliation note (2026-12-21):** The Labor handover correction is
> applied here without deleting the historical record: `V112351` leaves the
> `0x1060` response word unpopulated, so raw zero on Labor does **not**
> establish that the PCC meter is disabled, unselected or absent. Earlier
> statements below decoding Labor `0x1060=[0]` as “not used” or as a confirmed
> configuration difference are superseded by that correction. The ARI-side
> static analysis in [ARI/Labor internal power regulation, DC-bus diagnostics
> and patent-guided firmware review](ari-labor-internal-power-regulation-dc-bus.md)
> (§9.12–§9.13) is preserved alongside this document's §9.13
> standalone-regulation trace; both remain static firmware evidence, not
> physical operating-behavior validation. No register, firmware, electrical,
> capacitor or service change is authorized by either analysis.
>
> **Naming correction (2026-12-22):** the older sentence below describing
> “P2 as a DM-local measured-power total” and “P1 as a model/config power
> ceiling” is superseded by §9.20 of that report. Verified CLA products are
> `P1_i` (inverter-side signed product) and `P2_i` (second internal product;
> V120 signed, V112 per-phase `abs(window sum)`); configured/limit ceilings are
> `L`/`m`/`d`. See [the 2026-12-22 Self-use phase-control report](labor-selfuse-phase-control-and-ari-comparison-20261222.md).

Status: 2026-12-19, branch `research/external-energy-management`. This is a
**read-only investigation** using existing persisted/preserved evidence,
manufacturer documents and fetched public source references. No physical
Modbus read or write, no firmware update/downgrade, no production service,
configuration, gateway-allowlist or safety-profile change, no meter emulation,
no capacitor change, and no Labor control occurred for this task. Labor
remained autonomous and read-only; the permanent delta capacitors remained
connected at both sites. External repositories/issues were inspected as
reference only; none of their code was executed. No new application write
permission, allowlist rule or control surface was added.

Private raw evidence, serials, credentials, network addresses and analysis
captures remain outside Git under `.private-evidence/`; this report contains
only sanitized findings and provenance. Existing uncommitted work in the
workspace was preserved.

## 1. Executive findings

The two permanent objectives are **not yet proven**:

* Reproducing Labor-like sustained battery charging at ARI with zero additional
  net grid active-energy consumption verified independently still requires an
  independent AC/DC measurement. ARI's near-zero-PCC charging in the retained
  2026-12-19 data was supported by PV1; zero-PV Passive charging drew
  approximately 377 W of normalized PCC import.
* Comprehensive manufacturer-supported monitoring/control through the existing
  ARI SOFAR Viewer is partly constrained by unresolved protocol-revision
  semantics and physical-response uncertainty, not by missing UI plumbing.
  The Viewer's signed LOAD/EPS information architecture is now clear; no
  per-phase EMS setpoint register is documented or verified.

Key conclusions:

| Topic | Finding | Classification |
|---|---|---|
| External implementations | Eight public repositories/issues were reviewed. They consistently corroborate the six-word Passive block (`0x1187/6`), Passive mode prerequisite `0x1110=3`, timeout `0x1184`, feed-in pair `0x1023/0x1024`, EPS control `0x1029`, and the AC LOAD/EPS `0x0500` block. No project documents a writable signed per-phase active-power target. | External reference evidence; not local hardware validation |
| Feed-in enum | A revision/community conflict persists: V1.41/§5.5 (as supplied) and V1.41/V1.43-like material describe `0 Disabled, 1 Default, 2 Total-power, 3 Phase-power`, whereas 2021/V1.22 wording, manual menu labels and several external projects differ (external code commonly exposes only 0/1/2). Only mode 1 at 100 W was physically written/read back on ARI V120005 and restored. Modes 2 and 3 are unverified; V112351 vs V120005 applicability is not established by release notes. | Documented conflict + limited physical evidence |
| Current regulation configuration | Both devices read `0x1023=[0]`, `0x1024=[0]`, `0x1038=[1]`, `0x1035=[0]`, `0x1110=[0]`, Passive setpoints `0/0/0` and timeout `0/0`. ARI differs at `0x1060=[1]` (meter) vs Labor `[0]` (not used), while both have `0x1062=[40]`. ARI `0x1029=[0]` is stale (2026-12-14) against the 2026-12-19 LCD `Enable` and Labor's stored `[1]`. | Measured/readback + unresolved stale/LCD conflict |
| Unbalanced Support | Stored `0x1038=[1]` both. One supervised ARI write `1→0` was rejected with Modbus exception `0x04`; readback stayed `1`. Do not retry or sweep. Effective per-phase behavior remains unproven. | Physical negative command evidence |
| LOAD/EPS architecture | Viewer uses signed `0x0504` total and `0x050C/0x0514/0x051C` phases (I16 ×10 W/LSB), gated by `0x0500/4`. `0x04AF` (`active_power_load_system_reported`) is a separate provisional system-load candidate, not the signed LOAD/EPS total. No other LOAD source exists in the Viewer/control/derived paths. | Confirmed source audit |
| EPS Q/S availability | `0x0500/4` declares the Q/S registers `0x0505/0506, 0x050D/050E, 0x0515/0516, 0x051D/051E` **unsupported on both** devices. They were not physically requested and there are no readbacks. Do not infer EPS Q/S from PCC Q/S, which is also mask-unsupported/raw zero. | Confirmed mask finding + unavailable physical measurement |
| Historical Labor energy | Prior findings are unchanged: 103,108 cycles, zero reported PV, 47 near-zero-PCC windows (25.93 h), reported charging 896.3 Wh (P) / 970.4 Wh (V×I), inverter AC absorbed 270.3 Wh, unexplained DC/AC residual 626.0 Wh, no negative LOAD anywhere. | Prior authoritative investigation reused |
| Battery-current offset hypothesis | Explaining the 47-window residual with current offset alone requires **0.0595 A** (P residual 626.0 Wh) or **0.0665 A** (V×I residual 700.1 Wh) at 10,528.7 V·h; explaining all reported charging requires **0.0851 A** (P) or **0.0922 A** (V×I). This is ~6–12 current LSB, far above ±0.005 A rounding; no battery DC accuracy specification exists. Per-window residual-offset median 0.0388 A (range 0.0139–0.1084). | Calculated hypothesis; not proven artifact or cause |
| Chronological reconstruction | Retained Labor net battery energy is positive each day (+105.9, +146.5, +62.0, +192.4, +203.1, +205.2 Wh; total covered net +915.0 Wh P / +993.7 Wh V×I over 34.78 h) but ~158.4 h between 33 blocks is uncovered. Inverter SOC drifts from ~88–89 % to 81–83 % across days; lifetime counters (+3.0 kWh charge, +0.8 kWh discharge over 113.7 h) and contradictory BMS/Ah fields cannot independently validate physical charging. | Measured/calculated with gaps & unresolved BMS fields |
| Natural ~44 W load steps | 93 selected episodes (49 ≥60 s, 26 ≥300 s; 5.12 h combined; 239 raw candidates) reduce battery charging while raising inverter L2/AC output and leaving PCC near zero. In 16 clean long episodes, system load 1.0→43.3→1.5 W, battery +21.0→−10.4→+42.6 W, inverter −10.0→+42.5→−12.3 W, DC bus 685.3→683.1→685.5 V; reported LOAD/EPS L2 rises while L1/L3 are nearly unchanged. | Event-aligned observational evidence |
| Emonio/reference discrepancy | The 29-record 2026-12-14 Emonio overlap reports total P +102.6 W, Q −6244.5 var, S 6251.1 VA; ARI SOFAR reports PCC P −14.1 W, estimated phase-sum S 5180.9 VA; current ratios 1.153/1.146/1.316 and S ratio 1.207. Equivalent phase-angle size: 1.07° total, 0.16°/1.29°/4.15° by phase; at 6.24 kvar, 25–45 W corresponds to 0.23–0.41°. Different measurement boundaries/CT/phase-angle remain possible. | Independent instrument evidence, non-simultaneous; hypothesis scale |
| Firmware | Official archives show distinct ESHV_ARM hashes and embedded feature strings: V112351 contains `Threephase limit`, `CT Calibration`, `Get CT Calibration Result`, `PCC Limit Scheme Config`; V120005 contains `Feed-in Priority`, `PCC Meter Control`, `Threephase Sum Limit`, `30 days SOC Calibration` (and `Start CT Calibration?`, not standalone `CT Calibration`). V120005 release notes list Feed-in priority mode and 30-day SOC calibration. Strings are not semantic proof; no migration or downgrade is recommended. | Firmware archive evidence with applicability limits |
| Standalone regulation static trace (§9.13) | `0x1035=0` reaches DM as a valid three-word standalone config (`active=0`, config-valid=1); the 10-node CAN loop is config-valid-gated, but the shared parallel correction block is explicitly zeroed while the parallel-active flag is 0 (`0x8cf31`/`0x8d45f`), so standalone does not consume stale CAN corrections. Phase-reference headroom differs at the instruction level: V112 `0x8aac5` uses `min(limits)-|P_total|`, V120 `0x89952` uses `min(limits)-P_total` on a 0.059-filtered total without `abs()`. P2 is a DM-local measured-power total; P1 is a model/config power ceiling, not a sensor. At low power with non-binding headroom the difference is algebraically present but does not change the output references; it can diverge materially only when phase demand exceeds the headroom cap or when `|P2|` approaches/exceeds the ceiling. | Static offline firmware disassembly; not operating-behavior validation |
| Passive implementation | Local implementation and external evidence agree on mode 3 prerequisite + six-word block, write-endurance caution, timeout 0/0 = no watchdog, and no automatic timeout fallback. ARI physical experiments show state/history-dependent tracking of `Blo` (identical `0/50/400` gave 97.94 W then 82.50 W in one session; ~10.8 W in an earlier session), no observed `Bup` ceiling reach, fast settling (~0.8–6.2 s), `Blo=100` exact clamping, and reported LOAD/EPS L2 redistribution without a command. | Local physical experiment + external corroboration |
| Decisive missing measurement | A synchronized independent calibrated 3-phase AC meter at the PCC/CHINT boundary **and** an independent DC battery current/voltage measurement during existing sustained zero-PV Labor charging and matched ARI states. Existing Emonio P3 can supply the AC reference with minimal preparation; a DC clamp/shunt (and optional isolated CHINT tap) is still needed to separate physical battery energy from an offset/artefact. | Unresolved blocker |

## 2. Scope, evidence classes and new analysis artifacts

Evidence is separated throughout:

| Layer | Meaning in this report |
|---|---|
| **Measured/decoded** | Retained/preserved inverter register values or independent instrument records, with timestamps/raw words in private evidence |
| **Calculated/derived** | Arithmetic integration, correlations, phase sums, residuals, sensitivity checks; assumptions stated |
| **Documented** | Manufacturer protocol/manual text or official firmware release notes/embedded labels |
| **External reference** | Public community code/issues/field logs; useful corroboration, not local hardware validation |
| **Inferred/hypothesis** | Plausible mechanism or conditional explanation; not promoted to fact |
| **Unavailable/unresolved** | No valid measurement/provenance exists; never filled with zero or guess |

New private analysis artifacts added for this investigation (ignored directory
`.private-evidence/advanced-ems-20261219/analysis/`): `offset_timeline.py` and
`offset_timeline.json`, `labor_load_steps.py` and `labor_load_steps.json/.csv`,
`labor_load_steps_clean.py` and `labor_load_steps_clean16.json`,
`preserved_analysis.py` and `preserved_analysis.json`,
`historical_predictors_ext.py` and `historical_predictors_ext.json`, and
`emonio_compare.py` and `emonio_compare.json`. They reuse only preserved
read-only exports and prior canonical Labor extraction. No live device request
was sent for these analyses.

## 3. External repositories/issues reviewed (reference only)

All repositories/issues were fetched and read as public references; no code
from them was executed. Source URLs and inspected commit references:

| Source | Commit / issue reference | Relevant files inspected | What it contributes | Limits |
|---|---|---|---|---|
| `vbartusevicius/sofarsolar-mqtt` (https://github.com/vbartusevicius/sofarsolar-mqtt) | HEAD `85967dd06573e86ae20efb35174dd1f88ee5be51` (2026-12-16) | `src/inverter/Registers.h`, `src/inverter/Inverter.cpp`, `src/inverter/PassiveWriteCache.h`, `src/inverter/InverterData.h`, `src/control/ModeController.cpp`, `src/control/Command.h`, `src/Tuning.h`, `README.md` | Passive six-register block at `0x1187` (`Gdes/Blo/Bup`); `0x1110=3` Passive; timeout `0x1184` default 0 = disabled; `0x1185` action; native battery-saver window `Gdes=0, Blo=0, Bup=maxPower`; change-only/hysteresis writes and EEPROM-endurance caution; fallback closed-loop after 10 non-honoring samples; README reports shortest selectable timeout 300 s (app-level observation, not protocol) | Targets HYD 20 KTL/HYDV2/G3 on ESP8266; not V112351/V120005-specific; community firmware, not manufacturer validation; implemented control is total-power/battery-window, not per-phase |
| `evcc-io/evcc` issues #34607 (https://github.com/evcc-io/evcc/issues/34607) and #35029 (https://github.com/evcc-io/evcc/issues/35029); PRs #34684 and #35303 | #34684 merge `35b48d19b9d2e248fdfc63fd14b51c3cce50ce31` (2026-10-14); #35303 merge `ad1ccf4876946480c016eaad555228404711ed43` (2026-10-30) | `templates/definition/meter/sofarsolar-g3.yaml`; issue/PR physical test logs | HYD-10KTL-3PH physical tests: Passive mode 3 + `0x1187` six-word block; `normal` writes `0x1110=defaultmode`; `hold`/`charge`/`holdcharge`/`discharge` have documented word patterns; forced discharge ~5 kW battery / ~7.8 kW grid export (PV+battery); holdcharge test block `0x00000000_80000001_00000000` stopped charging/exported surplus; service/optimizer modes and write-format quirk (ignored response-data-size mismatch wording in template) | One user's HYD-10KTL-3PH hardware; issue also notes a manual-test passive state persisted across restart/stop (caveat, not a controlled persistence study); template is generic HYD 5–20K-3PH; not local ARI/Labor or V112351 verification |
| `StephanJoubert/home_assistant_solarman` (https://github.com/StephanJoubert/home_assistant_solarman) | HEAD `690747497f763de0d7c99aa7c1145a7361f3e07d` (archived; Apache-2.0) | `sofar_g3hyd.yaml`, `sofar_hyd3k-6k-es.yaml`, `parser.py`, `README.md` | Read-only Home Assistant definitions; EPS group maps `0x0504` active P, `0x0505` reactive, `0x0506` apparent, phases `0x050C/0514/051C` etc; parser-based decoding; no active write path | Definitions are not physical support proof; local capability masks declare EPS Q/S unsupported; archived project; no V112351/V120005 validation |
| `davidrapan/ha-solarman` (https://github.com/davidrapan/ha-solarman) | HEAD `84982c5be1cda2c9642d87dd37e2bffd4aef6b83` | `sofar_g3.yaml`, `sofar_g3hyd.yaml`, `sofar_hybrid.yaml`, `parser.py` | V1.22-based definitions; EPS LOAD/EPS `0x0504` and phase/Q/S entries; Passive examples/comments use six-word `0x1187/6`; feed-in select maps `0x1023/2` with keys 0 Disabled / 1 Enabled / 2 Balanced; writeback grouping documented in YAML | Definitions/writeback comments only; no local hardware testing; `settings.py`/`offgrid.py`/`enums.py` are from `darkrain-nl/sofar-modbus`, not this repo |
| `wills106/homeassistant-solax-modbus` (https://github.com/wills106/homeassistant-solax-modbus) | HEAD `b561cd29a7406b50dec3a3a9992c191fd53b6017` | `plugin_sofar.py`, `plugin_sofar_old.py`, `docs/compatible-inverters.md` | Compatibility list says HYD xxKTL-3PH uses `plugin_sofar`; exposes Passive battery/grid/timeout multi-register writes, feed-in mode select (0/1/2 on 3-phase variants; 0/1 single-phase) and `0x1023/2` update button, EPS `0x1029/2` update (wait time 0), mode choices including Passive 3/Feed-In Priority 7; V1.22-derived entities | Community HA integration, not manufacturer validation; feed-in enum omits 3; no per-phase signed target; not executed locally |
| `szsz/SofarHYD3PH` (https://github.com/szsz/SofarHYD3PH) | HEAD `6d7d4e04110be9870ed60db7b0d460e828e43955` | `sofarhyd3ph.yaml`, `README.md` | ESPHome read-only monitoring; exposes LOAD `0x0504`, `0x0505`, `0x0506`, phase registers and energy/PV/battery values; documents sign conventions (battery + charge; PCC + import for its UI) | Read-only example; no writes; defines Q/S fields despite local mask-unsupported status; not local validation |
| `darkrain-nl/sofar-modbus` (https://github.com/darkrain-nl/sofar-modbus) | HEAD `90425bf724203d7fd42ee9236a436ce8da46ec78` | `README.md`, `settings.py`, `offgrid.py`, `inverter.py`, `battery.py`, `enums.py`, `variants.py`, `model.py`, `_tuner.py` | V1.22-derived library; feed-in enum only `DISABLED=0`, `ENABLED_FEED_IN_LIMITATION=1`, `ENABLED_3_PHASE_LIMIT=2`, writes `0x1023/2` together; EPS writes `0x1029` plus reserved wait=0 as 2 registers; Passive writes six-word block/timeout; modes include 0–7 (`3 Passive`, `7 Feed-In Priority`); battery pack selection writes `0x9020`; no per-phase active setpoint; README notes block writes/readback and untested settings | Library code/README, not V112351/V120005 validation; some settings explicitly noted untested by author; not executed |
| `lmatula/ha_chint_pm` (https://github.com/lmatula/ha_chint_pm) | HEAD `2b6ca266505eccb0fa4fe92b807668e233266be6` | `docs/DTSU666-20_register_map.md`, `README.md`, `const.py`, `sensor.py` | CHINT DTSU666/DTSU666-CT/DTSU666-H/DTSU666-20 register-map references; DTSU666-20 dual-channel map (`0x3000` SI floats or alternate Sungrow `0x1100/0x1200` scaled integers); documents CT model/PT ratio/config registers and multiple variants; useful passive-capture reference | Does not prove which CHINT variant/register map/ratio the site's operator-confirmed DTSU666 uses; no physical capture here; external CHINT source (ZTY0/ZTW manuals) is documentation, not local measurement |

Common external lessons:

* The six-word `0x1187/6` write (`Gdes`, `Blo`, `Bup`, high-word-first signed
  I32 W) is the community-validated block; single/partial writes fail and
  EVCC encapsulates the known response-size quirk. Local ARI physical
  readbacks also support six-word writes; extended ten-word `0x1187/10`
  remains uncommissioned and its `0x118D`/`0x118F` meaning conflicts.
* Passive mode `0x1110=3` is a prerequisite for schedule control. EVCC reaches
  normal mode by writing `0x1110=defaultmode`; external projects disagree on
  feed-in mode 3 and differ on timeout/fallback handling.
* No reviewed external project provides a signed per-phase EMS target.
  Unbalanced Support is an inverter-side mode; LOAD/EPS phase fields are
  monitoring definitions, not per-phase actuation.
* Write-endurance caution is consistent: `sofarsolar-mqtt` reads `0x1184` and
  suppresses unchanged periodic writes (timeout 0 => no keepalive), while EVCC
  writes only on mode transitions. Neither is a manufacturer endurance proof.

## 4. Feed-in and regulation register configuration audit

### 4.1 Feed-in enum conflict and firmware applicability

The feed-in limitation mode register `0x1023` is revision-sensitive. The
available evidence does not justify selecting one enum interpretation:

| Source/version | Feeding mode definition | Qualification |
|---|---|---|
| 2021-10-14 PDF / V1.22 workbook (Documented candidate) | 0 disabled; 1 default anti-backflow; 2 average/other wording; V1.22 row 506 adds “phase power mode” 3 while its range says 0–2; manual V13.2 §5.11 menu labels `Disable` / `Three-phase` / `Feed-in Limit` lack an explicit numeric map | Text/revision inconsistency; not V120005/01.36-specific |
| User-supplied V1.41 §5.5 enum claim | `0 Disabled, 1 Default mode, 2 Total power mode, 3 Phase power mode` | Conflicts with earlier 2021/V1.22 text and external implementations; not independently tied to installed firmware |
| V1.41/V1.43 material in prior research | 0 disabled, 1 default, 2 total-power, 3 phase-power; manual §5.11 describes Feed-in limit (sum of feeding phases, disregards importing phases) vs 3-phase limit (sum of all feed-in phases, CT/phase correlation required) | Generic G3 documents; not V120005/V112351 release notes |
| External projects | `darkrain-nl/sofar-modbus`: 0 Disabled, 1 Feed-in limitation, 2 3-phase limit; `wills106`: same 0/1/2 for X3; `davidrapan`: 0 Disabled, 1 Enabled, 2 Balanced; EVCC does not implement feed-in mode 3; `wills106` exposes Feed-In Priority mode 7 in mode enum | Community implementations, not manufacturer validation; may target other firmware/protocol versions |

**Applicability assessment:** ARI uses `V120005` / protocol `01.36`; Labor uses
`V112351` / protocol `01.08`. The inspected V120005 release note (dated
2025-04-16) lists Feed-in priority mode (`PV excess power priority feed to the
grid`) and 30-day SOC calibration, but says nothing about `0x1023` numeric enum
values; the V112351 Austria archive has no inspected release note stating the
same. V120005 release note also lists `Meter: Chint meter(Only)` compatibility.
Only ARI V120005/01.36 has physical write evidence for feed-in mode 1 / 100 W
(`0x1023/2=[1,1]` acknowledged and read back, then restored to `[0,0]` on
2026-12-18 in Self-use mode). Modes 2 and 3 were **not** physically tested on
either device; they remain unverified, not implemented as an assumption, and
not a recommended next write.

### 4.2 Current stored regulation/configuration readbacks

Latest successful persisted FC03 readbacks (raw words preserved; timestamps
UTC). Masks are capability declarations, not semantic validation.

| Parameter | Register/mask | ARI raw (latest timestamp) | Labor raw (latest timestamp) | Notes / uncertainty |
|---|---|---|---|---|
| Feed-in limitation mode | `0x1023/1`; `config_basic_mask` supported both | `[0]` (2026-12-19T11:22:04.294631, command verified readback) | `[0]` (2026-12-18T16:39:10.025973) | Earlier 2026-12-11/14 reads also `[0]`; disabled; enum semantics revision-conflicted |
| Feed-in power limit | `0x1024/1`; supported both | `[0]` (2026-12-19T11:22:04.294631) | `[0]` (2026-12-18T16:39:10.296120) | 2021/V1.22 U16 ×100 W vs V1.41/V1.43 I16 ×0.1 kW; signedness/scale/group write not proven on installed firmware |
| Unbalanced Support | `0x1038/1`; supported both | `[1]` (2026-12-14T17:13:02.302387) | `[1]` (2026-12-18T16:39:10.625114) | Enabled both; one ARI write `1→0` on 2026-12-17 rejected exception `0x04`, readback stayed `1`; effective phase behavior unresolved |
| Parallel Control (prerequisite) | `0x1035/1`; supported both | `[0]` (2026-12-14T17:13:02.232010) | `[0]` (2026-12-18T16:39:10.466328) | Disabled; satisfies documented prerequisite only |
| EPS control | `0x1029/1`; `config_basic_mask` supported both; `0x102A/1` wait time | `[0]` (2026-12-14T17:13:01.724096) | `[1]` (2026-12-14T17:13:03.501877) | ARI stored `[0]` is **stale** against 2026-12-19 LCD `EPS Mode Control: Enable`; operator reports enabled both. No fresh digital read; not treated as current mismatch |
| PCC sample source mode | `0x1060/1`; `config_battery_mask` declares unsupported both | `[1]` (2026-12-14T17:13:01.572405) | `[0]` (2026-12-14T17:13:03.320601) | ARI electricity-meter mode vs Labor not used; strongest confirmed PCC acquisition configuration difference; mask contradiction preserved; no write |
| CT ratio | `0x1062/1`; supported both | `[40]` (2026-12-16T07:41:56.074611) | `[40]` (2026-12-17T08:11:11.650594) | Configured ratio 40 both; relation to native CHINT ratio/calibration unresolved |
| PCC bias / purchase group | `0x1069/1`, `0x106A/1`, `0x106B/1`; `config_battery_mask` declares all unsupported both | `[0,0,0]` (2026-12-14T17:13:01.502368; grouped research read, mask exception) | `[0,0,0]` (2026-12-14T17:13:03.221031; grouped research read, mask exception) | Decoded deviation 0 W / purchase control disabled / purchase limit 0.0 W; **conflicts with ARI 2026-12-11/19 LCD `PCC Buy Power Control 0003.0kW`**; raw zeros are not promoted to confirmed setting |
| Energy storage mode | `0x1110/1`; `remote_control_mask` supports | `[0]` (2026-12-19T17:52:13.616563) | `[0]` (2026-12-19T15:04:42.698206) | Both Self-use `0`; Passive mode `3` physically tested on ARI only and restored |
| Remote on/off | `0x1104/1`; supported both | `[1]` (2026-12-19T17:52:07.495416) | `[1]` (2026-12-19T11:26:02.650151) | Power-on; remote control flags `0x1105=[0]`; physical remote on/off session separately commissioned ARI only (not part of this read-only task) |
| Passive timeout/action | `0x1184/1`, `0x1185/1`; Remote3 mask supports | `[0,0]` (2026-12-19T17:52:08.501447) | `[0,0]` (2026-12-18T09:15:00.376211) | Timeout 0 disables timeout; action 0 force standby inert while disabled; no write procedure |
| Passive setpoints | `0x1187/2` Gdes, `0x1189/2` Blo, `0x118B/2` Bup; Remote3 mask supports | `[0,0,0,0,0,0]` (2026-12-19T17:52:09.636235) | `[0,0,0,0,0,0]` (2026-12-18T09:15:07.864475) | All 0 W; I32 W high-word-first; current restored state |
| Extended Passive fields | `0x118D/2` allowed feed-in, `0x118F/2` allowed import; Remote3 mask supports | `0x1187/10 = [0,0,0,0,0,0,0,0,0,0]` (2026-12-19T17:52:14.574131) | not freshly acquired in current DB window | V1.41/V1.43 semantic labels conflict with 2021 `Gdzup/Gdzlo`; zero raw words do not resolve sign/scope; ten-word write not commissioned |
| Remote power block | `0x1105/1` flags, `0x1106/1` export %, `0x1107/1` import %, `0x1108/1` reactive %, `0x1109/1` PF, `0x110A/1` speed, `0x110B/1` response | `0x1105=[0]` (2026-12-19T11:25:24.585742); other values last read in prior research; all default/inactive | `0x1105=[0]` (2026-12-18T16:39:13.975581); default/inactive | Remote1 mask identical `[15,65535,65535,4095]`; some 2026-12-18 physical commands verified/restored on ARI; not per-phase target |

Additional masks: `remote_control_mask` `[15,65535,65535,4095]` both,
`remote3_mask` `[0,1023,65535,65535]` both, `config_basic_mask`
`[16895,25598,30,65535]` (ARI) vs `[16895,25598,26,65535]` (Labor),
`config_battery_mask` `[0,4,2047,65535]` both. The only observed basic-mask
difference is ARI-only support for `0x1012` (Labor mask clear); do not
generalize one mask difference into protocol semantics.

### 4.3 Passive and remote register definitions (documented + external)

| Register | Type/scale/sign | Documented meaning | External/evidence notes | Local status |
|---|---|---|---|---|
| `0x1110/1` | U16 mode | 0 Self-use, 1 TOU, 2 Timed, 3 Passive, 4 Peak Shaving; V1.22 also names 5/6; external adds 7 Feed-In Priority | EVCC writes 3 then six-word block; normal mode writes captured default mode | Both current `[0]`; ARI mode 3 physically verified/restored; 5/6/7 intentionally unresolved |
| `0x1184/1` | U16 s | Passive timeout, 0 disables; 0…65535 | `sofarsolar-mqtt` reads it at boot/hourly, keeps no keepalive when 0; README reports shortest app-selectable value 300 s | Stored `[0]` both; no writes planned |
| `0x1185/1` | U16 | 0 force standby, 1 restore previous mode | V1.41/V1.43: Standby / Hold last state; effect under active converter unverified | Stored `[0]` both; inert while timeout 0 |
| `0x1187/2` | I32 W, high word first | Gdes: **+ grid import / − export** | Six-word community block; EVCC hold/charge/holdcharge/discharge patterns | ARI physical writes/readbacks verified; `Gdes` not observed to track across 100/−53/400 W sweeps in retained experiments |
| `0x1189/2` | I32 W, high word first | Blo: **+ battery charge / − discharge** | 2021 PDF row 1189 copy/paste conflict; V1.22/external corroborate +charge/−discharge | ARI physical writes/readbacks; state-dependent tracking and no consistent lower floor below 50 W across contexts; always `Blo ≤ Bup` in reviewed bounds |
| `0x118B/2` | I32 W, high word first | Bup: **+ battery charge / − discharge** | 2021/V1.22/external; external battery-saver uses `Blo=0, Bup=max` | ARI physical writes/readbacks; never reached as binding ceiling in tested range |
| `0x118D/2`, `0x118F/2` | I32 W each | 2021: `Gdzup`/`Gdzlo` grid buy/sell bounds (Gdzup peak-shaving note); V1.41/V1.43: allowed feed-in power / allowed grid import power, both `+import/−export`-style text | Names, signs and scope conflict; community GbbOptimizer usage differs | Mask supports both; ARI raw zeros currently; ten-word write withheld/uncommissioned; do not write |
| `0x1105/5` + `0x1106/0x1107/0x1108/0x1109/0x110A/0x110B` | U16 flags; U16 0.1 %; I16 0.1 %; I16 0.01 p.u.; U16 % rate; U16 0.1 s | Remote active export/import percentages, reactive/PF, rate/response; not direct W targets | `darkrain` writes `0x1023/2` too; `wills` has 0x1023/2; not per-phase | `0x1105=[0]` both; 5-word block physically tested/restored on ARI (separate prior sessions); semantics for per-phase absent |
| `0x1038/1` | U16 | Unbalanced Support 0/1; manual §3.5.7/§7.4.3 item 11 per-phase current compensation for unbalanced load/EPS or zero-export, requires smart meter/CT phase correlation | Local ARI enable attempt previously failed in app/LCD; one physical write rejected `0x04` | Stored `[1]` both; no retry; enabled register is not proof of active per-phase control |
| `0x1060/1`, `0x1062/1`, `0x1069/1`, `0x106A/1`, `0x106B/1` | U16 source, U16 ratio, I16 W bias, U16 enable, U16 ×100 W limit (V1.22) | PCC acquisition source/CT config, calibration bias ±300 W, purchase limit; V1.41/V1.43 drop bias row/add grid import limit wording | `0x1060` mask disabled but readable under reviewed exception; `0x1069–6B` mask disabled, raw zeros conflict with LCD | Preserve as read-only research except existing reviewed evidence; no writes |

## 5. Measurement architecture audit (Viewer/backend/frontend/freshness)

### 5.1 Exact LOAD/EPS source map

Verified in `registers/sofar_hyd_g3_v06.toml`, `derived.py`,
`ems/normalize.py`, `control/interactive.py`,
`web/frontend/js/measurements.js`, `history-config.js`, `workspace.js` and
`inverter-control.js`:

| Register | Catalogue measurement id | Normalized / display id | Type / scale / sign | Where used |
|---|---|---|---|---|
| `0x0504/1` | `load_active_power_total` | `load_active_power_total_w`; Viewer panel label “Signed LOAD/EPS total” | I16 ×0.01 kW = 10 W/LSB; documented consumption positive / feedback negative; `sign_status=unvalidated_preserved` | Measurements panel provenance, live electrical response/control, history (`load_active_power_total` series), workspace load display, energy/research snapshot `load_power_w` (interactive mapping) |
| `0x050C/1` | `load_active_power_l1` | `load_l1_active_power_w` | Same signed I16 ×10 W/LSB | Signed LOAD/EPS L1 meter and history phase series |
| `0x0514/1` | `load_active_power_l2` | `load_l2_active_power_w` | Same signed I16 ×10 W/LSB | Signed LOAD/EPS L2 meter/history; natural 44 W load-step and L2 redistribution analysis |
| `0x051C/1` | `load_active_power_l3` | `load_l3_active_power_w` | Same signed I16 ×10 W/LSB | Signed LOAD/EPS L3 meter/history |
| `0x04AF/1` | `active_power_load_system_reported` | EMS normalizer maps to `load_power_w`; local catalogue is provisional U16 ×10 W; external `sofarsolar-mqtt` comments call it S16 ×10 | Separate system-load candidate, not signed LOAD/EPS total; provisioning-sign/scale applicability unverified | Legacy/EMS normalization and diagnostics; `load_power_w` name is **reused** by interactive research snapshot for `load_active_power_total_w` — keep layers distinct |

Derived only, never substituted for raw:

* `load_active_phase_sum` = L1+L2+L3 (sequential same-cycle requests; not
  simultaneous) and `load_active_difference` = phase sum − reported total;
  these are calculation-eligible internal consistency checks, not independent
  physical validation.
* There is no other LOAD source in the backend/frontend/control paths
  (`measurements.js` provenance notes explicitly distinguish `0x0504` from
  `0x04AF`; `derived.py` exposes only phase sum/difference; history/control/
  workspace use signed `load_active_power_*` IDs).
* `load_energy_today/total` lifetime counters are separate accumulated energy
  counters and disagree in scale/boundary with `0x0504`; they are not a second
  instantaneous LOAD measurement.

### 5.2 Capability mask `0x0500/4` and EPS Q/S availability

Raw mask words (reviewed self-bit mapping; base `0x0500`, 64-bit range
`0x0500–0x053F` only):

* ARI `[0, 1, 7453, 7327]` = `0x000000011d1d1c9f`; supports:
  `0x0500–0x0504`, `0x0507`, `0x050A–0x050C`, `0x0510`, `0x0512–0x0514`,
  `0x0518`, `0x051A–0x051C`, `0x0520`.
* Labor `[0, 0, 7196, 7327]` = `0x000000001c1c1c9f`; supports:
  `0x0500–0x0504`, `0x0507`, `0x050A–0x050C`, `0x0512–0x0514`,
  `0x051A–0x051C`.
* The masks differ only at ARI-only `0x0510`, `0x0518`, `0x0520`; those
  addresses were not requested by production acquisition, so no readback or
  semantic claim exists for them.

| EPS/LOAD register group | Addresses | Mask status both | Physical readback/request status |
|---|---|---|---|
| Mask self-bits + active P total or phases | `0x0500–0x0504`, `0x050C`, `0x0514`, `0x051C` | Supported both (self-bits valid) | `0x0504/050C/0514/051C` requested each cycle; active P words stored (signed I16 ×10 W) |
| EPS frequency, phase voltage, phase current | `0x0507`, `0x050A/050B`, `0x0512/0513`, `0x051A/051B` | Supported both | Mask-supported, but current acquisition requests only the four active-P LOAD addresses `0x0504/050C/0514/051C`; these registers are unread in current evidence, not zero or unavailable by mask |
| EPS Q total / phase Q | `0x0505`, `0x050D`, `0x0515`, `0x051D` | **Unsupported both** | Not physically requested; no readback; not zero-valued evidence |
| EPS S total / phase S | `0x0506`, `0x050E`, `0x0516`, `0x051E` | **Unsupported both** | Not physically requested; no readback; not zero-valued evidence |
| EPS peak-ratio / other phase bits | `0x050F/0517/051F` and `0x0510/0518/0520` etc. | `050F/0517/051F` unsupported both; ARI-only `0510/0518/0520` supported, Labor unsupported | Not requested by reviewed production schedule; no physical readbacks; do not infer meaning |

**Q/S conclusion:** true signed or unsigned EPS reactive/apparent power is
**not available** from the local inverters because the capability mask clears
those addresses on both devices and acquisition never requested them. This is
separate from PCC Q/S/phase PF, which are also mask-declared unsupported and
raw-zero in every retained cycle; do not convert raw zero Q/S or constant PF
(`-1.000/-0.999`) into physical reactive power/apparent power. Derived
`S_proxy = U_inv_phase × I_pcc_phase` and `Qabs_proxy` are explicitly
magnitude-only estimates using inverter-side voltage and are used only as
diagnostic proxies.

### 5.3 Acquisition, freshness, history and limitations

* Production acquisition reads `0x0500/4` first, checks self-bits and each
  exact LOAD bit, stores raw words before decode, and requests only supported
  LOAD addresses. Unsupported fields are explicit unavailable/unsupported, not
  zero.
* All LOAD normalized fields map to `fast_electrical` freshness (control max
  age 5 s, research 30 s, display 300 s) in `control/freshness.py`; the same
  category covers PCC/inverter/PV/DC-bus electrical values. The raw
  `load_active_power_total` sequence is sequential per-cycle; phase sum/total
  differences may straddle updates.
* Recent production rows for the window 2026-12-19T14:12:50–17:43:59 UTC:
  ARI 12,835 cycles with four LOAD rows each (51,337 rows); Labor 9,672 cycles
  (38,687 rows). Older raw databases/preserved v0.6.5 snapshots lack
  `0x0504` and `load_mask`; historical LOAD/EPS statements apply only to the
  v0.6.0/Labor Dec 18–19 acquisitions (13 historical windows) and preserved
  2026-12-19 snapshots.
* Retained data have **no negative LOAD/EPS values anywhere** (0 negative
  total/phase samples in Labor 103,108-cycle canonical history and none in
  preserved ARI/Labor windows). The register is documented signed
  consumption-positive/feedback-negative, but negative feedback was never
  observed; do not require or assume negative LOAD for charging. ARI/Labor
  reported LOAD/EPS totals are ~160–200 W while `0x04AF` system load is often
  0–2 W or ~44 W steps; they are different boundaries/scales, not one load
  signal with a sign flip.
* Reported LOAD phases can redistribute while total is nearly constant
  (preserved ARI 2026-12-19 P3/P4 and Labor persistent L1~60/L2~0/L3~110 W);
  without independent phase metering this cannot distinguish physical load
  movement from internal LOAD/EPS phase mapping/compensation.

## 6. Passive EMS and external implementation comparison

### 6.1 Local implementation and commissioned evidence

Existing code/gateway bounds and semantics (prepared/deployed prior to this
read-only task; unchanged here):

* Six-word FC16 `0x1187/6` decoded as high-word-first signed I32:
  `Gdes` +import/−export, `Blo` +charge/−discharge, `Bup` +charge/−discharge;
  `Blo ≤ Bup`.
* Gateway reviewed bounds: `Gdes` −200…+400 W, `Blo` −200…+400 W,
  `Bup` 0…+400 W (separate from external wide-range implementations).
* Passive mode `0x1110=3` prerequisite verified before allowing schedule write;
  timeout/action must remain stored `0/0`; no timeout writes; no automatic
  timeout fallback assumed; explicit short-lived authorization and
  pre-write/post-write exact readback/audit; restoration ordered original
  schedule while Passive → original mode 0; no automatic retry.
* Existing physical ARI evidence (separate prior commissioning/experiments,
  preserved in Activity Log/audit/private evidence): six-word writes and
  mode changes acknowledged/readback-verified and restored; feed-in mode 1 /
  100 W (`0x1023/2=[1,1]`) acknowledged, read back, restored `[0,0]`;
  Unbalanced Support write rejected exception `0x04`, unchanged `[1]`.
* ARI state-dependent Passive behavior:
  * 2026-12-19 10:03–10:25 session: early `Blo=50/100 W` did not track
    (battery ~8–10 W at zero DC input); command 180 (`Blo 100→320`, `Bup
    200→400`) triggered tracking: battery +320 W, then +240/+69/+50 W,
    repeating exact `Blo` values; `Gdes` sweeps `0/10/100/−53/400` produced no
    controlled tracking; BMS realtime current/voltage moved simultaneously;
    LOAD/EPS L2 was 0 W during much of this session.
  * 2026-12-19 14:49–15:11 session: 8 commands, all verified/restored. P2 vs P6
    identical `Gdes/Blo/Bup=0/50/400` gave battery stable mean 97.94 vs 82.50 W
    (difference +15.44 W, bootstrap 95% CI 9.73–21.30 W; permutation
    p≈5×10⁻⁵), with different preceding state, DC input (188.62 vs 177.10 W)
    and LOAD L2 (13.08 vs 0 W). At `Blo=100`, battery clamped at 100 W
    (P5 100.00±0.00 W); at `Blo=50` it varied above the floor. `Bup` never
    bound (max observed 230 W with Bup up to 400 W). Settling ~0.85–6.20 s.
    Reported LOAD/EPS L2 last nonzero 10 W at 14:58:44.152 and zero from
    14:58:44.935 with no command at that instant; total LOAD stayed ~169–170 W.
  * Earlier 08:52 session: identical `0/50/400` gave ~10.81 W battery at zero
    DC input, versus exact 50.00 W later in the day — direct evidence that
    setpoint alone is not a static response function.
  * Interpretation: stateful/hysteretic/context dependence is demonstrated;
    exact internal latch/threshold and cause of LOAD phase redistribution are
    not isolated. These experiments are not independent measurements of
    physical grid import because Q/S and independent metering were absent.

### 6.2 Comparison with external implementations

| Aspect | Local implementation/evidence | External reference | Assessment |
|---|---|---|---|
| Passive block | Six-word `0x1187/6`; bounds small (−200…400 W; Bup 0…400) | EVCC, `sofarsolar-mqtt`, `darkrain`, `david`, `wills` use same six-word layout; EVCC uses wide battery charge/discharge values (5 kW test) | Layout/direction corroborated; local bounds are intentionally narrower and untested range above 400 W |
| Mode prerequisite | `0x1110=3` required before schedule; all restored to mode 0 | EVCC/`sofarsolar-mqtt`/`darkrain`/`wills` all require or write Passive mode 3; EVCC normal returns default mode | Strongly corroborated |
| Native asymmetric window | Not used for control; local bounds allow only narrow test range; no autonomous controller | `sofarsolar-mqtt` Battery Saver uses `Gdes=0, Blo=0, Bup=maxPower`; one activation write; fallback after 10 samples | Native behavior exists externally; not local hardware-validated for V120005/V112351; do not assume Bup ceiling binds locally (never reached) |
| Timeout/watchdog | Stored 0/0; no timeout writes; no automatic fallback assumption | `0x1184` default 0 disabled; `sofarsolar-mqtt` no keepalive when 0; README shortest app 300 s; EVCC relies on mode reset/optimizer | Timeout 0 = disabled supported; watchdog reset/fallback not locally validated and not relied upon |
| Write endurance | Gateway explicit auth, change-only/one command per apply, no retry, no periodic writes | `sofarsolar-mqtt` dirty/change cache, hysteresis, idle lapse; EVCC writes only on mode changes; both cite EEPROM concern | Safe approach corroborated; manufacturer persistence/endurance still unproven; do not poll-write |
| Feed-in interaction | `0x1023/0x1024` disabled on both (`[0],[0]`); mode 1/100 W ARI physical test restored | Feed-in enum conflict; `darkrain`/`wills` write 0x1023/2 together; EVCC template does not expose feed-in enum; manual says feed-in/3-phase limit need meter/CT | No evidence Passive `Gdes` and feed-in limitation interaction is documented; leave disabled and do not infer priority |
| Per-phase target | No writable per-phase register | None in reviewed repos; Unbalanced Support mode only; EPS/LOAD phases monitoring | No supported per-phase EMS API; use total Gdes/battery bounds only in any future authorized test |
| Controlled state behavior | Strong state/history dependence on ARI; Gdes sweeps no tracking before trigger; LOAD L2 redistribution | EVCC/sofarsolar-mqtt report mode transitions but not systematic stateful threshold characterization; EVCC issue notes possible passive persistence across restart after manual test | Local observation stands; external logs do not resolve internal latch; matched order-controlled tests with independent meters needed |

## 7. Historical Labor energy balance: offset, chronology, load steps

The authoritative historical findings remain in
[labor-sustained-charging-energy-balance](labor-sustained-charging-energy-balance.md).
This section adds quantitative follow-ups without changing prior conclusions.

### 7.1 Battery-current offset hypothesis (actual voltages)

Using the 47 sustained near-zero-PCC / zero-PV / positive-battery windows
(25.9295 h; V time-integral 10,528.7 V·h):

* Reported battery energy: +896.26 Wh from P word, +970.37 Wh from V×I.
* Inverter AC energy absorbed: −270.31 Wh; PCC raw net: −1.83 Wh (near zero).
* Unexplained DC/AC residual: 625.95 Wh (P) / 700.06 Wh (V×I) after accounting
  for inverter AC and PCC; the 47-window average residual is ~24–27 W, with
  strong windows ~30–45 W.
* Required constant battery-current offset:
  * to explain residual P: **625.95 Wh / 10,528.7 V·h = 0.05945 A**;
  * to explain residual V×I: **700.06 Wh / 10,528.7 V·h = 0.06649 A**;
  * to explain all reported P charging: **896.26 / 10,528.7 = 0.08513 A**;
  * to explain all reported V×I charging: **970.37 / 10,528.7 = 0.09216 A**.
* Per-window residual-implied offset median 0.0388 A, mean 0.0536 A, range
  0.0139–0.1084 A; required offset as fraction of reported mean current median
  50.8 %, range 26.0–87.4 % (top recent windows ~74–87 %, required ~0.060–0.093 A).
* Current telemetry resolution is 0.01 A/LSB (±0.005 A rounding), so the
  hypothesis requires ~6–12 LSB of zero offset — far beyond one rounding step.
  No battery DC current accuracy specification was found in the inspected
  manual (only smart-meter active class 0.5S/1 and reactive class 2). P is
  arithmetically derived from the same V and I words; an offset would also
  propagate into the reported power and counters. This makes a current-offset
  explanation quantitatively plausible but **not proven**; it does not by
  itself prove physical charging, and it does not resolve the independent
  grid-import question. Independent DC current/voltage measurement is required.

### 7.2 Chronological reconstruction, counters and BMS/SOC

The canonical Labor dataset comprises 103,108 cycles in 33 activity blocks
(2026-12-11 14:40:59–2026-12-19 16:50:53 UTC): ~34.78 h covered by integration
(daily sum) within ~35.7 h block span, with ~158.4 h uncovered between blocks
(including six multi-hour gaps of ~62.7, 44.1, 10.4, 9.8, 9.6 and 6.3 h and
shorter gaps). No interpolation bridges those gaps.

| UTC day | Covered h | Positive P Wh | Negative P Wh | Net P Wh | Net V×I Wh | Inverter SOC values (%) |
|---|---:|---:|---:|---:|---:|---|
| 2026-12-11 | 4.72 | +119.2 | −13.3 | +105.9 | +117.3 | 87 |
| 2026-12-12 | 7.39 | +176.0 | −29.5 | +146.5 | +162.6 | 87–88 |
| 2026-12-13 | 4.05 | +78.9 | −16.9 | +62.0 | +70.8 | 88–89 |
| 2026-12-16 | 7.57 | +223.1 | −30.7 | +192.4 | +208.6 | 86 |
| 2026-12-18 | 5.34 | +214.0 | −10.9 | +203.1 | +215.8 | 83–84 |
| 2026-12-19 | 5.71 | +218.9 | −13.7 | +205.2 | +218.5 | 81–83 |
| **All retained covered** | **34.78** | **+1030.0** | **−115.0** | **+915.0** | **+993.7** | — |

Daily net V×I was aggregated from the same canonical blocks; total V×I
positive/negative were +1118.9/−125.3 Wh, net +993.7 Wh.

Chronology details:

* Lifetime counters Dec 12 14:26→Dec 17 08:09 (113.7 h including gaps):
  charge 1326.2→1329.2 kWh (+3.0 kWh), discharge 360.8→361.6 kWh (+0.8 kWh),
  net +2.2 kWh. Retained covered integration over the full period is only
  ~+915 Wh, while uncovered gaps total ~158 h; counters confirm direction and
  persistence in unobserved time but integrate the same inverter source and
  are coarse/quantized (daily 0.01 kWh, lifetime 0.1 kWh).
* Grid purchase and feed-in daily counters advanced identically (+0.08 kWh
  each on Dec 16; lifetimes +0.1 kWh each) while stored PCC was ~0 W; they
  cannot resolve a 25–45 W net-import question and both directions ticking
  together is an unresolved counter/boundary behavior.
* Inverter SOC peaked at 88–89 % (Dec 12–13), then drifted down to 86 %
  (Dec 16), 83–84 % (Dec 18), and 81–83 % (Dec 19) despite positive retained
  net reported charging; 1 % SOC quantization is ~100 Wh on a ~10 kWh pack,
  much larger than daily retained net ~60–205 Wh and comparable to the gaps.
* BMS realtime (284 historical snapshots) remains internally inconsistent:
  word4 SOC 91–95 % (Dec 13 91–92, Dec 16 94–95, Dec 19 92–94), +3…+12
  percentage points above inverter SOC; word0 910–946 (suggestive of 0.1 Ah
  but unconfirmed); word1 524–526 (~52.4–52.6 V, far below ~406 V inverter
  bus); word2 signed −200…+170 with catalogue ×0.1 A scale incompatible with
  inverter ±0.2–0.3 A current and window correlations −0.45…+0.66; word3
  22–23 °C; SOH 100 %, cycles 64; configured battery profile 200 Ah/450 V
  conflicts with installed pack; `bms_pack_remaining_ah` 253.3 Ah exceeds
  `bms_pack_full_ah` 107.9 Ah; `battery_capacity_total` decoded 85–89 behaves
  SOC-like rather than Ah. BMS words cannot independently corroborate or
  refute battery energy; they are preserved raw and not merged with inverter
  telemetry.

### 7.3 Natural recurring ~44 W load-step events

System load `0x04AF` (`active_power_load_system_reported`) shows recurring
natural load episodes across retained Labor history. Detection criterion:
active when sysload ≥25 W; closes after ≥5 consecutive cycles ≤10 W or a gap
>30 s; episode duration ≥10 s and mean 25–65 W. Result: 239 raw episodes,
93 selected (49 ≥60 s; 26 ≥300 s), 5.12 h combined (sources: v0.6.5 69,
phase4.1 7, EMS 6, v8 4, production 4, preserved 3). The steps recur roughly
hourly in sustained periods (e.g. Dec 16 ~15:13/16:16/17:20/18:24/19:28;
Dec 18 ~16:42/17:46/18:51/19:56/21:02; Dec 19 ~08:59/10:04/11:09/14:22/15:25/16:30),
each median load ~43–45 W.

All 93 episodes (mean load 39.38 W):

| Comparison (during − pre mean) | Mean | Median | n |
|---|---:|---:|---:|
| System load | +20.82 W | +15.0 W | 85 |
| Battery power | −12.84 W | −7.55 W | 85 |
| Battery current | −0.0358 A | −0.0234 A | 85 |
| Inverter AC total | +24.87 W | +14.47 W | 85 |
| Inverter L2 | +22.53 W | +6.44 W | 85 |
| PCC total | +6.77 W | +1.33 W | 85 |
| Internal residual `R_int = battery + inverter` | +12.03 W | +6.99 W | 85 |
| AC residual `R_ac = −PCC + inverter − sysload` | −2.72 W | −0.61 W | 85 |
| LOAD/EPS L2 | +33.08 W | +30.27 W | 12 |
| Reported DC bus | −1.91 V | −2.37 V | 27 |

Post-episode changes: battery +21.16 W mean (recovery), inverter −25.54 W,
system load −20.33 W. Event correlations: Δsysload vs Δbattery −0.671,
Δinverter vs Δbattery −0.657, Δinverter L2 vs Δbattery −0.626, ΔLOAD L2 vs
Δbattery −0.577; Δsysload vs ΔR_int +0.503. Episodes with ≥60 s: battery
−18.19 W mean (median −18.41), inverter +35.11 W (median +50.49), PCC
+11.64 W (median +5.68), R_int +16.93 W (median +9.54).

**16 clean long episodes** (≥60 s, pre and post system load <5 W): duration
mean 602.1 s (591–613 s); pre/during/post system load 1.00/43.25/1.45 W;
battery +21.04/−10.36/+42.56 W (current +0.058/−0.027/+0.111 A, voltage
406.13/405.27/406.55 V); inverter −9.98/+42.50/−12.30 W; inverter L2
−1.72/+54.44/−2.64 W; PCC −15.94/+0.33/−2.53 W; DC bus
685.29/683.13/685.52 V; reported LOAD/EPS total 216.60/254.20/194.03 W
(L2 95.82/130.76/70.65 W; L1 ~60 W; L3 ~64 W); `R_int`
11.07/32.14/30.26 W; `R_ac` +4.97/−1.08/−11.23 W. Thus the reported ~44 W
load step reduces reported battery charging and increases inverter output
almost entirely on L2; reported LOAD/EPS L2 rises strongly while L1/L3 do
not, and LOAD total does not fall post-step to its pre level. This is a
natural, repeatable response rather than a capacitor-disconnect transition;
no negative LOAD occurs. The residual is not strictly constant: it changes by
~+13–21 W (median/mean) while load rises ~43 W, implying boundary/measurement
or internal-control effects beyond a fixed residual.

Reported Q/S proxies during clean long episodes: inverter S proxy
445.2→458.1→445.4 VA (Δ +12.9), inverter `Qabs` proxy 444.7→455.1→443.9 var;
PCC S proxy 4764.4→4653.8→4760.6 VA (n=12; Δ −110.6; all-episode mean −35.8).
These are magnitude proxies from inverter-side voltage × current; reported
Q/S registers are zero/mask-unsupported and must not be read as measured
reactive power.

Cross-device LOAD phase-redistribution events in preserved 2026-12-19 data
(high-threshold L2 episodes) confirm the same architectural issue: ARI
14:48–15:11 has 35 `LOAD L2≥20 W` events with ΔL2 +20.5 W, ΔL1 −12.6 W,
ΔL3 −7.1 W, inverter L2 +18.9 W, battery +4.2 W mean, PCC −0.7 W; Labor
14:48–15:11 has 4 `L2≥110 W` events with ΔL2 +60.5 W, battery −21.0 W,
inverter +30.1 W, PCC −0.4 W. The ARI LOAD total stays nearly fixed while
phases move; independent phase metering is required to distinguish physical
load/phase mapping from compensation.

## 8. Phase-regulation predictors and Emonio overlap

### 8.1 Predictor comparison

All correlations are descriptive same-cycle/segment associations, not causal
control laws. Battery power is quantized to 10 W; PCC/Load phases are
sequential reads; state changes/gaps and quantization weaken near-zero
correlations. Historical Labor: 47 windows / 76,833 cycles / 76,810 valid
pairs; ARI/Labor preserved 2026-12-19 segments include transitions and are
pooled within-segment (state-mixed caution for full-window pooled values).

| Predictor (vs battery power; positive means higher predictor ↔ more charging) | Historical Labor pooled r (median window r) | ARI preserved 14:48–15:11 pooled r (n=1,633) | Labor preserved 14:48–15:11 pooled r (n=896) |
|---|---:|---:|---:|
| Battery current (definitionally coupled) | +0.992 (0.986) | +0.997 | +0.995 |
| Net PCC total active P (raw) | −0.179 (−0.270) | −0.394 | −0.331 |
| PCC exporting-phase sum (Σmax(P_i,0)) | **−0.280 (−0.206)** | −0.339 | −0.262 |
| PCC importing-phase sum (Σmax(−P_i,0)) | +0.012 (+0.210) | +0.295 | +0.240 |
| PCC phase L1 / L2 / L3 | −0.221 / −0.030 / −0.227 | −0.286 / −0.351 / −0.358 | −0.233 / −0.282 / −0.279 |
| Inverter total active P | −0.041 (−0.002) | +0.271 | +0.115 |
| Inverter phases L1 / L2 / L3 | +0.041 / −0.117 / +0.042 | +0.194 / +0.246 / +0.205 | +0.083 / +0.070 / +0.069 |
| System load `0x04AF` | −0.139 (−0.046) | +0.133 | +0.059 |
| Signed LOAD/EPS total `0x0504` | −0.205 (−0.094, 13 windows) | −0.037 | +0.004 |
| LOAD/EPS phases L1 / L2 / L3 | −0.001 / −0.153 / −0.002 | −0.037 / +0.007 / −0.008 | +0.034 / −0.027 / −0.006 |
| Battery voltage | +0.239 (+0.146) | +0.239 | +0.409 |
| Reported DC bus voltage | +0.030 (+0.030, n=14,324/29 windows) | −0.030 (n=418) | −0.134 (n=143) |
| PCC S proxy / `Qabs` proxy | +0.099 / +0.101 (n=66,651) | +0.018 / +0.017 | +0.048 / +0.048 |
| Inverter S proxy / `Qabs` proxy | −0.037 / −0.033 | −0.008 / −0.097 | +0.035 / +0.045 |
| Reported PCC Q / S / PF | raw zero/mask-unsupported or constant; no correlation | unavailable/constant | unavailable/constant |

Preserved earlier/later segments add state dependence: ARI 08:23–10:25
(8,043 cycles) pooled battery vs PCC total r≈−0.008, vs inverter total
−0.021, vs LOAD +0.032, vs battery voltage −0.021, DC bus +0.079; ARI
14:48–15:11 rich predictor set above. Labor 08:23–10:25 (5,041 cycles) battery
vs PCC export sum −0.635, LOAD total −0.561, system load −0.511, PCC L3
−0.514, inverter L2 −0.357, DC bus +0.049; Labor 14:48–15:11 DC bus −0.134.
Network/PCC **mixed-sign** cycles (one phase positive, another negative) are
rare in historical Labor (112/76,833 = 0.15 %) but more frequent in ARI
preserved segments (158/8,043 = 1.96 % in 08:23–10:25; 135/13,513 = 1.00 % in
14:48–15:11), consistent with stronger phase imbalance/active per-phase
behavior at ARI.

Interpretation:

* No single measured predictor explains battery power; `battery1_current` is
  tautological because battery power is derived from the same V/I words.
* Among physically external active aggregates, **exporting-phase sum** and
  net PCC total are the strongest modest negative predictors in historical
  Labor and preserved Labor, while `PCC import sum` is weaker/positive. ARI
  has stronger positive inverter total correlation and stronger negative PCC
  total correlation in the passive/steady segments, plus significant phase
  terms. This supports using exporting-phase sum as an experimental candidate
  **diagnostic**, not as proof of an internal target; slopes are state
  dependent and near-zero PCC quantization dominates.
* Reported LOAD/EPS phases are poor aggregate predictors, but phase-specific
  L2 terms matter in some windows and the LLM/AC boundary is not independent
  physical load. DC bus and S/Q proxies are weak; Q/S register zero cannot
  identify a reactive control law. No predictor should be converted into a
  new control target without independent measurements and separate
  authorization.

### 8.2 Emonio P3 overlap and phase-angle sensitivity

Private local Emonio recording metadata (recomputed from CSV; 29 VALID records,
2026-12-14 16:19:35.7306–16:21:55.7115 UTC, 5 s recording, 2 s acquisition,
read-only Modbus/TCP, P3-3.0.79 map; private values not committed):

| Quantity (29-record mean) | Emonio P3 | ARI SOFAR aligned (prior nearest-time pairing) | Difference / ratio |
|---|---:|---:|---|
| Phase P A/L1, B/L2, C/L3 | −10.21 / −48.78 / +161.59 W | PCC −4.8 / −3.8 / −5.5 W; inverter +23.4 / −26.2 / +66.9 W | Different phase patterns/boundaries |
| Total active P | +102.60 W | PCC −14.1 W; inverter +65.5 W | Emonio − PCC ≈ +116.7 W |
| Phase Q A/B/C | −1938.1 / −1997.5 / −2308.9 var | PCC Q unavailable (raw zero/mask-unsupported); inverter Q raw zero in the 2026-12-14 overlap | Signed Q only on Emonio in that overlap |
| Total Q | −6244.5 var | unavailable | Capacitive reactive current scale |
| Total S | 6251.1 VA (reported total equals phase arithmetic sum) | estimated phase-sum S 5180.9 VA | Emonio ~1.207× SOFAR estimate |
| Phase RMS current A/B/C | 8.662 / 8.983 / 10.270 A | PCC 7.513 / 7.841 / 7.804 A | Ratios 1.153 / 1.146 / 1.316 (non-uniform) |
| Phase RMS voltage A/B/C | 223.768 / 222.447 / 225.376 V | inverter-side AC ~223.35/222.14/225.64 V | Close but different points assumed |

Prior aligned pairing offsets were mean +0.047 s, median +0.066 s, range
−0.637…+0.750 s (not simultaneous; 5 s Emonio recording of 2 s acquisition).
The current private ARI export starts 16:30 UTC, after the Emonio session, so
the new script validates the Emonio CSV summary and carries forward the
prior aligned means rather than claiming a fresh simultaneous pairing.

Equivalent phase-angle size if the entire P discrepancy were phase angle at
the measured capacitive Q: total 1.07° at −6244.5 var; phase-wise 0.16°
(A), 1.29° (B), 4.15° (C) at each Emonio phase Q. Sensitivity:
at 6244.5 var, 109.0 W/deg, and 25/30/35/45 W correspond to
0.229°/0.275°/0.321°/0.413°; at ARI estimated 5181 VA (~90.4 W/deg)
25–45 W = 0.276–0.498°; at Labor estimated 4632 VA (~80.9 W/deg)
25–45 W = 0.309–0.557°. These are scale checks, not measured phase errors:
different CT boundaries, CT ratios, phase mapping, RMS algorithm, low-PF
accuracy, capacitor/convertor current paths and non-simultaneity all remain
possible. The key missing evidence is simultaneous Emonio + native CHINT +
SOFAR PCC capture with documented wiring/phase map.

### 8.3 Minimum experimental preparation using existing Emonio P3

No new hardware purchase is required to start the **AC** verification step;
the local Emonio P3 already exists and has a private recording workflow. The
minimum safe preparation (read-only sensing, no inverter/control write):

1. **Confirm the measurement point and phase map** on site with the operator
   (upstream/downstream of CHINT, capacitor branch, retrofit converter, PV
   inverter; CT orientation/ratio; L1/L2/L3 labels) without moving or
   disconnecting power wiring. Record topology/clock/configuration privately.
   The historical Emonio point relative to CHINT/inverter/capacitor is not
   digitally established; do not assume same point.
2. **Confirm Emonio P3 interface/firmware**: the existing local recording path
   is read-only Modbus/TCP (P3-3.0.79 map verified on the 2026-12-14 session);
   verify device address/port/serial settings and that no write
   capability/control is used. Keep recording independent of production
   services; no second master on inverter RS485.
3. **Time synchronization**: synchronize the Emonio capture host and ARI/Labor
   monitor timestamps to UTC (record offset/uncertainty). Use at least the
   historical 2 s acquisition/5 s recording or faster for sustained windows;
   record session start/stop/record counts, all `VALID`/error flags, and
   preserve raw records privately. Do not claim cross-device simultaneity
   without offsets.
4. **Concurrent read-only SOFAR evidence**: export the existing production/
   preserved ARI/Labor measurements and auxiliary readbacks (raw words,
   timestamps, IDs, firmware/catalogue versions, masks, state/SOC/temperature,
   LOAD/EPS, PCC/inverter/PV/battery/DC bus) over the exact UTC window; no
   service restart, no gateway allowlist change, no extra acquisition master.
   Include `0x1060/0x1062`, `0x1029` timestamp/status, `0x1038`, safety profile
   and current mode in metadata.
5. **Choose naturally occurring windows first (no control changes)**:
   * Labor: wait for an already-occurring sustained zero-PV / positive-battery /
     near-zero-PCC Self-use interval (existing condition; cannot schedule
     Labor or remove/change capacitors). Capture at least one full window with
     Emonio.
   * ARI: capture a matched Self-use/PV-supported steady state (PV and DC
     input documented) and, if naturally present, a zero-PV condition; do not
     alter capacitor or safety settings. A separate controlled ARI Passive
     test is only after separate authorization and is not part of minimal
     preparation.
6. **Independent DC dependency (clearly separated)**: Emonio P3 measures AC;
   to distinguish real battery charging from a ~0.06–0.09 A current offset,
   add an independent calibrated DC clamp/shunt/logging channel on the battery
   string (or validated BMS/PCU current measurement with documented scaling)
   with UTC timestamps. This is the decisive missing measurement; it can be
   minimal and temporary under electrical-safety authorization, never altering
   battery/inverter settings. Document scales/uncertainty and preserve raw
   values separately from inverter telemetry.
7. **Optional isolated CHINT tap**: if the paired CHINT/RS485 capture is
   authorized, use the existing isolated receive-only ≤10 min/≤500-frame
   procedure from [pcc-sample-mode-chint-synchronized-comparison-plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
   concurrently with Emonio/inverter exports; no transmit, no second master,
   no meter configuration change. This adds the native meter-vs-SOFAR boundary
   discriminant without replacing Emonio.
8. **Analysis acceptance**: report Emonio phase/total P/Q/S and voltage/current
   with raw metadata; compare same-window SOFAR PCC/inverter and LOAD/EPS
   phases; account for sign conventions explicitly (do not assume SOFAR PCC
   tie-break/sign equals Emonio); compute energy balance with coverage/gaps
   and quantization; check whether the 25–45 W residual appears as Emonio
   import/export or as independent DC offset; compare phase P/Q/I patterns and
   LOAD phase redistribution; record null/missing values; no correction factor
   unless independently justified. Success is not merely a near-zero total
   PCC; it requires reconciled independent AC and DC evidence with uncertainty.

## 9. Firmware comparison and applicability

Official archives inspected read-only offline (never executed):

| Archive/device | ESHV_ARM.bin SHA-256 | Embedded/related facts |
|---|---|---|
| V112351 Austria archive (`HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich)`) | `b35c119b37aedf7c9dc4ee8c6c03e0efc44e6967aeb4bf6225b1a9ea96a21547` | Contains `Threephase limit`, `CT Calibration`, `Get CT Calibration Result`, `PCC Limit Scheme Config`, `PCC power bias`, `Hard Limit Control`, `Unbalanced Support`, `Start CT Calibration?`; no `PCC Meter Control`, `Feed-in Priority`, `Threephase Sum Limit`, or standalone `30 days SOC Calibration`; safety package archive file `013-000-1051.txt` |
| V120005 2025-04-14 archive and V120005 2026-05-07 BMS+PCU archive | Both ESHV_ARM binaries identical `71a34724dd18dc0f6175c824ac4dd7a92b3d550404abec79e0d3a77eaf9f2bc9` | Contains `Feed-in Priority`, `PCC Meter Control`, `PCC Meter`, `Threephase Sum Limit`, `30 days SOC Calibration`, `Start CT Calibration?`, `PCC power bias`, `Hard Limit Control`, `Unbalanced Support`, `PV-Ext` strings; no standalone `Threephase limit` or `CT Calibration` title; release note lists Feed-in priority mode, 30-day SOC automatic calibration, LCD/cloud battery temperature prompts, resolved BTS/logger issues, `Meter: Chint meter(Only)`; support columns list BTS 5K/BTS BDU/logger versions |

These are embedded text/UI-string and release-note evidence, **not proof** of
active algorithm, register enum decoding, per-phase behavior or compatibility
with local battery/logger. ARI currently reports `V120005` / protocol `01.36`;
Labor reports `V112351` / protocol `01.08`. ARI safety profile raw
`0x2005=[1008]` vs Labor `[608]` with identical country raw `0x2004=[3328]`
(0x0D00); ARI `1008` matches embedded V120005 Austria safety header `13,00,1008`;
V112351 Austria archive has `13,00,1051`; exact Labor `608` package is not
present locally. Existing V112351 migration assessment remains **NO-GO**
pending manufacturer confirmation of exact hardware/Austria safety package,
battery/BMS/PCU/BDU compatibility, downgrade/rollback and logger/meter
support. No firmware action is recommended here.

### 9.13 Standalone inverter regulation static trace (`0x1035` → ARM → DM → control)

**Continuation assumption:** the checked-in report had no earlier `§9.13`
text, and no such section was found in the local tree. This subsection records
the continuation from the standalone/parallel investigation using only the
official V112351 and V120005 firmware packages listed above (hashes for
`ESHV_ARM.bin` in §9; `ESHV_DM.bin` `4fb592ba…351aa` / `0dc709d1…50e0b` and
`ESHV_DS.bin` `edc9b261…bccb3` / `470987de…817a5` for V112351 / V120005
respectively). All results below are **static firmware inspection**: no
firmware was executed, no device/config/service was changed, and no operating
behavior is promoted from code reading.

#### 9.13.1 `0x1035` configuration path and standalone state

The manual V13.2 §5.10.9 Link Port and §7.4.3 item 7 ("Parallel Setting")
describe up to 10 inverters on the CAN Link port in Master/Slave mode
(Parallel Control, Primary-Replica, independent Parallel Address). In the
firmware the Modbus register `0x1035` is a **three-register block**, not a
single register:

| Layer | V112351 | V120005 | Static finding |
|---|---|---|---|
| ARM Modbus setter | `0x21ea0` | `0x23430` | Accepts exactly 3 words; checks `p0<=1`, `p1<=1`, `p2<=10` (V112) / `p2<=9` (V120); stores `0x4002f18` / `0x40018e8` and NVM offsets `0x948` / `0x2948`; returns Modbus errors for wrong address/length/value |
| ARM→DM frame | helper `0x37818` called from `0xda24`; ARM channel index `1` via `0x2e248` | helper `0x377cc` called from `0xd880`; channel index `1` via `0x2f44c` | Raw frame `55 AA 02 06 <byte4> 81 00 p0 p1 p2 crc_lo crc_hi`; `<byte4>` is derived from BCD decode of ARM byte `0x4000609` (V112) / `0x40003cd` (V120) |
| DM frame parser | `0x8d436` → `0x93146` → `0x91c45` | `0x8db93` → `0x939b1` → `0x91a6b` | Strips `55 AA 02` into `0xfd40` / `0xfe00`; dispatches inner header `0x81`, subcode `0`; reads payload words `p0,p1,p2` |
| DM validation/storage | `0x91c45`: `p0<3`, `p1 in {0,1}`, `p2<10`; state at dp `0x35f` base `0xD7C0` | `0x91a6b`: same bounds; state at dp `0x25a` base `0x9680` | Stores active flag (`@0x18` / `@0x00`), mode-2 flag (`@0x19` / `@0x01`), address (`@0x1a` / `@0x02`), replica flag `p1` (`@0x1b` / `@0x03`), init/default (`@0x1c` / `@0x04`), config-valid (`@0x0a` / `@0x05`) |
| Standalone (`p0=0`) | `active=0`, `mode2=0`, `address=p2`, `replica=1` (forced), `init=1`, `config-valid=1` | `active=0`, `mode2=0`, `address=p2`, `replica=1` (forced), `init=1`, `config-valid=1`, plus `dp0x259@0x04=0` | A standalone write is **not dropped**; it writes explicit standalone state and validates the config |

Static validation mismatches worth preserving: ARM V112 accepts `p2=10` while
DM V112 rejects address 10 (`p2<10`); ARM accepts `p0<=1` while both DM
handlers accept `p0<3` (value 2 exists in later protocol/doc tables). The
manual's LCD menu only documents Parallel Control enable/disable and does not
authorize a write from this investigation.

Standalone CAN/correction behavior:

* The 10-node CAN receive loop V112 `0x8a023` (called from task `0x918eb` at
  `0x91915`) / V120 `0x893e1` is gated by the DM **config-valid** field
  (`dp0x35f@0x0a` / `dp0x25a@0x05`), which is 1 even standalone. It therefore
  runs its 10-node scan, but with no received peer nodes it contributes no
  node powers; any residual averaging is then irrelevant to the shared
  correction block.
* The shared parallel correction block dp `0x8` (`0x200..0x214`) is gated by
  the **parallel-active** flag, not config-valid. V112 `0x8cf31` calls
  `0x938b9` (`dp0x35f@0x18 != 0`); V120 `0x8d45f` calls `0x9418e`
  (`dp0x25a@0x00 != 0`). When the flag is 0 (standalone), both functions jump
  to the explicit zero path (`0x8cfe9` / `0x8d517`) clearing
  `dp0x8@0x04,0x06,0x0c,0x0e,0x10` every pass. Thus standalone regulation does
  not consume stale/unknown CAN correction terms.
* The local phase-reference path below is **not** gated by `0x1035=0`; it runs
  in both standalone and parallel configurations.

#### 9.13.2 Measurement sources, P1/P2 boundaries and unresolved physical attribution

The corrected-power headroom uses two quantities that must not be conflated
with the Modbus/telemetry measurement definitions:

| Term | V112351 | V120005 | Boundary/interpretation |
|---|---|---|---|
| P1 (ceiling) | `min(dp0x1b@0x0c, dp0x1c@0x12)` | `min(dp0x1b@0x0e, dp0x1c@0x10)` | **Not a sensor measurement.** Initialized in `0x8ddef` / `0x8e533` (default ceilings 20 000 W and 40 000 W and derived terms) and overwritten by model-dependent branches in `0x886xx` using constants 1 000/2 000/5 000/6 000/8 000/10 000/15 000/20 000 W. It is a configured/model/derived total active-power ceiling in W. |
| P2 (measured total) | `dp0x17@0x20 = P1ph+P2ph+P3ph`, raw (unfiltered total) | `dp0x18@0x08 = LPF_0.059(dp0x17@0x22)`, where raw total is the sum of `dp0x17@0x16/0x18/0x1a` | **DM-local measured-power total**, signed, derived from the DM raw snapshot, not from P1. In V112 phase powers come from the raw block at `0xa0c0` (normalized by `1/max(dp0x286@0x08,1)` in `0x89b93`); in V120 from the raw block at `0xa1c0` (normalized by `1/max(dp0x28a@0x0e,1)` in `0x89121`). |

Measurement-path separation established statically:

* The raw snapshot blocks `0xa0c0` (V112) and `0xa1c0` (V120) are cleared in
  DM initialization (`0x89f…` / `0x8a4…`) and consumed by the local
  `0x89b93` / `0x89121` phase-power preprocessor. No writer to these blocks is
  visible in the DM application disassembly; the producer is therefore
  **outside the visible app code** (likely DMA/analog front-end/shared memory,
  but that remains an inference, not proven here). The block must not be
  labelled as "the CHINT meter" from this code alone.
* A separate internal DM↔DS packet exchange exists: DM builds `0x4d03` at
  `0x10140`/`0x102c0` (`0x8e950` / `0x8e782`), the DSP-slave image
  `ESHV_DS` parses `0x4d03` and replies with `0x5303` at
  `0x11600`/`0x11640` (three phase values at response words `0x0c..0x0e`),
  and DM parsers `0x8b06e` / `0x8b57c` read fields `0x0c..0x11`, scale by
  `10.0`, and call `0x8fefa`/`0x8aac5` or `0x90663`/`0x89952`. This is a
  DSP master/slave internal path, not a Modbus/CHINT serial frame, and its
  exact physical measurement point is not proven by this trace.
* The LOAD/EPS telemetry source map in §5.1 (`0x0504`, `0x050C/0514/051C`)
  is a Modbus/display path; this trace did not prove that either P2 source is
  the LOAD/EPS current or the dedicated direct-CT System A interface. The
  external CHINT meter/CT System B/C path (RS485, `0x1060` source selector)
  also was not shown by this disassembly to feed the P1/P2 headroom directly;
  `0x1060` remains the stored site configuration difference, not a proven
  selector for this internal term. Consequently the exact System A/B/C,
  internal-grid-current vs LOAD/EPS attribution of P2 is **unresolved** and
  must be resolved with hardware/passive-capture evidence, not guessed from
  the register map.
* The manual sign convention for the smart meter/PCC is positive feed-in /
  negative purchase (§5.10.3). The internal sign of P2 was not independently
  measured in this task; all equations below use the code's signed value.

#### 9.13.3 Exact corrected-power equations and V112/V120 difference

V112 `0x8aac5` (called from `0x89b93`, `0x8b06e`, and other paths) computes a
per-phase correction/headroom limit in W before converting the balanced phase
residuals into current-reference amplitudes at `dp0x3e3@0x00/0x04/0x08`:

```
L112 = min(dp0x1b@0x0c, dp0x1c@0x12)
P2_112 = dp0x17@0x20                       // raw signed total
H112 = max((L112 - |P2_112|) / 3, 10.0)    // 0x8ab18 ABSF32; 0x8ab24 MIN; 0x8ab26 SUB; 0x8ab2d ×1/3; 0x8ab31 MAX 10 W
```

V120 `0x89952` computes the analogous top-level headroom without the absolute
value and on the filtered total:

```
L120 = min(dp0x1b@0x0e, dp0x1c@0x10)
P2_120 = dp0x18@0x08                       // 0.059 one-pole filtered total of dp0x17@0x22
H120 = max((L120 - P2_120) / 3, 10.0)      // 0x89b35..0x89b56; no ABSF32 before subtract
```

V120 additionally applies extra lower-bound/phase-range clamp scalars in
`0x89952` (including a `-(dp0x1c@0x10 + P2)/3` term and phase-range limit);
V112 uses the two headroom ratios `H/max|residual|` and `H/range(residual)`.
In both versions the headroom is an **upper bound/scaling cap**, not an added
power command: if the balanced phase residual magnitude/range is below `H`,
the scaling factor remains 1 and `H` drops out of the output. The result is
mixed into phase modulation/current references in control task `0x9633`
(V112) / `0x126dc` (V120), which is gated to on-grid state 2
(`dp0x40c@0x0f == 2` / `dp0x18@0x11 == 2`) and enable/timer conditions, then
drives the sin/cos phase references at `dp0x3e3@0x0c..0x16` and the active
current controller. It is not a direct battery-charge command.

**Negative-P2 effect (algebraic, before the 10 W floor):**

* For `P2 >= 0`: `H112 = H120` for the same ceiling/total numerically.
* For `P2 < 0`: `H112 = (L - |P2|)/3`, while
  `H120 = (L + |P2|)/3`; therefore
  `H120 - H112 = 2|P2|/3` per phase (up to any floor/ceiling differences).
  Examples with `L=20 000 W`: `P2=-100 W` → `H112=6633 W`, `H120=6700 W`
  (difference 67 W/phase); `P2=-1 000 W` → `6333` vs `7000 W` (difference
  667 W/phase); `P2=-5 000 W` → `5000` vs `8333 W` (difference 3333 W/phase);
  `P2=-20 000 W` → `H112` floor 10 W vs `H120=13 333 W`.
* If `L-|P2| < 30 W`, V112 clamps `H112` to 10 W while V120 can continue
  increasing as negative P2 grows in magnitude. At positive P2 above the
  ceiling both floor at 10 W; at negative P2 beyond the V112 ceiling the
  versions diverge the most.

**Operating/low-power qualification:**

* With **current limits inactive** and low power (`|P2|` small relative to
  `L`, typical phase corrections tens to hundreds of W), `H` is thousands of
  W per phase and is not binding in either firmware. The algebraic sign
  difference therefore **does not change** the `dp0x3e3` output references,
  PCC regulation, or battery charging in that regime; any observed ARI/Labor
  behavior difference in this regime is not explained by this term.
* Negative P2 can affect the references only when the balanced phase residual
  magnitude/range exceeds the headroom cap, or when `L` is derated/low or
  `|P2|` approaches/exceeds it: V112 attenuates the phase corrections more
  (and at large negative P2 clamps to 10 W), whereas V120 permits up to
  `2|P2|/3` more per-phase headroom. This is a static conditional finding; no
  operating claim is made that either firmware reaches this regime on the
  installations. It also does not directly command battery charge; any
  battery effect would only be an indirect AC-power-balance consequence, not
  established here.
* P1/P2 depend on the DM local measurement path; the 10-node CAN/parallel
  correction block is zeroed for `0x1035=0`, so standalone operation relies on
  this local formula rather than on peer-node corrections. This is consistent
  with the manual Link-port description (parallel CAN serves master/slave
  aggregate control), but does not prove which physical AC boundary feeds P2.

#### 9.13.4 Classification, decision and minimum additional evidence

| Finding | Classification | Decision relevance |
|---|---|---|
| `0x1035` three-word ARM→DM path, standalone state, validation mismatch, CAN-loop gate and explicit zeroing of dp0x8 corrections when standalone | **Static firmware evidence** (official binaries; instruction-level) | Confirms standalone is a valid explicit configuration and does not rely on stale CAN corrections; no register/device change required or recommended |
| V112 `P1-|P2|` vs V120 `P1-P2` headroom sign difference, 0.059-filtered V120 total, 10 W floor, extra V120 clamps | **Static firmware evidence** | Firmware-version-specific mathematical divergence, not demonstrated operating behavior; only potentially active under non-binding-vs-binding headroom conditions |
| P1 is a configured/model/derived power ceiling; P2 is DM-local signed measured total; internal DS `0x5303` path is separate from CHINT Modbus frames | **Static firmware evidence + unresolved physical producer** | Do not assign P2 to System A/B/C or LOAD/EPS without independent capture; do not infer CHINT meter identity from this code |
| Low-power, current-limits-inactive effect on current references/PCC/battery charging | **Conditional static conclusion** | No effect while headroom is non-binding; cannot be promoted to measured operating behavior; needs synchronized read-only AC/DC evidence |
| Manufacturer-supported setting changing this sign behavior | **Not found** | No documented `0x1035`/`0x1038`/`0x1060`/`0x1023` setting was shown to switch the `abs` operation; firmware migration/rollback remains separate NO-GO |

Minimum additional evidence (all read-only, separately authorized): synchronize
an independent three-phase AC meter at the PCC/CHINT boundary and a calibrated
DC battery current/voltage measurement during existing sustained low-power
charging/discharging windows; preserve raw phase P/Q/current/voltage and state
timestamps; if possible, passive receive-only capture of CHINT RS485 frames to
identify the actual metering boundary; and ask the manufacturer for V112351 vs
V120005 algorithm/limit semantics (P1/P2 definition, sign convention, phase
correction headroom, and whether `0x1060` selects the P2 source). Do not write
`0x1035`, `0x1038`, `0x1023`, `0x1060` or other settings to test this.

## 10. Ranked recommendations

Ranked by information gain toward the two objectives per unit of risk; none
authorizes a write. Every future controlled step requires separate explicit
owner authorization and must preserve Labor autonomy, delta capacitors, safe
state and exact restoration.

### R1 — Independent Emonio P3 + existing read-only SOFAR capture (highest priority; zero writes)

* **Registers/measurements:** independent Emonio P3 phase/total U/I/P/Q/S/PF
  (P3-3.0.79 map, read-only Modbus/TCP) concurrently with existing SOFAR
  exports: `0x0488` PCC P total, `0x0493/049E/04A9` PCC phase P, PCC currents
  `0x0492/049D/04A8`, `0x0485/048F/049A/04A5` inverter P, `0x0504/050C/0514/051C`
  signed LOAD/EPS P, battery `0x0604–0608`, PV `0x0584–0589`, DC bus `0x06CC`,
  plus metadata `0x1060/0x1062`, `0x1029` (with timestamp), `0x1038`, safety
  profile, firmware/protocol.
* **Manufacturer/external docs:** SOFAR manual V13.2 §5.10.3/§5.11/§7.4,
  V1.22 workbook LOAD/PV/battery definitions; CHINT DTSU666 user manual
  register map (ZTY0.464.1002 / ZTW0.464.0104) and `lmatula/ha_chint_pm`
  DTSU666-20 map as variant reference. External code never used as authority.
* **Current ARI/Labor raw values:** ARI `0x1060=[1]`, `0x1062=[40]`,
  `0x1023/1024=[0]/[0]`, `0x1038=[1]`, `0x1035=[0]`, mode `[0]`, stored
  `0x1029=[0]` (stale vs LCD); Labor `0x1060=[0]`, `0x1062=[40]`, same
  `0x1023/1024/1038/1035/mode` values, `0x1029=[1]` (2026-12-14). Both
  `0x0500` masks declare LOAD/EPS Q/S unsupported (see §5.2).
* **Supported firmware / prior evidence:** read-only path valid on both
  V120005/01.36 and V112351/01.08; historical Emonio capture exists only for
  ARI 2026-12-14 and is not simultaneous with 2026-12-19; no live Emonio
  interface is configured in the Viewer (`live_emonio_interface_configured=false`).
* **Dependencies/preparation:** minimum §8.3 steps (verify measurement point/phase
  map, UTC sync, read-only export, existing Emonio P3 access, naturally
  occurring Labor charging window, matched ARI state); separate calibrated DC
  clamp/shunt needed for decisive battery-energy proof; operator electrical
  safety approval; no service restart/config change.
* **Expected response:** independent Emonio P/Q/S per phase matching its own
  internal totals; comparison to SOFAR PCC/inverter quantifies missing
  ~25–45 W residual, phase-angle/scaling discrepancy and LOAD/EPS phase
  boundary. A real zero-grid-import charging result requires Emonio net import
  and AC balance reconciled with independent DC battery power within declared
  uncertainty over a sustained window.
* **Uncertainty:** different measurement points/CT orientation/phase map,
  non-simultaneity, 5 s recording vs 1 s SOFAR cycle, low-PF accuracy,
  capacitor branch current and DC offset remain; Emonio alone cannot prove
  battery physical energy or DC current offset.
* **Verification method/acceptance:** raw Emonio + SOFAR timestamps/offsets,
  all-invalid/missing records preserved; recompute phase sums/totals/signs;
  compare historical Emonio CSV summary; integrate energy with coverage/gaps;
  check repeatability across windows; do not adjust calibration factors
  without independent justification; keep private evidence outside Git.

### R2 — Read-only refresh of stale/unresolved configuration evidence (zero writes)

* **Registers:** `0x1029/1` EPS (both), `0x1060/1` and `0x1062/1`, `0x1069/3`
  grouped (bias/purchase enable/limit) where reviewed mask exception exists,
  `0x2004/0x2005` safety profile if separately approved, optional
  `0x1187/10`/`0x1105–0x110B` readbacks. Preserve mask contradictions; do not
  request unsupported addresses outside to reviewed exceptions; no selector
  writes; no `0x0500` beyond range.
* **Docs:** V1.22 rows 506/527/560/569–571; manual V13.2 §7.4.3 items 11–13;
  V1.41/V1.43 conflict notes; firmware inventory documents.
* **Current values:** table in §4.2; ARI `0x1029=[0]` stale vs LCD Enable;
  `0x1069–6B=[0,0,0]` conflicts with LCD `0003.0kW`; ARI/Labor `0x1060`
  differ 1/0; masks unsupported for `0x1060`, `0x1069–6B`.
* **Supported firmware:** read-only FC03 documented on both; V120005/01.36 and
  V112351/01.08 applicability of enum/scale not manufacturer-confirmed.
* **Dependencies:** explicit exclusive-ownership authorization when production
  service is not active owner; preserve raw-before-decode; no service restart
  unless separately approved; one bounded request/device/plan, no retries on
  exception, no writes.
* **Expected response:** raw `0x1029=[1]` would corroborate LCD; `[0]` would
  leave stale/menu contradiction; `0x1069–6B` may return zeros, exceptions or
  undefined values; report exactly what returns; do not promote mask-unsupported
  zeros to confirmed settings.
* **Uncertainty:** firmware/menu vs register mismatch; mask semantics; grouped
  read may fail as illegal address and requires no fallback without review.
* **Verification:** store raw words/timestamps/mask/outcome; compare only
  same-definition records; no inference from mask bit or zero alone.

### R3 — Isolated receive-only CHINT passive capture synchronized with R1

* **Registers/path:** observe only inverter-to-CHINT RS485 frames on COM
  pin5/6 ↔ CHINT terminal 24/25 using galvanically isolated receive-only tap
  (no transmitter, no bus-loading/termination change); capture ≤10 min or
  ≤500 frames; parse requested CHINT subset only (`0x0000/0x1000/0x2000`
  namespace; possible variant maps per `lmatula/ha_chint_pm`).
* **Docs:** SOFAR manual V13.2 §5.10.3 Table 12; CHINT manuals; existing
  `docs/chint-physical-integration.md` and `pcc-sample-mode-chint-synchronized-comparison-plan.md`;
  external map source only as reference.
* **Current ARI/Labor values:** `0x1060` 1 vs 0; `0x1062=[40]` both;
  operator-confirmed CHINT DTSU666 on both; no physical capture/query exists;
  all repo CHINT observations synthetic; meter address/baud/framing/variant/CT
  ratio not locally observed.
* **Supported firmware:** passive capture independent of inverter write
  support; both firmwares poll meter in some manner (operator-confirmed wiring;
  ARI mode 1, Labor mode 0), but actual register requests differ potentially.
* **Dependencies:** isolated hardware, electrical safety/operator approval,
  synchronized UTC clock, R1 window, storage outside Git; no meter/inverter
  config change, no second master, no active scanning; stop on disturbance.
* **Expected response:** CRC-valid request/response frames reveal actual slave
  address/framing, polling cadence, requested register subset, native
  phase/total P/Q/I/U and ratios/wiring mode if requested; enables Case A/B/C/D
  comparison against Emonio and SOFAR.
* **Uncertainty:** variant/register map uncertainty, meter may be polled only
  for a subset (e.g. energy only), ratios may not be requested, phase mapping
  and physical point remain unknown; capture alone cannot prove control-loop
  identity.
* **Verification/acceptance:** receive-only hardware verified with differential
  probe; raw frames persisted before decode; frame-level CRC/word-order
  diagnostics; compare same UTC window with raw SOFAR/ Emonio; no synthetic
  data promoted to physical; rollback disconnect only.

### R4 — Controlled matched Passive/phase characterization only after separate authorization

* **Registers/commands:** existing reviewed six-word `0x1187/6` and mode
  `0x1110 {0,3}` only; narrow bounds currently prepared (`Gdes` −200…400 W,
  `Blo` −200…400 W, `Bup` 0…400 W, `Blo≤Bup`); timeout/action must remain
  stored `0/0`; no `0x1038`, no feed-in mode 2/3, no `0x1060`, no firmware.
* **Docs/evidence:** EVCC physical mode tests, sofarsolar-mqtt native window/
  write-endurance caution, prior local ARI six-word commissioning evidence;
  V1.22/V1.41 semantics conflict on exact arbiter/Bup clamping.
* **Current values:** ARI restored mode 0, passive 0/0/0, timeout 0/0; Labor
  autonomous mode 0/passive 0/0/0; ARI state-dependent history documented in
  §6.1; Labor not controlled.
* **Supported firmware:** ARI V120005/01.36 physically verified for
  mode3/six-word/restore. Labor V112351/01.08 is now a supported command
  profile under the 2026-12-21 equal-access correction with independent
  operator commissioning and its own gateway rules; it was read-only during
  this earlier investigation and never inherits ARI physical evidence. Do not
  assume ARI semantics transfer to Labor.
* **Dependencies:** separate explicit owner authorization, on-site operator
  and independent electrical shutdown, fresh pre-write readback/audit,
  R1/R3 independent meters during windows, one change at a time, no retry,
  exact restoration plan; narrow ranges and short supervised windows.
* **Expected response:** orderly order-controlled tests of Bup-only then
  Blo-only steps and Gdes-only steps (at fixed DC/load context) should
  distinguish static vs stateful tracking; independent Emonio/CHINT/DC
  measurement shows whether battery charge corresponds to extra grid import
  or PV/capacitor path and whether LOAD/EPS phase redistribution is physical.
* **Uncertainty:** internal latch/threshold, BMS dynamic permissions,
  interaction with feed-in/Unbalanced Support/EPS/safety profile, persistence
  across restart and reactive/Q/S behavior remain; existing local evidence
  shows cannot assume setpoint maps statically to response.
* **Verification method:** exact raw word/readback/audit hashes; fresh baseline
  and restoration; independent Emonio/DC energy balance with uncertainty;
  sequential sensitivity analysis; abort on unexpected grid import,
  BMS/fault/protection, communication ambiguity, or authorization mismatch;
  stop and restore without retry. No permanent change recommended.

### R5 — Manufacturer clarification for pending protocol semantics

* **Questions/registers:** `0x1023` enum modes 0/1/2/3 and V112351/01.08 vs
  V120005/01.36 applicability; `0x1024` signedness/scale/group write; `0x118D/
  0x118F` sign/scope vs 2021 `Gdzup/Gdzlo` and ten-word grouping/order;
  `0x1069–0x106B` bias/purchase behavior and LCD conflict; `0x1029` current
  state/definition; EPS Q/S (`0x0505` etc.) mask/availability; BMS/PCU
  scaling and dynamic permission; unbalance/feed-in/Passive arbitration,
  watchdog/persistence/EEPROM.
* **Docs:** V13.2 manual, 2021 PDF, V1.22 workbook, V1.41/V1.43 revisions,
  installed firmware release notes, official support channels; no public
  repository is manufacturer confirmation.
* **Current values:** §4.2 and §5.2; all physical evidence preserved; no
  further writes while semantics are open.
* **Supported firmware:** explicit ask for V112351/01.08 and V120005/01.36
  protocol/release tables and safety-profile package `0x2005=608`/`1008`
  compatibility.
* **Dependencies:** manufacturer response; external forum/manual citations;
  no device interaction needed.
* **Expected response:** authoritative enum/word-order/scale/arbitration
  statement or explicit unsupported response; if unavailable, preserve
  unresolved status.
* **Uncertainty:** vendor response may be generic/version-ambiguous; do not
  resolve by majority vote of community projects.
* **Verification:** map each answer to exact firmware/hardware/revision and
  only then consider bounded read-only/bench validation; no firmware change
  or write from documentation alone.

### R6 — Firmware migration remains separate NO-GO unless manufacturer confirms

* **Registers/systems:** V112351 vs V120005 package safety headers, BMS/PCU/BDU,
  logger/meter compatibility, safety profile `1008` vs `608`, rollback path.
* **Docs:** firmware inventory and V112351 migration assessment; V120005
  release notes (2025-04-16) and 2026 package notes; V112351 Austria archive
  header 1051; release strings table §9.
* **Current values:** ARI V120005/01.36, safety raw 1008; Labor V112351/01.08,
  safety raw 608; BMS raw 10033 vs 10012; alarm bit 28 ARI only; battery
  limits 35/35 vs 14/14 A; both battery capacities/limits contradictory; no
  downgrade/upgrade action.
* **Supported firmware:** official archives inspected; compatibility with
  installed ARI/Labor/UPS/logger/BMS not confirmed.
* **Dependencies:** manufacturer confirmation of exact hardware/Austria safety
  package, battery/BMS/PCU/BDU compatibility, downgrade/rollback and
  01.08/01.36 logger/meter support; would require separate authorization.
* **Expected response:** no change; any future migration must be separately
  planned with backup/restore and physical verification, not needed for
  measurement objectives.
* **Uncertainty:** strings are not behavior; V112351 archive has no release
  note; running different firmware introduces another confounding axis.
* **Verification:** do not perform without manufacturer confirmation; if ever
  done, exact identity/hash/safety profile/rollback checks and independent
  baseline before/after.

### R7 — Preserve current read-only monitoring and avoid speculative controls

* **Registers/controls:** keep FC03-only, existing reviewed allowlists, no
  scans/selector writes/device config changes; do not add feed-in mode 2/3,
  Unbalanced Support retry, PCC bias/purchase writes, `0x1184/1185` timeout
  writes, extended 10-word Passive writes, or new firmware based on this
  investigation. Continue retaining raw words/provenance/freshness and
  separate `0x0504` vs `0x04AF` layers.
* **Dependencies:** existing monitor/service ownership, private evidence
  retention; operator authorization for any future step.
* **Expected response:** stable measurement integrity and unchanged
  production behavior while R1–R5 resolve hypotheses.
* **Uncertainty:** no direct objective progress without R1/R2/R3 evidence;
  this is a safety/invariant recommendation.
* **Verification:** tests unchanged; documentation/provenance checks;
  `git diff --check`; no production config/allowlist/device writes; verify
  existing uncommitted work untouched.

## 11. Unresolved questions and blockers

1. **Independent Labor AC/DC energy balance:** no Labor Emonio/CHINT capture
   and no calibrated DC battery current/shunt; historical 25–45 W residual and
   current-offset (0.059–0.092 A) hypothesis remain unresolved. No physical
   requests allowed in this task.
2. **Emonio/CHINT boundary:** 2026-12-14 Emonio overlap is non-simultaneous and
   boundary/CT/phase-angle unknown; no live Emonio runtime interface is
   configured in the Viewer; exact phase-angle error cannot be separated from
   physical current-path differences without simultaneous measurement.
3. **True Q/S/PF:** EPS Q/S registers mask-unsupported on both; PCC Q/S/phase
   PF also unsupported/raw zero; only unsigned `U×I` proxies exist. Cannot
   infer reactive compensation or power angle from SOFAR active P alone.
4. **Regulation ownership and statefulness:** why ARI Passive `Blo` tracking
   appeared after the high `Blo/Bup` command, why identical setpoints gave
   different battery power (97.94 vs 82.50 vs ~10.8 W across sessions), why
   LOAD/EPS L2 redistributed without a command, and what internal feedback
   source/bias/filter is used remain unresolved. `0x1060` difference is the
   strongest confirmed configuration axis but not proven causal.
5. **Protocol revision conflicts:** feed-in enum 2/3, `0x1024` scale/sign,
   `0x118D/0x118F` sign/scope, `0x1069–6B` vs LCD, `0x1060` mask vs readable
   behaviour, `0x1029` stale vs LCD, and V112351 vs V120005 safety/behavior
   differences lack firmware-specific manufacturer documentation.
6. **BMS/battery capacity and counters:** BMS SOC +3…+12 points above inverter,
   contradictory Ah fields, 52.5 V vs 406 V scaling, lifetime counter vs
   retained energy and downward inverter SOC drift over days; cannot
   independently validate physical battery charging or capacity.
7. **Capacitor transition:** operator-described ~6.8 A/+47.6 W vs ~0.3 A/−56.6 W
   remains absent from retained Labor data; no capacitor state/current
   registers; no capacitor removal/change is authorized or proposed.
8. **Watchdog/persistence/EEPROM:** timeout 0 disables; timeout recovery,
   action 1, Passive persistence across restart, EEPROM endurance and
   feed-in/Unbalanced/EPS arbitration remain unproven; always keep timeout
   0/0 and avoid periodic writes.
9. **Feed-in limitation mode 2/3 and per-phase targets:** not physically
   commissioned; Unbalanced Support write rejected; no independent per-phase
   setpoint API found in manufacturer or external sources.
10. **Firmware migration:** V112351 Austria archive safety header 1051 vs
    installed ARI 1008; Labor 608 package absent; compatibility/migration
    NO-GO remains.
11. **Standalone phase-reference firmware semantics:** the static V112351 vs
    V120005 `P1-|P2|` vs `P1-P2` headroom difference, the physical boundary of
    the DM-local P2 source (System A/B/C, internal grid current vs LOAD/EPS),
    and whether the difference becomes active on either installation remain
    unresolved without synchronized read-only AC/DC measurement and
    manufacturer confirmation. No operating behavior is inferred from the
    static equations alone.

## 12. References and provenance

Repository documents:

* [Labor sustained zero-PV battery charging and energy balance](labor-sustained-charging-energy-balance.md)
* [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md)
* [PCC sample mode, native CHINT evidence and synchronized comparison plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
* [ARI/Labor firmware inventory and V112351 migration assessment](ari-firmware-inventory-and-v112351-migration-assessment.md)
* [ARI/Labor firmware semantics independent review](ari-labor-firmware-semantics-independent-review.md)
* [AC power regulation, manual V13.2 and command-specific physical readiness](ac-power-regulation-and-command-readiness.md)
* [Passive Mode and external-control register research](passive-mode-registers.md)
* [Passive Power Scheduling 0x1187/6 commissioning readiness](passive-scheduling-0x1187-commissioning.md)
* [Signed AC LOAD acquisition and restricted Unbalanced Support commissioning](load-acquisition-and-unbalanced-support-commissioning.md)
* [Control commissioning baseline](../control-commissioning-baseline.md)
* [CHINT physical integration](../chint-physical-integration.md)
* [External energy management and Passive Mode research](external-energy-management.md)

Manufacturer/external references are listed with URLs, commits and files in
sections 3, 4 and 9. Private analysis scripts/outputs are under
`.private-evidence/advanced-ems-20261219/analysis/` and `.private-evidence/`
only; raw captures/serials/credentials/private network details are not
published in this document.

## 13. Addendum (2026-12-21) — Passive setpoint path goes ARM → DS directly

Newly traced ARM/DS code corrects the scope of the earlier DM-only Passive
interpretation recorded in §9.13:

* The Passive schedule write path (`0x1110=3` then `0x1187/6`
  Gdes/Blo/Bup) is identical in both ARM builds in register layout and lack of
  firmware range validation. The ARM sends a `B2/00` frame with 20-byte
  payload `[Bup,Blo,Gdes,0,0]` (signed big-endian I32) over the DSP channel to
  **DS** (the battery-side C28x controller); the DS parser receives it at
  `0x8b2e2`/`0x8b2a9` and dispatches to `0x8dae5`/`0x8d716`.
* The V120005 and V112351 DS Passive handlers and downstream battery-power
  regulation functions differ materially (`0x8c5e8`/`0x87ba5` vs
  `0x8dc73`/`0x88507`), including schedule storage addresses, branch gating
  and a two-state vs single-integrator regulation structure. Detail and
  evidence classification are in
  [§9.14 of the firmware DC-bus report](ari-labor-internal-power-regulation-dc-bus.md#914-passive-mode-command-path-arm-interpretation-armds-frame-and-ds-battery-regulation-divergence-2026-12-21).
* The DM `P2` `absf32`/headroom difference remains a verified static
  difference, but it is **not** the direct destination of the Passive
  Gdes/Blo/Bup setpoints and is algebraically non-binding at 40–50 W when
  their headroom is thousands of W per phase unless a hidden low limit or
  negative-P2 excursion is active. It cannot by itself explain the new
  Labor Passive observation.
* No documented Modbus setting was found that switches the DS V120005 law to
  a V112351-equivalent path. Further setting sweeps are therefore lower value
  than synchronized independent AC/DC metering and passive bus/meter capture;
  the new evidence bundle and operating-point comparison are in
  [§9 of the Labor sustained-charging report](labor-sustained-charging-energy-balance.md#9-2026-12-21-passive-mode-experiment-evidence-preservation-and-ari-comparison).

**Deepened 2026-12-21 DS follow-up.** The full DS state map, reset values,
handler branch differences, V120/V112 regulation equations, state diagrams,
mailbox/feedback tracing and December 19 command-sequence replay are now in
[§9.14.6–§9.14.12 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#9146-complete-ds-state-map-initialreset-values-and-cross-references).
The key replay result is negative and useful: with constant synthetic
feedback, different command histories reaching the same final `0/50/400`
command converge to the same steady state within each model (V120 and V112
still differ from each other because their regulation laws differ). Thus the
observed +10.8 W versus +50 W non-repeatability at identical `0/50/400`
requires a persistent difference in internal packet/status flags,
`3B7/3BD` feedback or physical plant state (or a latched branch not varied
in the replay), not just exponential ramp/filter memory. No documented
Modbus setting selects between the V120 and V112 DS laws; no production
change was made in this investigation.

**2026-12-21 mailbox/CHINT follow-up.** The DS `0x4D03` input modes, DM
CHINT DTSU666 master/decoder and `3BD` per-channel helper sums are now
documented in
[§9.15 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#915-dm-mailbox-modes-chint-derived-pcc-feedback-3b726-and-3bd-channel-sums-2026-12-21).
Mode 2 feeds DS `p45A@34/36/38` from 500-sample averages of DM `p3B7`, which
mix CHINT-decoded phase powers with an internal clamped `pf@06/3` term and
are packet-quantised to 10 W. It is therefore neither a raw CHINT forward nor
pure internal corrected power. V112 `3B7@26` is verified as `3BD@16 − H` with
scale/clamp/sentinel propagation, while `3BD@16/@18` are discontinuous
per-channel state/substate sums with no documented Modbus selector. The
extended offline simulation confirms that schedule/`Blo` alone gives the same
bounded final command in both variants; hidden DS state/flags/feedback remain
required to explain the historical ARI/Labor difference.

**2026-12-22 completion addendum.** The open `0x20` frame-builder ambiguity
and the corrected V112 PCC field map are resolved in
[§9.16 of the firmware report](ari-labor-internal-power-regulation-dc-bus.md#916-completion-addendum-arm-0x20-protocol-routes-corrected-v112-pcc-mapping-p1c26-low-power-branches-and-preserved-target-replay-2026-12-22).
`55 AA 02 ... 20` is the periodic ARM→DM path for `0x1069` PCC bias
(V120 `0x2966C`→DM `0x88174`→clamped `pf@06`; V112 `0x28C10`→DM
`0x87804`→clamped `pf@0C`), while `55 AA 01 ... 20` (V120 `0x2A96C`, V112
`0x29F18`) goes to DS and does not update DM `pf`. V112 CHINT phase powers
use `p17@24/26/28`→`p3B6@14/16/18`→`p3B7@1E/20/22`→mode-2 words
`0x1D..0x1F`→DS `p45A@34/36/38` (not the V120 `p17@26/28/2A`→`p3B6@1A/1C/1E`
→`p3B7@2A/2C/2E` offsets previously generalized). DS `p45A` is a reporting
path, not a `88507`/`87BA5` regulation input; V112 `3B7@26` reaches DM
`p1C@26` through the `0x5303` −10 W sentinel and only affects DM min/max
limits. No production or device change was made.

> **§9.27 update (2026-12-22):** Public professional EMS architecture review
> and the offline adaptive controller design/replay model are in
> [professional-ems-adaptive-controller-20261222](professional-ems-adaptive-controller-20261222.md).
> Post-trigger zero-PV ARI Gdes sensitivity is now measured as effectively
> null (battery Blo-locked; within-group PCC slope +0.0044 ± 0.0096 W/W), and
> the supported zero-PV authority remains scalar/coupled. No automatic
> physical control, Viewer integration or control-authority expansion is
> claimed.
