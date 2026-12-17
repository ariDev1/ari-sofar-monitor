# ARI V1.41/V1.43 Passive scheduling and 100 W charging commissioning preparation

Status: 2026-12-17. Branch `research/external-energy-management`. Phase 6
remains physically disabled. **No physical Modbus write, Passive Mode
activation, inverter configuration change, production service/config/database
mutation, Omarchy change or Labor change was performed.** Production monitoring
was left running unchanged; evidence was read from its existing persisted
read-only acquisition, and the candidate sequence was run only on the existing
PTY virtual RTU bench.

Concise operator sheet:
[phase6-100w-operator-commissioning-sheet](phase6-100w-operator-commissioning-sheet.md).

## 1. Protocol evidence update

| Source | Findings | Limits |
|---|---|---|
| SOFAR `Sofar Inverter MODBUS en V1.41` (Issue V1.41, 2025-08; 43 pages, Scribd document 1011891490) | Section 5.12 **Passive Mode Scheduling Parameter**: one 10-register block at `0x1187`, five high-word-first signed `I32` W fields: `0x1187` Desired grid power `Gdes` (+ import / − export), `0x1189` Min battery charge/discharge power `Blo` (+ charge / − discharge), `0x118B` Max battery charge/discharge power `Bup` (+ charge / − discharge), `0x118D` Allowed feed-in power, `0x118F` Allowed grid import power. Function code list allows writes with `0x10` only; `RW` supports `0x03` and `0x10`. Section 5.11 timeout action: `0x0000` Standby, `0x0001` Hold last state. | Generic Modbus-G3 document, not V120005/01.36-specific. No fixed write-length/grouping table for the new 10-word block, no activation/restoration order, watchdog reset-frame definition or persistence/endurance statement. Does not use the V1.22 "volatile" wording. |
| Forum thread 266533 (2026-12; attached `Sofar_Inverter_MODBUS_EN V1.43 (1).pdf`, `SOFAR_Modbus_Protocol_English_G3_V1.29(only 3PH) 4.xlsx`, 2023 Modbus User Guide) | V1.43 (2026-07) retains the same section 5.12 ten-register block and section 5.11 action values (`Standby` / `Hold last state`). Forum users report writing the older six-word `0x1187` block in Passive mode; one reports a power-loss test suggesting the setpoints are RAM/volatile, and SOFAR support supplied a register extract marked `RW` with "volatile" but gave no component/endurance details. Older 2023 User Guide still lists only `0x1187~0x118C` write length 6 and `0x1189~0x118C` write length 4. | Community/forum evidence, not V120005/01.36 manufacturer validation; the V1.43 attachment is a 2026 generic protocol revision newer than the inverter firmware. |
| `davidrapan/ha-solarman` issue #1220 (GitHub, Nov-Dec 2026) | Confirms against the V1.17 protocol that partial/single writes to `0x1187` fail and that one six-register FC16 write at `0x1187` is accepted by the inverter; `0x1110` single-register writes succeeded. | Third-party field report on another model (ESI 6K-S1), not V120005/01.36 and not the 10-register block. |
| 2021-10-14 PDF (already cited in [passive-mode-registers](passive-mode-registers.md)) | Earlier only source for `0x118D`/`0x118F` and `0x1191–0x11A9` scheduler definitions. V1.41/V1.43 confirm the five manual/scheduling fields but give the new labels and the same generic scope text; the earlier `Gdzup`/`Gdzlo` names and community GbbOptimizer usage imply opposite upper/lower-bound sign conventions. | Conflicts remain unresolved; do not choose a sign convention physically from documentation alone. |

**V1.36 protocol document:** not publicly located or obtained during this
investigation. The closest official manufacturer sources are V1.41 and the
forum-attached V1.43; neither confirms `V120005 / 01.36` applicability or the
new 10-register write grouping/order.

### Additional fields beyond the existing six registers

| Address | Width | New field | V1.41/V1.43 scope | Status |
|---|---:|---|---|---|
| `0x118D–0x118E` | 2 | Allowed feed-in power | I32 W, `+ = Grid import, - = Grid export` | New in V1.41/V1.43 10-word block; conflicts with 2021 `Gdzup` description/community upper-bound usage |
| `0x118F–0x1190` | 2 | Allowed grid import power | I32 W, `+ = Grid import, - = Grid export` | New in V1.41/V1.43 10-word block; conflicts with 2021 `Gdzlo` description/community lower-bound usage |

The existing six registers remain `0x1187/2` `Gdes`, `0x1189/2` `Blo`,
`0x118B/2` `Bup`. The 2001/2021 legacy scheduler fields `0x1191–0x11A9` are
not part of the V1.41/V1.43 section 5.12 block and remain excluded.

## 2. ARI capability and fresh read-only snapshot

Fresh snapshot captured `2026-12-17T06:48:10.950120Z` from the existing
production read-only SQLite evidence path (existing single-owner acquisition;
no second master, no config edit, no service restart). Private raw evidence is
outside Git at `.private-evidence/phase6/ari-control-snapshot-20261217T064810Z.json`
and readiness at `.private-evidence/phase6/ari-control-readiness-20261217T064810Z.json`.
Sanitized control snapshot integrity SHA-256 remains
`a7e65b970d4d3b3360f648405a81435b61c3ad8361765808765a0e6f484b824b`
(same mode/timeout/six-word setpoint values as Phase 6).

| Item | Fresh sanitized ARI value | Raw words / time (UTC) |
|---|---|---|
| Identity / transport | `inverter_home` / `V120005` / protocol `01.36`, remote RTU gateway; latest cycle `cf0bffee…` success | cycle 06:48:09.781–06:48:10.141 |
| Operating state `0x0404` | `2` grid-connected | `[2]` 06:48:10.139 |
| Energy storage mode `0x1110` | `0` self-use | `[0]` 06:48:09.279 |
| Passive timeout/action `0x1184/2` | `0 s` / `0` standby | `[0,0]` 06:48:04.212 |
| Gdes/Blo/Bup `0x1187/6` | `0 / 0 / 0 W` | `[0,0,0,0,0,0]` 06:48:05.218 |
| Remote3 mask `0x1180/4` | `0x000003FFFFFFFFFF`, self-bits valid; supports offsets 0–41 (`0x1180–0x11A9`), therefore declares `0x118D–0x1190` supported | `[0,1023,65535,65535]` 06:47:38.257 |
| Remote1 mask `0x1100/4` | `0x000FFFFFFFFF0FFF`, self-bits valid | `[15,65535,65535,4095]` 06:47:33.176 |
| Battery voltage `0x0604` | `401.1 V` | `[4011]` 06:48:10.077 |
| Battery current `0x0605` | `+0.35 A` (protocol sign preserved; unvalidated) | `[35]` 06:48:10.077 |
| Battery power `0x0606` | `+140 W` (protocol + charging; unvalidated) | `[14]` 06:48:10.077 |
| Battery temperature `0x0607` | `6 °C` | `[6]` 06:48:10.077 |
| Battery SOC / SOH `0x0608/9` | `46 %` / `100 %` | `[46]` / `[100]` 06:48:10.077 |
| Pack current limits `0x0644/2` | `2.66 A` charge / `13.33 A` discharge (authority unverified) | `[266,1333]` 06:48:08.206 |
| Configured limits `0x104B/2` | `35.0 A` charge / `35.0 A` discharge (inverter-held config, not BMS permission) | `[3500,3500]` static 06:37:21 |
| BMS realtime `0x900E/8` | capacity 53 %, total voltage 53.6 V, current 0.0 A, cell avg temp 6.0 °C, SOC 54 %, SOH 100 %, protection words `0/0` (unresolved semantics) | `[53,536,0,60,54,100,0,0]` 06:48:00.168 |
| BMS alarms `0x9016/2` | raw `0x10000000`; bit 28 set (meaning unresolved) | `[4096,0]` 06:48:01.225 |
| Supported fault words `0x0405/12` + `0x0432/12` | all 24 supported words zero; `0x0411–0x0416` mask-unsupported (6 of 30); V1.22 map applicability unverified | `[0]*12` each; 06:48:06.290 / 06:48:07.231 |
| Fault mask `0x0400/4` | `0x3FFFFFC10581FFFF`, self-bits valid | `[16383,65473,1409,65535]` 06:47:18.185 |
| PCC active power total / phases | `0 W` total (`0/0/0 W`) as normalized measurement | 06:48:09.950 |
| Inverter AC active power total | `100 W` | `[10]` 06:48:09.950 |
| PV1 / PV2 power | `210 W` / `0 W` | `[21]` / `[0]` 06:48:10.012 |
| Readiness | `BLOCKED_BY_BMS`; blockers unchanged (BMS permissions/limits authority, BMS alarm semantics, incomplete fault coverage, control ownership, watchdog, restoration) | readiness 06:48:10.888 |

### Support determination for the four new fields

* **Capability evidence:** fresh Remote3 mask `0x000003FFFFFFFFFF` has offsets
  13–16 set, covering all four new registers `0x118D–0x1190` (and the six-word
  block already acquired). The mask declares the fields supported by ARI.
* **Restricted read-only acquisition through the existing owner:** the existing
  production owner acquired the fresh Remote3 mask and base `0x1187/6` block
  shown above. **Values of `0x118D–0x1190` were not directly acquired:** the
  production read-only gateway allowlist intentionally contains only
  `0x1187/6`, and the production acquisition schedule has no reviewed interval
  for `0x118D/4`. Extending the allowlist/schedule would require touching
  production config/Omarchy and restarting services, which was not done and
  must not be bypassed. Therefore support is confirmed by capability mask;
  the current values of the four new registers remain **unread/unknown**, not
  assumed zero.

## 3. Proposed 100 W charging current

Using the fresh measured battery-interface voltage `U = 401.1 V`:

`I = P / U = 100 W / 401.1 V = 0.24931 A ≈ 249 mA`.

At the battery current telemetry scale `0.01 A` (`0x0605`), the nearest raw
increment is `0.25 A` (`25` counts), corresponding to `0.25 A × 401.1 V =
100.3 W`. The passive command target is in W, not A: it requests `+100 W`
battery charging; implied current varies with measured voltage (`400 V` →
`0.250 A`, `404 V` → `0.248 A`, `420 V` → `0.238 A`).

## 4. Exact firmware-appropriate candidate command sequence

This is a **candidate only** because V1.36/V120005 applicability and the new
block's atomic write/sign/order/watchdog semantics are not manufacturer-confirmed.
V1.41/V1.43 only document FC `0x10` for writes; FC06 is not used.

Candidate target schedule (10 words at `0x1187/10`):

| Field | Register | Value | Encoded words |
|---|---:|---:|---|
| Gdes | `0x1187/2` | `0 W` (net grid target 0) | `0000 0000` |
| Blo | `0x1189/2` | `+100 W` (charging) | `0000 0064` |
| Bup | `0x118B/2` | `+100 W` (charging; equal bounds force 100 W) | `0000 0064` |
| Allowed feed-in power | `0x118D/2` | `−500 W` (V1.41 literal negative=export bound) | `FFFF FE0C` |
| Allowed grid import power | `0x118F/2` | `+500 W` (V1.41 literal positive=import bound) | `0000 01F4` |

Ten words: `[0, 0, 0, 100, 0, 100, 65535, 65036, 0, 500]`.
**Blocked ambiguity:** the 2021 `Gdzup`/`Gdzlo` descriptions and community
GbbOptimizer 5-parameter usage suggest `0x118D` may instead be the positive
upper/grid-import bound and `0x118F` the negative lower/export bound. The bench
run demonstrates encoding/framing/freshness only; physical execution must wait
for manufacturer clarification of these two fields.

Candidate sequence (logical times; conservative timeout `30 s`, action `0`
Standby; active hold `35 s`):

| Time | Step | Operation | Exact request (hex, CRC included) | Expected readback |
|---:|---|---|---|---|
| 0 s | Activation watchdog | FC16 `0x1184/2` = `[30, 0]` | `01 10 11 84 00 02 04 00 1E 00 00 5A 6A` | `[30,0]` |
| 10 s | Target scheduling | FC16 `0x1187/10` = target words | `01 10 11 87 00 0A 14 00 00 00 00 00 00 00 64 00 00 00 64 FF FF FE 0C 00 00 01 F4 D1 73` | exact 10 words |
| 20 s | Activation mode | FC16 `0x1110/1` = `[3]` Passive | `01 10 11 10 00 01 02 00 03 E5 C0` | `[3]` |
| 25–40 s | Observation/refresh reads | FC03 `0x1187/10` every 5 s | `01 03 11 87 00 0A` (+ CRC) | target words |
| 45 s | Watchdog refresh | FC16 `0x1187/10` unchanged target (35 s after previous same-value write, respecting 30 s duplicate suppression) | same as 10 s request | exact 10 words |
| 50 s | Observation/refresh read | FC03 `0x1187/10` | `01 03 11 87 00 0A` (+ CRC) | target words |
| 55 s | Restoration 1 | FC16 `0x1184/2` = `[0, 0]` original timeout/action | `01 10 11 84 00 02 04 00 00 00 00 3A 6C` | `[0,0]` |
| 65 s | Restoration 2 | FC16 `0x1187/10` = captured original 10 words (snapshot has only six words = zeros; must pre-read `0x118D/0x1190` before physical use) | `01 10 11 87 00 0A 14 00…00 81 56` (all 20 data bytes zero in bench baseline) | exact original 10 words |
| 75 s | Restoration 3 | FC16 `0x1110/1` = `[0]` self-use | `01 10 11 10 00 01 02 00 00 A5 C1` | `[0]` |
| 77–79 s | Final verification | FC03 `0x1110/1`, `0x1184/2`, `0x1187/10` | FC03 | `[0]`, `[0,0]`, original 10 words |

Written commands total 7 (activation 3 + refresh 1 + restoration 3). The
schedule respects existing conservative limits: min 5 s per target, max
6 commands/minute (maximum 5 in any rolling minute here) and the 30 s duplicate
suppression window (refresh at +35 s). The write-refresh interval is itself a
candidate because the V1.41/V1.43 timeout reset frame is undocumented; if only
writes reset the watchdog, the 45 s refresh is required and must stay within
the operator-approved session limit.

## 5. Virtual RTU bench result

Executed once through the existing isolated PTY bench
(`VirtualSerialBench` + guarded `ModbusRtuTransport`, loopback PTY only;
`execution_classification = virtual_serial_bench`, `physical_transmission =
false`, `physical_inverter_connected = false`), wall-clock schedule above.
Raw private evidence: `.private-evidence/phase6/ari-100w-v141-bench-20261217T065056Z.json`.

* 7 FC16 writes and 10 FC03 reads; every request/response CRC valid and
  raw-framed over the PTY; observed host spacing ≥1000 ms (never below 20 ms).
* Every write accepted and read back exactly; synthetic bank reached mode 3,
  timeout 30/action 0, target `Gdes 0 / Blo 100 / Bup 100 / feed-in −500 /
  import +500`; synthetic toy feedback `battery_power_w = +100 W`.
* Restoration readbacks returned `mode 0`, timeout/action `0/0`, target
  schedule `[0]*10`; final configuration equals initial in all eight fields.
  No emulated watchdog event fired on the normal path; a separate test proves
  the synthetic slave refreshes on the 10-word write and emits a labelled
  `standby_emulated` event after 30 s without refresh.
* No physical inverter, production gateway, production service, Omarchy or
  Labor was contacted for writes or modified. The synthetic bench result proves
  framing/encoding/readback/restoration logic only, not SOFAR physical behavior.

Automated coverage added to `tests/test_command_phase6.py`: codec/bank support
for the 10-word block and two synthetic PTY tests (full sequence + refresh and
emulated standby); existing Phase 6 physical policy remains preparation-only
and still rejects unreviewed physical targets.

## 6. Outstanding blockers to physical execution

**Confirmed physical faults:** none confirmed by the fresh snapshot. All 24
mask-supported fault words are zero, operating state is grid-connected `2`,
and no documented active fault is decoded. However `fault_status_unknown`
remains because 6/30 V1.22 map words are mask-unsupported and V1.22 map
applicability to `V120005/01.36` is unconfirmed; BMS alarm `0x9016` bit 28 is
persistently set with unresolved meaning and BMS protection raw zeros have
unresolved bit definitions. Therefore "no confirmed fault" is **not** proof
of fault-free.

**Missing documentation (requires SOFAR/operator resolution):**

1. Official `V1.36` protocol specification for `V120005/01.36`; applicability
   of V1.41/V1.43 to this firmware.
2. Confirmation whether `V120005/01.36` implements the 10-word block as one
   FC16 write from `0x1187` length 10, or only the older 6-word block plus
   separate writes; activation and restoration ordering.
3. Meanings/order/signs of `0x118D` Allowed feed-in power and `0x118F` Allowed
   grid import power (V1.41 labels/scope conflict with 2021 `Gdzup`/`Gdzlo` and
   community upper/lower-bound use).
4. Passive watchdog reset frames, minimum/refresh cadence, and physical
   behavior of action `0` Standby vs action `1` Hold last state (V1.41/V1.43
   changed action `1` from the older "restore previous mode" description).
5. Register persistence/write endurance for the 10-word block (newer documents
   omit V1.22 "volatile"; forum power-loss test is community-only).
6. Authoritative BMS charge/discharge permission/limit registers or approved
   operating envelope; meanings of BMS protection/alarm bits including
   `0x9016` bit 28; V1.22 fault-map applicability and mask semantics; whether
   Passive mode retains Unbalanced Support `0x1038=1`.
7. Independent electrical response/sign validation (Emonio P3 procedure
   still pending) and manufacturer-approved restoration verification.

**Software/readiness restrictions (do not bypass):**

1. `PHASE6_PHYSICAL_EXECUTION_AVAILABLE = False`; physical gateway execution
   is disabled and authorizations are preparation-only.
2. `PhysicalCommandPolicy`/readback/snapshot/restoration cover only the
   reviewed six-word `0x1187/6` group, not `0x1187/10` or `0x118D–0x1190`;
   physical snapshot hash covers only mode/timeout/six-word setpoints.
3. Production read-only gateway allowlist contains `0x1187/6` only; no
   `0x118D/4` interval exists, so original extended values are not captured.
4. No physical write endpoint/credential deployed; single-owner coordination
   is offline-tested only and exclusive control ownership is not established.
5. Readiness is `BLOCKED_BY_BMS` with BMS permission/limits, BMS alarm/fault
   semantics, ownership, watchdog and restoration blockers; operator
   authorization, approved envelope and independent shutdown are absent.
6. Existing `control/registers.py` and Phase 6 physical/bench policy still
   reject `0x1187/10` and `0x118D–0x1190`; only the synthetic PTY bench bank
   and tests were minimally extended for this investigation.

**Conclusion:** ARI's capability mask declares the four new fields supported,
and the 100 W candidate is encoded and successfully exercised on the isolated
virtual RTU bench, but physical execution remains **NOT READY** pending the
documentation, BMS/fault, watchdog/restoration, measurement, operator and
separately authorized software-deployment blockers above.
