# Phase 7 — physical extended-register acquisition, sofar-modbus review, manual LCD commissioning and BMS interpretation

Status: 2026-12-17. Branch `research/external-energy-management` from
`f666fb1`. **No physical Modbus write, Passive Mode activation, inverter
configuration change, virtual-bench extension or Labor change was performed.**
The authorized read-only gateway allowlist and ARI diagnostics schedule were
updated for FC03 acquisition and production monitoring was restarted in a
controlled way with private backups; fresh ARI cycles continue successfully.
No new workspace was created.

Concise manual experiment sheet:
[phase7-manual-lcd-commissioning-plan](phase7-manual-lcd-commissioning-plan.md).

## A. Actual extended-register physical readbacks

### Deployment and ownership

Existing single-owner production acquisition path used throughout:

* Omarchy gateway allowlist changed only for `inverter_1`: `0x1187` quantity
  `6` → `10` (one exact reviewed interval covering `0x1187/10` and its
  sub-reads `0x118D/2`, `0x118F/2`). No write endpoint, credential or other
  interval added; allowlist count remains 28. Gateway configuration was
  validated with `--check`, backed up privately, replaced atomically and the
  gateway service restarted; authenticated status returned `reachable`, not
  quarantined, no failure category.
* Local production configuration changed only in the ARI section:
  `diagnostics_catalogue` `candidate8` → new additive read-only
  `registers/sofar_g3_aux_122_candidate9.toml` (`0.8.0-candidate9`). Labor
  remains on `candidate8`. Candidate9 adds only two definitions
  (`passive_allowed_feed_in` at `0x118D/2`, `passive_allowed_grid_import` at
  `0x118F/2`) and the reviewed `passive_scheduling` plan (10 s cadence,
  mask-gated by `0x1180`, blocks `0x1187/10`, `0x118D/2`, `0x118F/2`).
* Private backups: `.private-evidence/phase7-acquisition/` (local config,
  acquisition-state, gateway config before/after diff). Monitor/gateway were
  restarted in sequence; tunnel stayed active; fresh ARI cycles are `success`
  with 0 failures. No production database schema migration.

### Physical FC03 results (existing owner worker, raw words preserved)

Completed snapshot `53f09f0a-0c38-4a8a-9c83-07a6516a40f5`, kind
`diagnostics_passive_scheduling`, `0.8.0-candidate9`, completed
`2026-12-17T07:08:28.768254Z`. Private raw evidence:
`.private-evidence/phase7-acquisition/ari-extended-acquisition-20261217T070836Z.json`.

| Request | Raw hexadecimal words | Signed I32 interpretation | Block / timestamp UTC | Outcome / latency |
|---|---|---|---|---:|
| `0x1187/10` complete scheduling block | `0x0000 0x0000 0x0000 0x0000 0x0000 0x0000 0x0000 0x0000 0x0000 0x0000` | Gdes `0 W`; Blo `0 W`; Bup `0 W`; Allowed feed-in `0 W`; Allowed grid import `0 W` | `passive_scheduling_block` 42365 / 07:08:26.840188 | success / success / success; 75.7 ms |
| `0x118D/2` Allowed feed-in power | `0x0000 0x0000` | `0 W` (high-word-first signed I32) | `passive_allowed_feed_in` 42367 / 07:08:27.766376 | success / success / success; 59.9 ms |
| `0x118F/2` Allowed grid import power | `0x0000 0x0000` | `0 W` (high-word-first signed I32) | `passive_allowed_grid_import` 42369 / 07:08:28.757404 | success / success / success; 61.1 ms |

All three intervals also returned identical zero words in repeated 10 s
acquisitions after deployment (e.g. 07:07:17–07:07:32Z and 07:08:26–28Z):
actual physical values are **0 W** for both new fields and all five fields of
the 10-register block. This is direct physical evidence, not capability-mask
inference. The `0x118D`/`0x118F` sign/ordering conflict still exists in the
documentation, but both signs decode to `0` at the current value.

Fresh surrounding physical snapshot at `2026-12-17T07:08:35Z`: mode `0`
self-use; timeout/action `0 s`/`0`; operating state `2` grid-connected;
battery `399.0 V` raw `[3990]`, `+0.23 A` raw `[23]`, `+90 W` raw `[9]`
charging, `6 °C`, SOC `46 %`, SOH `100 %`; pack limits `0x0644/2` raw
`[266,1333]` = `2.66 A` charge / `13.33 A` discharge; configured limits
`0x104B/2` raw `[3500,3500]` = `35/35 A`; BMS alarms `0x9016/2` raw
`[4096,0]` bit 28 set; protection raw `0/0`; 24/24 mask-supported fault words
zero; Remote3 mask `0x000003FFFFFFFFFF`; readiness remains `BLOCKED_BY_BMS`.

## B. sofar-modbus v0.34.0 implementation review

Inspected the published wheel without installing it into the project venv and
without allowing it to communicate with any inverter:
`sofar_modbus-0.34.0-py3-none-any.whl`, SHA-256
`0930c124f327b4f4c2d9d9b20819ec0e1885e67a7df207a057a1de0dd9fffc5f`
(`sofar_modbus/settings.py`, `enums.py`, `device.py`, `variants.py`,
`masks.py`, `__init__.py`, `METADATA`).

| Topic | Actual implementation in v0.34.0 |
|---|---|
| Passive Mode activation | `ChargerMode.async_write_mode(mode)` in `settings.py` writes single register `0x1110` with `ChargerUseMode` enum (`SELF_USE=0`, `TIMING_MODE=2`, `PASSIVE_MODE=3`, etc.); field declares `force_fc16=True`, so FC16 with quantity 1. It is a primitive write only: no activation sequence, precondition check, readback verification or orchestration is built in. The packaged README example calls `charger.async_write_mode(ChargerUseMode.PASSIVE_MODE)` then `passive.async_write_power(...)`; it does not show a timeout/refresh/restoration sequence. |
| `async_write_power` | In `PassiveMode` (`settings.py`), takes `grid_power`, `battery_min`, `battery_max` in W, encodes each as signed 2-word high-word-first integer and calls `write_registers(0x1187, [six words])`. Docstring: "The device takes the three int32 values only as one block." Limits/validation are only integer encoding in the model layer; no relation checks between min/max or against BMS. |
| Six vs ten registers | **Six registers only**: `0x1187`, `0x1189`, `0x118B`; no `0x118D`, `0x118F`, 10-word block, or 10-register/scheduling capability field exists in the package. It does not detect or branch on V1.41/V1.43 ten-register support. |
| Allowed feed-in/import conventions | No model or write method for the new `0x118D`/`0x118F` passive scheduling fields. `FeedInLimit` separately covers `0x1023/0x1024` feed-in limitation mode and ceiling (2-word block, 100 W units), not passive scheduling. |
| Timeout configuration | `PassiveMode.async_write_timeout(timeout, action)` writes two words at `0x1184` `[timeout, int(action)]`; validates `0..65535`; no minimum timeout or refresh requirement. `PassiveModeTimeoutAction` retains older naming `FORCE_STANDBY=0`, `RETURN_TO_PREVIOUS_MODE=1` (not V1.41/V1.43 "Hold last state"). |
| Command refresh | None. No keepalive, watchdog heartbeat, periodic re-write or scheduler exists in the library; the caller must implement refresh if required. |
| Restoration | No helper/sequence. Only primitive setting writes exist; returning to autonomous operation is left to the caller (e.g. write `SELF_USE=0` and/or timeout/setpoints) with no built-in restoration order or verification. |
| Model/protocol-version distinction | Distinguishes inverter type/model families via serial prefixes (`SP1`, `SP2`, `SH1`, `SM2E`, etc. → `InverterType` flags such as `HYBRID`, `X3`, `GEN`, `BAT_BTS`) and address masks (`async_detect_type`, `masks.py`); `PassiveMode.applies_to = HYBRID`. There is **no firmware/protocol-version distinction** in the passive implementation, no `V120005/01.36` branch, and no check for ten-register capability. |

Limits: this is a third-party Apache-2.0 library derived from
`homeassistant-solax-modbus`, not manufacturer validation; its six-word write
and enum naming do not settle V1.41/V1.43 ten-word write grouping, timeout
action semantics, watchdog reset rules or restoration.

## C. Manual LCD operating-mode commissioning

Investigated official `HYD 5…20KTL-3PH` Installation and User Manual V13.2
(2025-07-31) sections 7.3.4 and 7.4.2. LCD buttons are Back, Up, Down, Enter
(Enter confirms). Documented path: from the main display press Back to the
menu → **System Settings** → **4. Energy Storage Mode** → select **Passive
Mode** → Enter/OK confirm (menu layout may vary by firmware; older HYD-ES
manuals show Basic Setting → Energy Storage Mode → Passive/Set Passive Mode).

**Documented behavior without an active external controller:** the manual
states only that Passive Mode is for systems with an external energy-management
system and "the inverter's operation will be controlled by the external
controller using the Modbus RTU protocol"; it does not document autonomous
behavior, fallback, or the meaning of zero setpoints when no controller is
present. Register documentation says timeout `0` disables the Passive
communication timeout, so no configured timeout action can fire. Actual
readbacks now show timeout/action `0/0`, Gdes/Blo/Bup `0/0/0`, and new allowed
feed-in/import `0/0`. If zero fields are active literal bounds, battery power
would be bounded to zero and grid import/export bounds could be zero (pause/
standby or restricted grid behavior); if zero means unseeded/ignored, behavior
could differ. Community observations (zero Blo/Bup as battery pause; speculative
standby after minutes) are not manufacturer-confirmed. Therefore the manual
transition is a bounded observational experiment, not a predictable operating
mode.

### Specific GO/NO-GO decision

**GO — limited to a single operator-supervised manual LCD Passive Mode
transition** using the procedure in
[phase7-manual-lcd-commissioning-plan](phase7-manual-lcd-commissioning-plan.md),
**only if** all prerequisites in that sheet are confirmed (qualified operator
physically at inverter with immediate LCD restoration, independent electrical
shutdown ready, fresh baseline/extended readbacks verified, production
monitoring healthy, no new fault/alarm, bounded ≤60 s hold).

**NO-GO — for any physical Modbus write, external-controller Passive
activation, 100 W target command or automatic restoration.** Existing
`BLOCKED_BY_BMS` readiness, disabled physical execution gate, non-exclusive
command ownership, missing BMS permission/limit authority, unresolved
watchdog/restoration and documentation blockers remain unchanged and are not
bypassed.

## D. BMS readiness interpretation review

The fresh physical evidence is kept in four distinct categories:

1. **Observed charging operation:** ARI physically charges its battery while
   BMS alarm `0x9016/2` raw `[4096,0]` (bit 28) is set. Fresh snapshots show
   `+140 W` at `06:48:10Z` and `+90 W` at `07:08:35Z`; 584 of 597
   `battery1_power` readings in the preceding 10 minutes were positive
   (`0…420 W` range), while all 20 recent `bms_alarms` reads remained raw
   `[4096,0]`. Therefore bit 28 is **not** evidence of an established
   unconditional charging prohibition.
2. **Observed physical charging restriction evidence:** pack current-limit
   registers `0x0644/0x0645` read `[266,1333]` = `2.66 A` charge / `13.33 A`
   discharge; configured inverter limits `0x104B/0x104C` read
   `[3500,3500]` = `35 A / 35 A`; observed charging currents/powers remained
   below those values (e.g. `+0.23…+0.35 A`, `+90…+140 W` at snapshots);
   supported fault words are zero and BMS protection raw words `0/0`. These
   are observed/read values, not proof that the unidentified alarm bit or the
   current-limit registers have no other effect.
3. **Unknown external-control permissions:** there is still no validated BMS
   charge/discharge permission or enable register; dynamic authority,
   units/boundary and direction of `0x0644/0x0645`, and whether an external
   Passive command can override or is limited by the BMS, remain unknown.
   Observed autonomous charging does not establish permission for external
   control. `BLOCKED_BY_BMS` and all physical command interlocks remain.
4. **Missing diagnostic documentation:** meanings of `0x9014/0x9015` and
   `0x9016/0x9017` bits (especially bit 28), a validated BMS communication
   status register, authoritative permission registers, and applicability of
   the V1.22 fault map/mask semantics to `V120005/01.36` remain unpublished/
   unresolved. Bit 28 cannot be treated as confirmed clear, nor as confirmed
   unconditional charge prohibition; BMS alarm status remains `unknown`.

`sofar-modbus` v0.34.0 also does not resolve `0x9016` bit 28; its fault maps
cover the inverter fault words, not this BMS alarm word definition.

## Implementation and verification summary

* New additive only-read catalogue `registers/sofar_g3_aux_122_candidate9.toml`
  and `passive_scheduling` plan in `diagnostics.py`; candidate8/6 plans
  unchanged; existing readiness and physical command interlocks unchanged.
* Focused test added for candidate9 additivity, mask-gated acquisition of
  `0x1187/10`, `0x118D/2`, `0x118F/2`, raw-word preservation and signed I32
  decoding; existing targeted tests preserved.
* Production safety: no physical write/FC16/FC06, no Passive activation, no
  inverter/Labor configuration change, no virtual-bench changes; only the
  authorized read-only gateway interval and ARI read-only diagnostics schedule
  were deployed with backups and controlled service restarts. Fresh monitoring
  cycles remain successful and gateway status remains reachable/read-only.
