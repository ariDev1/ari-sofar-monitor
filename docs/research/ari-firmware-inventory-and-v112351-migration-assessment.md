# ARI / Labor firmware inventory and V112351 migration assessment

Status: 2026-12-19, read-only research assessment. Branch
`research/external-energy-management`. No Modbus write, firmware update or
downgrade, battery setting change, gateway permission change, service restart
or installation change was performed. Private inverter/logger serials, local
network details and proprietary firmware binaries are excluded from this
document; they remain only in ignored local private research material.

> **Update 2026-12-22 (§9.22 reassessment):** all three current archives
> plus the historical Labor V100013 archive were re-compared against the
> actual ARI/Labor inventories with the reusable script
> `research/firmware/assess_v112351_migration.py`. The overall
> **NO-GO** remains and is now quantified in the 20-requirement compatibility
> matrix (`docs/research/assets/ari-migration-20261222/firmware_migration_compatibility_matrix.csv`):
> 1 confirmed compatible (Austria region identifier), 1 partial (14-char
> serial read format; generation unknown), 5 confirmed incompatible (safety
> identity 1051≠1008/608, BMS/PCU V010033 pairing excludes V112351, package
> lacks BDU/BMS/PCU, migration cannot reproduce Labor full configuration) and
> 13 unknown manufacturer requirements. V112351 ARM lacks the V120005
> `%.14s`/`%.20s` serial format strings, so serial preservation/generation is
> unconfirmed. This report's earlier unresolved question 1/3/4/5 are refined
> in §9.22.6–9.22.7 and the concise draft SOFAR inquiry
> `docs/research/sofar-v112351-support-inquiry-20261222.md`. No firmware or
> device action was performed or authorized.

> Update 2026-12-19 (independent follow-up): operator LCD/app photographs and
> older local archives refine this assessment without any device action:
> ARI LCD shows BDU `V010011`, PCU `V010033`, `Austria TOR-A cos phi`, LED meter
> `Identified Success`, and later `EPS Mode Control Enable`; consequently the
> persisted `0x1029=[0]` is a stale 2026-12-14 read, not a confirmed current
> difference. Country `0x2004=[3328]` maps to Austria 13/00 and safety
> `0x2005=[1008]` matches the V120005 package safety header; Labor historical
> app shows Tor Erzeuger and `0x2005=[608]` does not match the downloaded
> V112351 Austria file version `1051` or old V100013 package version `801`.
> Labor BMS raw `10012` matches historical archive `V010012`; ARI BMS/PCU/
> BDU raw/LCD evidence matches `V010033`/`V010011`. BMS realtime capacity/
> temperature scales are firmware-dependent/unresolved decoding, and LCD
> `PCC Buy Power Control 0003.0kW` conflicts with mask-unsupported `0x106B`
> raw zero. See [independent firmware semantics review](ari-labor-firmware-semantics-independent-review.md).

## 1. Confirmed acquired firmware/identity evidence

Raw words, decode candidates, timestamps and provenance were read from the
persisted production SQLite evidence acquired through existing interfaces.
`V001` hardware version is coarse; no model/rated-power register is exposed by
a mask-supported definition (`0x06ED` is mask-unsupported).

| Item | ARI (`inverter_home`) | Labor (`inverter_lab`) | Qualification |
|---|---|---|---|
| Model reference | HYD 10KTL-3PH | HYD 8KTL-3PH | Operator/config reference; not a register identity |
| Hardware version `0x044D/2` | `[22064,12337]` = `V001` | same `V001` | Read-verified; coarse |
| Communication chip firmware `0x044F/4` | `[12374,12594,12336,12341]` = `V120005` | `[12374,12593,12851,13617]` = `V112351` | Read-verified; identical to DSP strings |
| DSP master `0x0453/4` | `V120005` | `V112351` | Read-verified |
| DSP slave `0x0457/4` | `V120005` | `V112351` | Read-verified |
| Modbus protocol `0x0044/1` | `[310]` = `01.36` | `[264]` = `01.08` | Read-verified BCD |
| ARM/controller separate identity | unavailable | unavailable | Same strings on three fields do not prove one shared binary or independent ARM identity |
| Safety firmware version | unavailable | unavailable | Raw safety/profile `0x2005/1`: ARI `[1008]`, Labor `[608]`; encoding unresolved |
| Logger firmware | configured reference `LSW3_15_MQTT_270A_1.22` | configured reference `LSW3_15_MQTT_270A_1.10` | Not acquired via Modbus; local reference only |
| BMS version word `0x900B/1` | `[10033]` | `[10012]` | Read-verified; package mapping inferred only |
| BMS components `0x9018-0x901B` | `[86,1,0,33]` | `[86,1,0,12]` | Read-verified; rendering/encoding unresolved |
| BMS/PCU per module, installed BDU | unavailable | unavailable | Only served-pack/aggregate BMS read exists; no per-module identity/read selector; 0x9020 selector write forbidden |
| BMS alarms `0x9016/2` | `[4096,0]`, bit 28 set | `[0,0]` | Read-verified; bit meaning unresolved |

### Grid code and capability masks

| Mask/register | ARI raw | Labor raw | Difference |
|---|---|---|---|
| Country code `0x2004/1` | `[3328]` = `0x0D00` | same | Raw identifier only; mapping unresolved |
| Safety version `0x2005/1` | `[1008]` | `[608]` | Raw identifier only; encoding unresolved |
| Core1 `0x2000/4` | `[57344,0,0,127]` = `0xE00000000000007F` | same | None |
| General `0x0040/4` | `[0,0,0,31]` | same | None |
| System info `0x0440/4` | `[0,0,8191,61423]` | same | None |
| Realtime sysinfo `0x0400/4` | `[16383,65473,1409,65535]` | same | None |
| Internal `0x06C0/4` | `[0,504,1,65535]` | same | None |
| AC block `0x0480/4` | `[0,49976,26380,57727]` = `0xC338670CE17F` | `[0,49944,25356,24895]` = `0xC318630C613F` | ARI extra total Q + phase active P bits |
| Battery block `0x0600/4` | `[0,0,3,65535]` = `0x3FFFF` | `[0,0,0,2047]` = `0x7FF` | ARI extra Battery2 fields `0x060B-0x0611` |
| Battery totals `0x0640/4` | `[0,896,0,4095]` | same | None |
| Energy stats `0x0680/4` | `[0,0,4095,65535]` | same | None |
| BMS system `0x9000/4` | `[0,1,4095,65535]` | same | None |
| BMS pack `0x9040/4` | `[1023,65535,65535,65535]` | same | None |
| Basic config `0x1000/4` | `[16895,25598,30,65535]` = `0x41FF63FE001EFFFF` | `[16895,25598,26,65535]` = `0x41FF63FE001AFFFF` | ARI extra `0x1012` support |
| Config battery `0x1040/4` | `[0,4,2047,65535]` | same | None; `0x1060/1069/106A/106B` clear despite bounded research reads |
| Remote1 `0x1100/4` | `[15,65535,65535,4095]` | same | None |
| Remote3 `0x1180/4` | `[0,1023,65535,65535]` | same | None |

## 2. Downloaded firmware package inspection (no execution)

All three official archives in local `Downloads/SOFAR` were inspected read-only
via ZIP listing, per-file sizes/SHA-256, binary header/strings inspection and
release-note text extraction. Firmware files were not executed, flashed or
copied into the repository.

| Archive | Archive SHA-256 | Contents and target evidence | Release notes / compatibility |
|---|---|---|---|
| `HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich).zip` (395,160 bytes) | `d614acb6c9875d5829f7e1139bbda2d35d46a23c5ca4b2a3f205eeba2aff597f` | `ESHV_ARM.bin` (450,560 B; ARM Cortex-M vector header; string `V112351`); `ESHV_DM.bin` (186,368 B; `V112351`, target inferred); `ESHV_DS.bin` (120,832 B; `V112351`, target inferred); `safety/013-000-1051.txt` (3,033 B; header `COUNTRY&Region&Ver:13,00,1051,`; `CS:111,136`). No `ESHV_SAFETY.bin`; no BDU/BMS/PCU. | **No release note PDF or compatibility statement in archive.** Package dated 2024-04-07. |
| `HYD 5-20KTL-3PH_Firmware_2025-04-14_V120005.zip` (639,555 bytes) | `0212bf7ad75b08360fe0aacd97e79d6c50a49e0d49bd6dc9a1f37f07c3a98927` | `ESHV_ARM.bin` (467,968 B; ARM Cortex-M header); `ESHV_DM.bin` (187,392 B); `ESHV_DS.bin` (120,832 B); `ESHV_SAFETY.bin` (336,896 B, `SAFE` container with Germany/VDE-AR-N 4105 strings); release-note PDF. | HYD 5-20KTL-3PH changelog dated 2025-04-16, latest V120005. Lists HYD 5/6/8/10/15/20KTL-3PH models. Changes include battery status/SOC LCD, Feed-in priority mode, SOC automatic calibration once/30 days on by default, battery over/low-temperature protection prompts IDs 186/187/188/190, TOU/timing optimization, BTS 5K parallel/wakeup/E-Saving/address fixes, EPS recovery discharge buffer LCD setting. Compatibility: LSW3 logger 1.10 or above; BTS 5K V010028; BTS 5K-BDU V010010; Chint meter only. Hardware changes: NA. |
| `HYD 5-20KTL-3PH_Firmware_2026-05-07_V120005 (BDU-V010011 BMS+PCU-V010033).zip` (934,311 bytes) | `366d65fe8efedfa1870c0aa1f63c06df7122dceb1cec6cd6adc0160014bbfcf8` | Same four ESHV binaries with **identical SHA-256** to the 2025 V120005 archive, plus `BTS-5K_BDU_G2.bin` (17,408 B ARM Cortex-M, strings `V010011`/`BTS-BDU`), `HYD3-6K-HV_BMS.bin` (132,096 B ARM Cortex-M, `V010033`), `HYD3-6K-HV_PCU.bin` (81,920 B, version `V010033`, target inferred). | BDU V010011 note (2024-11-11) fixes EEPROM read/write issue. BTS 5K V010033 note (2026-04-15) adds cell-temperature-too-high protection triggering battery sleep and resolves occasional SOC jump; compatibility lists HYD 5-20KTL-3PH **V120005** and ESI 3-6K-S1 V050023. HYD V120005 note unchanged. |

`ESHV_DM`, `ESHV_DS` and `HYD3-6K-HV_PCU` target mapping is inferred from names
and register descriptions, not independently verified from a header. Proprietary
binaries and full private manifests stay outside Git.

## 3. Configuration comparison by focus area

| Focus | ARI | Labor | Assessment |
|---|---|---|---|
| Configured battery max charge/discharge current | `0x104B/104C` `[3500]`/`[3500]` = 35/35 A | `[1400]`/`[1400]` = 14/14 A | Confirmed model/config difference |
| Dynamic pack current limits `0x0644/2` | `[266,1333]` = 2.66 A charge / 13.33 A discharge | `[1333,1333]` = 13.33/13.33 A | Confirmed raw difference; authority/scale/units unresolved |
| DOD/EOD `0x104D/104E` | `80%/80%` | `90%/90%` | Confirmed difference |
| Battery profile `0x104F–0x1052` | 200 Ah / 450 V / cell type 0 / EPS buffer `[5]`=5% | same | Same inverter-held profile contradicts installed BTS 5K; EPS buffer not an EPS reserve |
| BMS communication protocol `0x1046` | `[11]` BTS 5K | `[11]` | Same |
| BMS alarm `0x9016/2` | `[4096,0]`, bit 28 set | `[0,0]` | Meaning unresolved; ARI charges while set; not established unconditional charge prohibition |
| BMS temperature/SOC live snapshot | latest `0x900E/8` raw `[68,536,1,70,69,100,0,0]`; 7.0 °C, SOC 69%, SOH 100% | raw `[922,525,10,23,93,100,0,0]`; 2.3 °C, SOC 93%, SOH 100% | Scales/capacity unit inconsistent; operating-state/temperature confound |
| Energy-saving/sleep behaviour | No direct setting acquired; V120005 note fixes BTS 5K E-Saving entry and SOC=0 dormancy/wake-up/charge defects | No direct setting; no V112351 release note | Firmware-feature difference possible; behavior for V112351 unconfirmed |
| Automatic SOC calibration | No register acquired; V120005 note adds automatic calibration every 30 days default on | No register acquired; no V112351 release note | Present in V120005 release note; V112351 support unknown |
| EPS recovery discharge buffer `0x1052` | `[5]` = 5% (off-grid recovery buffer) | `[5]` = 5% | Same value; V120005 adds LCD setting; V112351 behavior unconfirmed |
| EPS control `0x1029` | `[0]` disabled | `[1]` enabled no cold start | Confirmed raw difference; operator reports EPS enabled on both; unresolved conflict; do not write |
| PCC sample mode `0x1060` / CT ratio `0x1062` | `[1]` meter / `[40]` (bounded mask-exception read) | `[0]` unpopulated response word on `V112351` / `[40]` | Correction: Labor raw zero does **not** establish meter disabled/unselected; same CT ratio. PCC bias/purchase group `0x1069/3` raw `[0,0,0]` both under bounded exception; mask declares unsupported |
| Self-use / Passive / regulation raw settings | `0x1110=[0]`, `0x1038=[1]`, `0x1035=[0]`, `0x1023=[0]`, `0x1024=[0]`, `0x1105=[0]`, active limits `[1000]`/`[1000]`, reactive `[0]`, PF `[100]`, timeout/action `[0,0]`, `0x1187/6=[0]*6`, `0x1187/10=[0]*10` | same except `0x1187/10` not acquired | Key stored settings mostly identical; PCC source and EPS raw differ; effective algorithm/Unbalanced Support behavior not proven by register values |

## 4. Compatibility assessment and missing confirmations

The V112351 Austria package is **not established** as suitable for the exact
ARI hardware/battery stack:

* Archive lacks a release note/model list/hardware-revision compatibility
  statement; both devices only report coarse hardware `V001`.
* V112351 package replaces `ESHV_SAFETY.bin` with the Austria safety/country
  text file (`13,00,1051`). ARI raw country `0x2004=[3328]` (`0x0D00`) is
  consistent with country 13 but not proof; safety raw `[1008]` differs from
  Labor `[608]`, encoding unresolved. Manufacturer must confirm safe
  applicability of this Austria safety package and downgrade permissibility.
* ARI aggregate BMS raw `10033`/`[86,1,0,33]` numerically resembles BTS 5K
  V010033, but mapping is inferred; installed BDU/per-module PCU/BMS versions
  are unavailable. The V010033 release note pairs only with HYD V120005. The
  V112351 archive contains no battery release notes/firmware.
* Logger configured reference 1.22 meets V120005 `>=1.10`; V112351 has no
  logger/meter statement.
* No downgrade restrictions, rollback/roll-forward requirements, or
  interruption handling are documented. Original V120005 packages are
  available locally with recorded checksums, but rollback compatibility after
  V112351 is unconfirmed.
* Existing evidence cannot isolate firmware as causal because model rating,
  PCC source mode, capability masks, BMS firmware/limits/alarm, temperature/SOC
  and sleep/calibration features differ simultaneously.

### Unresolved questions for SOFAR

1. Is the Austria `V112351-51-51` package approved for the exact ARI
   HYD 10KTL-3PH hardware revision `V001` and with installed BDU/BMS/PCU/BTS
   5K firmware (including BMS `V010033`/BDU `V010011` candidates)?
2. What is the approved downgrade procedure/order and what V120005 rollback
   package/procedure is supported? Are battery firmware changes required?
3. How does the Austria `safety/013-000-1051.txt` file map to registers
   `0x2004`/`0x2005`, and is it valid for ARI's current `[3328]`/`[1008]`
   profile? Why is `ESHV_SAFETY.bin` absent?
4. What are per-module BMS/PCU firmware versions, and how can they be read
   without pack selection writes? Does V112351 support BTS 5K BMS/PCU V010033?
5. Provide V112351/protocol 01.08 release notes and register-semantics changes
   for Unbalanced Support, PCC sampling, feed-in limitation, remote power
   block, Passive scheduling, EPS/recovery buffer, sleep/E-Saving, automatic
   SOC calibration and BMS alarm bit 28/temperature protections.
6. Is logger `LSW3_15_MQTT_270A_1.22` and CHINT meter compatible with
   V112351/01.08?
7. What readback/LCD/cloud criteria prove each processor/safety image updated
   successfully and trigger rollback?

## 5. Prepared migration and verification outline

The full private plan records: complete pre-migration snapshot of identity,
firmware, masks, battery profile/limits, BMS words, regulation settings,
configuration registers, audit chains and measurement baseline; original
V120005 recovery archives with checksums; manufacturer-approved procedure and
rollback requirements; post-migration protocol/catalogue/mask validation and
recommissioning of firmware-specific physical controls (treat all as
uncommissioned until separately validated); and a controlled A/B/A comparison
with Labor unchanged using matched excitation/SOC/temperature, raw+decoded
evidence, and descriptive phase/PCC/battery metrics. No execution is currently
authorized.

## 6. Recommendation

* **NO-GO** for the actual ARI V112351 downgrade now. Missing manufacturer
  confirmations (hardware/Austria safety package, battery/BDU/BMS/PCU,
  downgrade/rollback, logger/01.08) prevent a supported migration.
* **GO** only for read-only follow-up and obtaining the written SOFAR
  confirmations and approved procedures above. Reassess after those are
  supplied; then use the controlled before/after plan with Labor unchanged.
