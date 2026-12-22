# Passive Mode and external-control register research (read-only)

Status: research documentation and read-only catalogue/diagnostic foundation,
2026-12-16. Version baseline in `pyproject.toml` is unchanged; schema remains
v9. **No physical write, Passive Mode activation, configuration change,
production database migration or production service interruption was performed
for this research.** Manufacturer `RW`/`RWV` access labels describe what the
manufacturer documents; they are not application write permission.

This file is the register-level reference for external energy-management (EMS)
control blocks on SOFAR HYD three-phase hybrid inverters. Architecture and
safety design are in [ems-architecture](../ems-architecture.md); broader
research findings and explicit answers are in
[external-energy-management](external-energy-management.md).

## Evidence sources and confidence

| Source | Revision / location | What it supports | Limits |
|---|---|---|---|
| SOFAR G3 Modbus Protocol English V1.22 only 3PH workbook | `SOFAR_Modbus_Protocol_English_G3_V1.22.only.3PH.xlsx`, sheet `Address Description` rows 609–662 and `Version update log`; community link referenced by `ha-solarman` | Exact V1.22 register names, widths, scale, sign, enum values, write grouping notes and passive mode descriptions | Manufacturer workbook but not firmware-1.08/1.36-specific; no local hardware validation |
| SOFAR HYD-3PH / SOFAR-G3 Modbus Protocol PDF, 2021-10-14 | Remote control section `0x1100–0x12FF`, rows 1100–11A9 | Earlier revision of the remote block and 2021-only `Gdzup`/`Gdzlo` and scheduler definitions (`0x118D–0x11A9`) | Older than V1.22; row 1189 contains a copy/paste conflict; 2021-only definitions are absent from the V1.22 table |
| SOFAR `Sofar Inverter MODBUS en V1.41` (2025-08) and forum-attached V1.43 (2026-07), inspected 2026-12-17 | Section 5.12 `Passive Mode Scheduling Parameter` at `0x1187/10`: `Gdes`, `Blo`, `Bup`, `0x118D` Allowed feed-in power, `0x118F` Allowed grid import power; section 5.11 action `0` Standby / `1` Hold last state; FC `0x10` write only | Generic G3 documents, not V120005/01.36-specific; no 10-word write-length/grouping/order table; `0x118D`/`0x118F` names/signs conflict with 2021 definitions; see [ari-v141-100w-commissioning-preparation](ari-v141-100w-commissioning-preparation.md) |
| Existing local study | [ari-labor-regulation-comparison](ari-labor-regulation-comparison.md), stored ARI/Labor auxiliary evidence | Current readback of selected remote-control registers; local firmware comparisons | Passive block `0x1180–0x11A9` was not requested in that study; no write tests |
| Community implementations (corroboration only) | `evcc` `sofarsolar-g3.yaml`; `davidrapan/ha-solarman` `sofar_g3hyd.yaml`; `mimikm/HA-Sofar-Modbus` `registers.py`/`coordinator.py`; `vbartusevicius/sofarsolar-mqtt` `Registers.h`/`Inverter.cpp` README | Corroborates passive layout `0x1187/0x1189/0x118B` I32 W, timeout `0x1184`, action `0x1185`, write block 6 words, high-word-first ordering and sign conventions | Not manufacturer validation; implementations document own assumptions/quirks and differ in details; never copy their write logic into this read-only project |

Confidence vocabulary used below:

* **Documented** — explicit manufacturer text in both/relevant PDF/workbook.
* **Read-verified locally** — actual stored FC03 observation from the local
  ARI/Labor installations (values remain in private evidence; only sanitized
  conclusions are recorded here).
* **Community-observed** — repeatable implementation assumption without local
  physical validation.
* **Unresolved / conflicting** — sources differ or no local evidence exists; no
  default or guessed interpretation is substituted.

## Catalogues and diagnostic plan

* `registers/sofar_hyd_g3_ems_research.toml`
  (`sofar_hyd_g3_ems_research@0.1.0`) is a separate, independent,
  disabled-by-default research catalogue. It contains 18 definitions used by
  the fixed diagnostic plan and 15 `legacy_2021` definitions (`0x118D–0x11A9`)
  that are retained as unresolved evidence but are **not requested**.
* `src/ari_sofar/ems_research.py` contains the fixed FC03 request plan,
  capability-mask gating, raw-before-decode storage and conservative rate
  limiting. It exposes no write, selector or scan method and is not imported by
  production acquisition, diagnostics, metadata discovery, web or UI.
* `tools/ems_diagnostic.py` is the operator tool. It requires explicit
  `--confirm-exclusive-ownership`, acquires `ServiceOwnership` before opening a
  transport/database, refuses the operational database, uses the existing
  transport registry (`solarman_v5`, `modbus_rtu`, `remote_rtu`), and writes a
  separate private evidence database and optional ledger.

## Remote-control block `0x1100–0x113F`

The Remote1 mask at `0x1100–0x1103` is a `MASK64` gate for the 64 addresses
starting at `0x1100`. As everywhere in this project, the low address is the
most significant mask word, bit *n* represents `base + n`, and all four self
bits (`base+0..base+3`) must be set or the mask is unusable (`capability_unknown`).
A capability bit is not semantic validation and a clear bit is not proof of
zero (see [capability-mask-semantics](../capability-mask-semantics.md)).

| Address | Definition (V1.22 row) | Type / scale / unit | Documented semantics | Local status / caveats |
|---:|---|---|---|---|
| `0x1100–0x1103` | `AddressMask_Config_Remote1` (609) | `MASK64` / bitmask / R | Masks `0x1100–0x113F` | Read-verified locally raw `[15, 65535, 65535, 4095]` = `0x000FFFFFFFFF0FFF` on both (2026-12-16, self-bits valid); supports offsets 0–11 and 16–51 |
| `0x1104` | `Remote_On_Off_Control` (610) | `U16` / 1 / mode | 0 power off, 1 power on; RW | Read-verified locally `[1]` → `power_on` on both (2026-12-16); V1.22 write note says fixed address `0x10A5`, an apparent documentation typo versus readable `0x1104`; no write |
| `0x1105` | `Power_Control` (611) | `U16` / 1 / bitmask | V1.22 bits 0 active enable, 1 reactive enable, 2 reactive mode (0 reactive, 1 PF), 3 SVG enable, 4 SVG reactive mode (0 fixed reactive, 1 reactive) | Read-verified locally raw `[0]` on both (remote control inactive). 2021 PDF documents only bits 0–2; bits 3–4 are version-dependent/unresolved. Unknown bits remain raw |
| `0x1106` | `Active_Power_Export_Limit` (612) | `U16` / 0.1 / % | Output maximum active power percentage, 0..1000 (0..100.0 %) | Read-verified locally `[1000]` → 100.0 % on both (inactive/default context); only meaningful under remote control flags; not a direct W PCC target |
| `0x1107` | `Active_Power_Import_Limit` (613) | `U16` / 0.1 / % | Input maximum active power percentage, 0..1000 | Read-verified locally `[1000]` → 100.0 % on both; same caveat |
| `0x1108` | `Reactive_Power_Setting` (614) | `I16` / 0.1 / % | Reactive power percentage −1000..1000; 2021 PDF adds inverter end positive leading / negative lagging | Read-verified locally `[0]` on both; signed raw preserved; model limit unresolved |
| `0x1109` | `Power_Factor_Setting` (615) | `I16` / 0.01 / p.u. | Power factor −100..100 (−1.00..1.00 p.u.); 2021 PDF adds positive leading / negative lagging | Read-verified locally `[100]` → 1.00 p.u. both; signed raw preserved |
| `0x110A` | `Active_Power_Limit_Speed` (616) | `U16` / 1 / % | Active power limit change rate 1..65535 | Read-verified locally `[100]` → 100 % on both; tied to flags; exact dynamic behavior unverified |
| `0x110B` | `Reactive_Power_Response_Time` (617) | `U16` / 0.1 / s | Reactive power response time 0..6553.5 s | Read-verified locally `[1]` → 0.1 s on both; tied to flags |
| `0x110C` | `SVG_Fixed_Reactive_Power_Setting` (618) | `I16` / 0.1 / kvar | SVG fixed reactive power −3276.8..3276.7 kvar; V1.22 says not used, readable | V1.22-only; reserved/absent in 2021 PDF; mask-declared unsupported on both local devices (not requested; `unsupported_by_mask`) |
| `0x1110` | `Energy_Storage_Mode_Control` (620) | `U16` / 1 / mode | 0 self-consumption/self-use, 1 time-of-use tariff, 2 timed charge/discharge, 3 **Passive mode**, 4 peak-shaving; V1.22 text also names 5 off-grid and 6 generator despite adjacent range 0..4; community mapping adds 7 export priority | Read-verified locally raw `[0]` self-use on both. Values 5/6/7 intentionally remain `unknown_enumeration`; no write |
| `0x1112` | `Timing_On_Off_Control` (622) | `U16` / 1 / bitmask | bit 0 charge enable, bit 1 discharge enable | Read-verified locally `[0]` → `disabled` on both; schedule selector `0x1111` intentionally omitted from diagnostic plan |
| `0x1111`, `0x1113–0x112F`, peak-shaving `0x1130–0x113F` | Timed/TOU/peak-shaving rules and selectors | mixed | Documented in V1.22/2021 PDF | **Not requested** by the EMS diagnostic plan because selector/write semantics and shadow/EEPROM behavior need separate authorization and evidence; never write selectors (`0x1111`, `0x1120`, `0x1130` etc.) as a diagnostic shortcut |

### Remote-control interpretation boundaries

* Readback of `0x1105=0` and default limits does not prove which remote-control
  algorithm or priority the inverter applies when bits are enabled; that needs
  controlled write evidence outside this milestone.
* `0x1106/0x1107` are percentages, not direct W requests. Their relation to
  feed-in limitation (`0x1023/0x1024`), anti-reflux and Passive `Gdes` is not
  documented and must not be assumed equivalent.
* `0x1110` selectors `0x1111`/timed/TOU/peak-shaving rules use write-triggered
  updates and EEPROM persistence in the documentation; they are deliberately
  excluded from the read-only diagnostic plan.

## Passive Mode block `0x1180–0x11BF`

### Capability mask

`0x1180–0x1183` is `AddressMask_Config_Remote3` (`MASK64`, R), gating the 64
addresses starting at `0x1180`. The same self-bit rule and raw-word preservation
apply. Read-verified locally raw `[0, 1023, 65535, 65535]` =
`0x000003FFFFFFFFFF` on both (2026-12-16, self-bits valid); supports offsets
0–41 (`0x1180–0x11A9`) and declares offsets 42–63 unsupported. The read-only
tool requests the mask first and skips any follow-up whose complete word range
is not declared supported.

### Manual/Passive definitions

| Address | Definition | Type / scale / unit | Documented semantics | Conflicts / unresolved points |
|---:|---|---|---|---|
| `0x1184` | `Passive_Timeout` (V1.22 row 654; 2021 row 1184) | `U16` / 1 / s, RW | Passive-mode communication timeout, default 0, range 0..65535 s; writing 0 disables timeout; when no communication arrives within timeout the inverter executes timeout action. 2021 PDF says write together with `0x1185`; V1.22 says fixed first address `0x1184`, length 2 | Read-verified locally `[0]` → 0 s (timeout disabled) on both (2026-12-16). Community `sofarsolar-mqtt` README reports the shortest selectable value as 300 s, but that is an app-level observation not in the register protocol. Do not assume a 60 s timeout or a 300 s firmware limit |
| `0x1185` | `Passive_Timeout_Action` (655; 1185) | `U16` / 1 / mode, RW | 0 forces standby; 1 forces return to the energy-storage mode before entering passive mode | Read-verified locally `[0]` → `force_standby` on both (2026-12-16); inert while timeout is 0 until timeout is configured. Effect under active converter/battery conditions is not locally verified; requires controlled test |
| `0x1186` | `Passive_Rsvd1` (656; 1186) | reserved | Reserved; not requested | No interpretation |
| `0x1187` | `Passive_Manual_Gdes` (657; 1187) | `I32` / 1 / W, high word at lower address, RW | Manual mode desired grid power `Gdes`, range −2147483648..2147483647 W. **Both documents state: positive = power from grid to system (import); negative = power from system to grid (export).** V1.22 marks these registers volatile | Read-verified locally raw `[0, 0]` → 0 W on both (2026-12-16, mask-supported). See detailed sign discussion below. Control effect/tracking not validated locally; telemetry convention must not be conflated; write grouping is `0x1187` length 6 (or special `0x1189` length 4) but no write is implemented |
| `0x1188` | Low word of `Gdes` | `U16` raw | Part of `I32` at `0x1187` | Must be preserved as raw word |
| `0x1189` | `Passive_Manual_Blo` (659; 1189) | `I32` / 1 / W, high word first, RW | V1.22 identifies minimum battery charge/discharge power `Blo`: **positive = charging, negative = discharging**. 2021 PDF row 1189 contains a copy/paste conflict repeating `Gdes` text/sign, while its field name and `0x118B` are battery power | Read-verified locally raw `[0, 0]` → 0 W on both (2026-12-16, mask-supported). Conflicting 2021 text versus V1.22/field name/community implementations remains unresolved; V1.22 correction is the strongest documentary evidence, but neither control sign nor clamping is physically validated locally. Do not treat as independent battery setpoint without verifying interaction with `Gdes`, `Bup`, BMS/SOC/temperature limits |
| `0x118A` | Low word of `Blo` | `U16` raw | Part of `I32` at `0x1189` | Preserve raw |
| `0x118B` | `Passive_Manual_Bup` (661; 118B) | `I32` / 1 / W, high word first, RW | Maximum battery charge/discharge power in Manual mode `Bup`: **positive = charging, negative = discharging**, range ±2^31 W | Read-verified locally raw `[0, 0]` → 0 W on both (2026-12-16, mask-supported). Bound-pair relationship `Blo ≤ Bup` and validity enforcement are not written in the inspected documents; community software enforces ordering, but that is not manufacturer proof |
| `0x118C` | Low word of `Bup` | `U16` raw | Part of `I32` at `0x118B` | Preserve raw |

V1.22 marks the `0x1187/0x1189/0x118B` (and low-word) registers “volatile”;
community `sofarsolar-mqtt` cautions that no public source proves whether the
block is EEPROM-backed and recommends change-only writes to avoid flash wear.
Until hardware/vendor evidence resolves this, any future controller must treat
write endurance as a safety requirement and must not poll/re-send writes.

### `0x1187` sign and semantics resolution

1. **Documented meaning (high confidence for the protocol text):** `0x1187` is
   `Passive_Manual_Gdes`, signed 32-bit big-endian/high-word-first, unit W,
   positive **import** (grid to system) and negative **export** (system to
   grid). This is stated identically in the 2021 PDF and V1.22 workbook, and
   community implementations (`evcc`, `HA-Sofar-Modbus`) treat positive as
   importing/negative as exporting for Passive desired grid power.
2. **What is not resolved locally:** the actual local firmware applicability
   and support bit in `0x1180`, exact tracking/accuracy/filtering, whether
   `Gdes` is interpreted as instantaneous grid target with battery/PV
   compensation, and how it interacts with grid export limits, Unbalanced
   Support, EPS, battery limits and PV surplus. No local Passive Mode read or
   write exists.
3. **Sign trap:** `Gdes` sign is explicitly manufacturer-documented; do not
   assume it matches telemetry registers such as `0x0488` (whose sign status is
   unvalidated in the local production catalogue and whose community
   conventions use different scaling/sign presentation). Any future control
   loop must verify signs against measured import/export with a safe low-power
   reference test before closing a loop.
4. **Battery bounds:** `Blo`/`Bup` are documented as minimum/maximum battery
   charge/discharge power, positive charging/negative discharging. Whether the
   inverter treats them as hard bounds, targets or a window, how it enforces
   `Blo ≤ Bup`, and how BMS/SOC/temperature/rated-power limits override them
   are manufacturer-internal until tested. An asymmetric window
   `Gdes=0, Blo=0, Bup=max` is used by community “battery saver” logic, but that
   is an implementation observation, not local validation.

### 2021-only definitions `0x118D–0x11A9` (uncertain/unresolved)

The 2021-10-14 PDF also defines manual grid buy/sell bounds and a passive
scheduler:

| Address range | 2021 definitions | V1.22 status | Research decision |
|---|---|---|---|
| `0x118D–0x118E`, `0x118F–0x1190` | `Passive_Manual_Gdzup`, `Passive_Manual_Gdzlo` (I32 W); grid sell/buy bounds; `Gdzup` note says only works with peak-shaving mode | Absent from the V1.22 Address Description table; V1.22 version log mentions a data-type update for some addresses but the table jumps from `0x118C` to `0x1300` | Catalogue retains definitions; **not requested** by diagnostic tool; conflict unresolved |
| `0x1191–0x11A4` | `Passive_Scheduler_Gdes_Ante`, `Blo_Ante`, `Bup_Ante`, `Gdzup_Ante`, `Gdzlo_Ante`; `Gdes_Post`, `Blo_Post`, `Bup_Post`, `Gdzup_Post`, `Gdzlo_Post` (I32 W) | Absent from V1.22 table | Catalogue retains definitions; **not requested**; scheduler semantics/priority/EEPROM behavior unresolved |
| `0x11A5–0x11A6`, `0x11A7–0x11A8` | `Passive_Scheduler_StartTime`, `Passive_Scheduler_DurationTime` (U32 s, high word first) | Absent from V1.22 table | Catalogue retains definitions; not requested |
| `0x11A9` | `Passive_Scheduler_ManagementMode` (U16: 0 spontaneous self-use, 1 manual, 2 scheduler) | Absent from V1.22 table | Catalogue retains definition; not requested |

These legacy definitions illustrate why the versioned catalogue records
provenance explicitly: a register map copied from one firmware/revision can
silently grant access to addresses removed or reinterpreted in another.

## Mask/unsupported/zero/exception semantics for this block

The research diagnostic deliberately preserves separate outcomes:

* `mask_unavailable`: mask request failed (communication error, Modbus
  exception or malformed response); follow-ups are not sent.
* `capability_unknown`: mask read succeeded but self-bits are clear; follow-ups
  are not sent, and the original words remain evidence.
* `unsupported_by_mask`: mask is valid but a target bit is clear; no physical
  request is sent. This is **not** a zero value.
* `success` with zero raw words: the device answered and the mask declared the
  range supported; zero is preserved as raw zero and still has
  `semantic_status=documented_unverified`.
* `modbus_exception`: device/transport returned a Modbus exception; exception
  text/code and any raw bytes exposed by the transport are preserved, no retry.
* `communication_error`: timeout/connection/gateway-availability failure;
  preserved separately from a Modbus exception, no retry.
* `transport_error`: non-communication transport configuration/auth/ownership
  rejection (for example a gateway allowlist rejection); the original
  category is kept in `transport_error_category` and it is not labelled as a
  device communication failure.
* `malformed_response`: response word count did not match the request; raw
  words that arrived are preserved but no decode value is fabricated.
* Decode/storage failures are marked on the block/value separately and never
  relabelled as communication failures.

No mask bit is rewritten, no zero is substituted for an unavailable register,
and no manufacturer `RW` bit becomes an application write permission.

## Firmware comparison relevant to this block

Local evidence from the prior study established:

* ARI: firmware `V120005`, protocol `01.36`, raw safety/profile `0x2005=1008`,
  PCC sample mode `0x1060=1`, EPS `0x1029=0`, storage mode `0x1110=0`.
* Labor: firmware `V112351`, protocol `01.08`, raw safety/profile `0x2005=608`,
  PCC sample mode `0x1060=0`, EPS `0x1029=1`, storage mode `0x1110=0`.
* Both had remote power-control flags `0x1105=0`, active export/import limits
  `0x1106/0x1107=[1000]` (100.0 %), reactive/PF setpoints default in readback,
  and `0x1110=0` self-use.
* Before the 2026-12-16 live run neither installation had recorded `0x1180` or
  passive manual/timeout reads. The subsequent authorized read-only run (above)
  confirmed identical Remote1/Remote3 masks and Passive Manual support/values
  on both firmware generations; dynamic control behavior remains unverified.


## Local read-only observations (2026-12-16)

Operator-authorized read-only execution was performed on both inverters with
exclusive communication ownership: the production monitor service was stopped
for the probe and restored immediately afterward; ARI used `remote_rtu` through
the existing authenticated Omarchy gateway/tunnel (the private gateway allowlist
was temporarily extended with exactly the 18 reviewed FC03 read intervals under
separate operator authorization, then restored byte-for-byte and verified by
SHA-256 before restarting the gateway), and Labor used `solarman_v5`. The probe
used a separate private SQLite database/ledger outside Git; no inverter write,
configuration change, operational database change or acquisition-config edit
was performed. Each device received 18 fixed requests with a 0.5 s minimum
request interval and no retries. Both devices returned **17 success and 1
`unsupported_by_mask`** (`svg_fixed_reactive_power_setting`, `0x110C`); there
were zero Modbus exceptions, communication failures or malformed responses in
the final run. Raw evidence remains private; sanitized results are:

| Parameter | Address | ARI raw → candidate | Labor raw → candidate | Mask status both |
|---|---:|---|---|---|
| Remote1 capability mask | `0x1100–0x1103` | `[15, 65535, 65535, 4095]` = `0x000FFFFFFFFF0FFF` | identical | mask valid (self-bits set); supports offsets 0–11 and 16–51 |
| Remote3 capability mask | `0x1180–0x1183` | `[0, 1023, 65535, 65535]` = `0x000003FFFFFFFFFF` | identical | mask valid (self-bits set); supports offsets 0–41 (`0x1180–0x11A9`) |
| Remote on/off | `0x1104` | `[1]` → 1 power on | identical | declared supported |
| Power control flags | `0x1105` | `[0]` → bits inactive | identical | declared supported |
| Active export limit | `0x1106` | `[1000]` → 100.0 % | identical | declared supported |
| Active import limit | `0x1107` | `[1000]` → 100.0 % | identical | declared supported |
| Reactive setpoint | `0x1108` | `[0]` → 0.0 % | identical | declared supported |
| Power factor setpoint | `0x1109` | `[100]` → 1.00 p.u. | identical | declared supported |
| Active limit change speed | `0x110A` | `[100]` → 100 % | identical | declared supported |
| Reactive response time | `0x110B` | `[1]` → 0.1 s | identical | declared supported |
| SVG fixed reactive setpoint | `0x110C` | — (`unsupported_by_mask`, not requested) | — (`unsupported_by_mask`, not requested) | declared unsupported (bit 12 clear) |
| Energy storage mode | `0x1110` | `[0]` → 0 self-consumption/self-use | identical | declared supported |
| Timed control enable | `0x1112` | `[0]` → disabled | identical | declared supported |
| Passive timeout | `0x1184` | `[0]` → 0 s (timeout disabled) | identical | declared supported |
| Passive timeout action | `0x1185` | `[0]` → force standby | identical | declared supported |
| Passive desired grid power `Gdes` | `0x1187` | `[0, 0]` → 0 W | identical | declared supported |
| Passive battery minimum `Blo` | `0x1189` | `[0, 0]` → 0 W | identical | declared supported |
| Passive battery maximum `Bup` | `0x118B` | `[0, 0]` → 0 W | identical | declared supported |

Direct comparison conclusion: despite different local firmware/protocol
generations (`V120005`/`01.36` ARI vs `V112351`/`01.08` Labor), every reviewed
external-control capability bit and register value in this block is **identical**
on both devices. Both support the Remote1 control registers and the Passive
Manual block (`0x1184–0x118C`); both declare the SVG fixed reactive setpoint
unsupported; both are currently in self-use mode with remote control flags
inactive, default limits and passive setpoints all zero, timeout disabled and
timeout action at the documented default `force_standby`. The 2021-only
legacy/scheduler addresses `0x118D–0x11A9` are also mask-supported on both
(within offsets 0–41), but were **not requested** because their V1.22 removal
and conflicting 2021 definitions remain unresolved and require separate
authorization. These readbacks establish availability and neutral current
settings, not dynamic control behavior, sign correctness under load, timeout
fallback behavior or firmware-specific control-loop equivalence.

## V1.41/V1.43 scheduling-block update (2026-12-17)

Newer manufacturer protocol revisions V1.41 (2025-08) and V1.43 (2026-07)
describe a ten-register **Passive Mode Scheduling Parameter** block at
`0x1187/10` (five high-word-first signed I32 W fields): the existing
`Gdes`/`Blo`/`Bup` at `0x1187/0x1189/0x118B`, plus `0x118D` *Allowed feed-in
power* and `0x118F` *Allowed grid import power*. V1.41/V1.43 state FC `0x10`
for writes and change the Passive timeout action enum to `0` Standby / `1`
Hold last state (older V1.22/2021 text described action `1` as restore previous
mode). The new fields' labels/sign scope conflict with the 2021 `Gdzup`/`Gdzlo`
descriptions and community upper/lower-bound usage; `V1.36` and
V120005/01.36-specific applicability were not obtained. ARI's fresh Remote3
mask declares `0x118D–0x1190` supported, but their values were not acquired
because the production allowlist covers `0x1187/6` only. Details, fresh
snapshot, 100 W candidate and bench evidence are in
[ari-v141-100w-commissioning-preparation](ari-v141-100w-commissioning-preparation.md)
and [phase6-100w-operator-commissioning-sheet](phase6-100w-operator-commissioning-sheet.md).

## Extended-field physical readback (2026-12-17)

With operator-authorized read-only allowlist deployment, the existing ARI
communication owner acquired the complete `0x1187/10` block and individual
`0x118D/2` and `0x118F/2` reads through the authenticated gateway: all returned
raw `0x0000` words, signed I32 `0 W` (block/field timestamps 07:08:26–28Z,
snapshot `53f09f0a-0c38-4a8a-9c83-07a6516a40f5`). This replaces capability-mask
inference with actual physical values; see
[phase7-extended-acquisition-and-sofar-modbus-review](phase7-extended-acquisition-and-sofar-modbus-review.md).

## Explicit extended ten-word control path (2026-12-18)

A separate opt-in `passive_schedule_extended` physical command scope now
implements exact ten-word `0x1187/10` FC16 writes/readbacks and restoration
alongside the unchanged default six-word `0x1187/6` path; the 0x118D/0x118F
sign/scope conflict remains explicitly unresolved and warned. See
[ac-regulation-ui-and-extended-passive-controls](ac-regulation-ui-and-extended-passive-controls.md).
No physical write was performed by that implementation.

## §9.27 static firmware verification — V120005 and V112351 (2026-12-22)

Read-only static analysis of the official V120005 (2025-04-14; the 2026-05-07
BDU package has identical ARM/DM/DS hashes) and V112351 Austria binaries
(`ARM 71a34724…/b35c119b…`, `DM 0dc709d1…/4fb592ba…`,
`DS 470987de…/edc9b261…`) resolves several previously masked/documentation-only
questions. Addresses below are ARM raw file offsets (`runtime = offset +
0x8000`) or C28x word addresses (base `0x86000`). Evidence labels:
**STAT-READ/WRITE/CONS** = static path/consumer found; **ABSENT** = no handler
or consumer found in the inspected write dispatcher/control paths; **UNRES** =
physical effect/complete downstream consumption unproven; **no physical
commissioning is claimed**.

### Passive block `0x1180–0x11BF`

| Item | V120005 (2025-04-14) | V112351 | Classification |
|---|---|---|---|
| Readback builder | `0x28cec`; 0x80-byte buffer zeroed, fills only `0x1180–0x118C` (13 words) | `0x2828e`; same 13-word fill with different RAM bases | **STAT-READ**; `0x118D–0x11BF` are **ABSENT** stored fields and return zero-buffer residue |
| `0x1184/2` timeout/action | Handler `0x234e4`/body `0x23540`; action ≤1; persists NVM `0xB64/0x2B64`; timeout/action RAM `0x4001938+8/+A` | Handler `0x21fb0`; same validation/persistence; RAM `0x20017000+8/+A` | **STAT-WRITE**; mode 3/previous-mode restoration logic **STAT-CONS**, physical timeout semantics **UNRES** |
| `0x1187/6` Gdes/Blo/Bup | Same handler; requires stored mode byte `0x2000105F == 3` (else exception 1); parses high-word-first I32; no range or `Blo≤Bup` check; writes RAM record `0x4000C88` fields `+8/+4/+0`, zeros `+0xC/+0x10`, runtime copy `0x4000C74`; sends B2/00 frame | Handler `0x21fb0`; same starts/mode-3 gate; RAM record `0x2000BCBC`, runtime `0x2000BCA8` | **STAT-WRITE**; **RAM-only/volatile** (no NVM write observed for Gdes/Blo/Bup); forwarded to DS. **No firmware validation** |
| `0x1189/4` Blo/Bup | Same handler accepts overlapping start `0x1189/4`; sets Gdes=0 and updates Blo/Bup; `0x118B` is not a separate start | Same | **STAT-WRITE**; distinct accepted path, forwards same B2/00 schedule |
| `0x118D`, `0x118F`, `0x1191–0x11A9` | No readback fill, no write handler, no dispatcher target | Same | **ABSENT** in both images. Remote3 mask declaring `0x1180–0x11A9` is a bitmask capability, **not** proof of implemented handlers; generic V1.41/V1.43 ten-word definitions do not establish V120005/V112351 implementation. `0x11A9` has no runtime consumer |
| Mode 3 timeout handler | `0x2730C`; timeout/action checked; action 1 restores previous mode from `0x20001054+0x24`; action 0 clears record; watchdog manager `0x27710` arms only mode 3 + nonzero expired timeout | `0x26968`; same role | **STAT-CONS**; exact seconds/tick and full physical fallback **UNRES**; stored timeout 0/0 in reviewed experiments is disabled |
| Mode write `0x1110/1` | `0x22A98` accepts ≤8, helper `0xE7F8` 0–7; persists mode `0xB04/0x2B04` | `0x21570` rejects >6 (stricter) | **STAT-WRITE**; differs between builds |

**P4/P5, peak-shaving and ARM→DS paths:** V120 B2/00 builder `0x37A54`
(V112 `0x37A90`) serialises five 32-bit fields `[Bup, Blo, Gdes, P4, P5]`
from runtime record `0x4000C74`/`0x2000BCA8`. DS parser `0x8C5E8`/`0x8DC73`
stores P4/P5 at `0x3C6@06/@08`; DS regulation `0x87BA5`/`0x88507` reads them
in hysteresis/target branches (**STAT-CONS**). They are **not** `0x118D/F`
Gdzup/Gdzlo; no `"Gdz"` strings exist in either ARM image, and Passive
`0x1187/6` writes zeros into P4/P5. Other ARM control handlers populate the
same runtime frame/P4/P5 paths, including peak-shaving `0x1130/4`
(`0x23744`/`0x221C4`), `0x113A/2` (`0x4E81C`, V120 only), `0x1144/3`
(`0x4EA7C`/`0x4ACD4`) and `0x1146/1` (`0x1FB28`/`0x1E724`). These are static
write/frame paths; their exact hardware effect is **UNRES** and none is
connected to `0x118D/F`.

**Scheduler/TOU distinction:** the 2021 Passive scheduler `0x1191–0x11A9`
(including `0x11A9` management mode) is **ABSENT** on both builds. The ARM
images do implement and consume separate TOU/timed rule handlers `0x1111`
(width 1 or 15; four-slot table, NVM `0xD00/0x2D00`; V120 `0x24298` / V112
`0x22C54`) and `0x1120` (width 1 or 16; separate table; V120 `0x23FC8` / V112
`0x22A2C`); mode 1/2 handlers evaluate those tables and write the runtime
B2 target record (**STAT-WRITE/CONS**). V120's `"Scheduled"` string at
`0x6BA18` belongs to the EV Charger menu context, not a Passive scheduler;
V112 has no `"Scheduled"` string. No DM/DS strings or consumers for
`Scheduled`, `Time-of-use`, `Passive`, `TOU`, `Gdz` or `Peak Shaving` were
found.

### Remote block `0x1105–0x110B` and SVG flags

* **Write/read path:** V120 ARM `0x238FC` / V112 `0x22370` accepts contiguous
  starts in `0x1105…0x110B`, width 1…7, snapshots the seven-word record
  `0x20017B58+0xA…+0x16` (`0x04002FD0+0xA…+0x16` V112), forwards it to DM via
  proto-2 `0x80/sub2`, and on handshake failure restores the prior words and
  returns exception 4. No ARM bitmask/range validation and no NVM write were
  found. **STAT-WRITE**, physical effects **UNRES**.
* **DM consumption:** V120 DM handler `0x8FF66` / V112 `0x8F571` parses the
  seven words (flags, export %, import %, reactive, PF, active rate, reactive
  response; scales `0.001/0.001/0.001/0.01/0.1/0.001`) and consumes **flag
  bits 0, 1 and 2 only** through helpers `0x92463`/`0x87770` (V112
  `0x91CF4`/`0x87793`), writing RAM page `0x253@00/02/3C` and `0x24E@17`
  (V112 `0x35B@00/02/3C`, `0x356@17`) plus shadow fields. **Bits 3, 4, 5
  and 8 are not referenced in this inspected DM path**: they are accepted and
  forwarded by ARM but are not consumed there. Complete hidden-consumer search
  beyond the inspected handlers is not exhaustive, and downstream physical
  effect is **UNRES**.
* **SVG bits:** V1.22 documents `0x1105` bits 3/4/5 and 8 as SVG enable/SVG
  reactive mode/SVG PF compensation/night operation; however the inspected
  V120005/V112351 implementation has **no SVG handler/consumer for bits
  3/4/5/8** in this path, and `0x110C` SVG fixed reactive power is
  mask-declared unsupported on both devices (Remote1 mask supports only
  `0x1100–0x110B` and selected other offsets). Therefore SVG modes are
  **excluded from supported control**: no accepted/consumed SVG bit path was
  found in inspected firmware, generic G3 documentation does not prove HYD
  V120005/V112351 support, zero-PV/battery/grid interaction and grid-code
  restrictions are unproven, and bits 3+ must **never** be physically written.
  Writing/reading those bits is not evidence of support; use bits 0–2 only in
  the existing reviewed `0x1105/5` command.
* **Other static handlers/negative findings:** `0x1104/1` handler
  V120 `0x23D1C`/V112 `0x22778` writes `0xAA`/`0x55` into the shared remote
  record and persists it; exact downstream status consumer **UNRES**.
  `0x1038` physical exception 4 is statically consistent with a downstream
  `0x82` frame/handshake retry failure (`0x24534 → 0x43DC0 → 0xD184 →
  0x37BC4`, up to 3 retries; V112 `0x22EF8`), not a missing handler.
  `0x1023/2` handler V120 `0x21C44`/V112 `0x207BC` requires width 2 and first
  word ≤2 and persists two words; direct DS physical role **UNRES**.
  `0x1069` bias and `0x106A/2` purchase handlers exist; ARM periodic proto-2
  `0x20` builder `0x2966C` sends bias/purchase/meter fields to DM.

### Summary classification for Passive/SVG questions

| Question | Answer |
|---|---|
| Are P4/P5 Gdzup/Gdzlo? | **No evidence**; P4/P5 are DS regulation payload fields populated by other ARM control handlers (e.g. peak-shaving) and consumed by DS `87BA5/88507`; `0x118D/F` have no handler and no `Gdz` strings exist. |
| Which Passive writes are manufacturer-supported in these builds? | Only `0x1184/2`, `0x1187/6`, `0x1189/4` (mode 3 required for schedule writes). No handler for `0x118D/F`, scheduler `0x1191–0x11A9` or any other extended register. |
| Is scheduler `0x1191–0x11A9` implemented/consumed? | **Absent** in both V120/V112 ARM/DM/DS inspected paths; no readback fill beyond `0x118C`, no runtime consumer for `0x11A9`; `Scheduled` string is EV-charger menu context. |
| Is `0x1189/4` distinct from `0x1187/6`? | Yes: accepted overlapping Blo/Bup write that forces Gdes=0; `0x1187/6` writes all three and is the reviewed block. |
| Are Passive schedule writes persistent? | Gdes/Blo/Bup are **RAM-only** in static handlers (no NVM write observed); timeout/action and mode are persisted. Public write-endurance cautions still favor change-only writes. |
| Does `0x11A9` have runtime authority? | No consumer found; **absent** scheduler mode authority in these builds. |
| SVG bits 3–4 (and 5/8)? | ARM accepts/forwards flags without validation; inspected DM path consumes only bits 0–2; bits 3/4/5/8 not consumed; `0x110C` mask-unsupported; **not supported/confirmed**, never write. |
