# Grid-constraint read-only probe specification

Status: **preparation only, read-only**. No register write, gateway or service
change, restart, authorization-file creation or live device access was performed
to produce this specification. It defines a bounded FC03 probe to determine
whether Feed-in Limitation and Power Factor can be controlled via Modbus in
Passive and Peak Shaving modes.

Targets:

| Device id | Model class | Firmware | Modbus protocol | Current documented transport |
|---|---|---|---|---|
| `inverter_home` (ARI) | HYD 10KTL-3PH | `V120005` | `01.36` | `remote_rtu` via authenticated gateway (`inverter_1`), FC03 reads |
| `inverter_lab` (Labor) | HYD 8KTL-3PH | `V112351` | `01.08` | `remote_rtu` gateway for reviewed control; existing FC03 read path |

Hard constraints for this probe:

* Use only the existing gateway read path (FC03). No FC06/FC16, no selector
  writes, no broadcast/scan, no new write path.
* Do not modify or restart the gateway, acquisition, EMS controller or monitor
  service. Do not edit production config, allowlists, databases or `/mnt`.
* Do not expand a gateway allowlist or add a read interval to complete this
  probe. If an address is not already readable through the existing allowed
  read path, record its outcome as not read and leave allowlist expansion for a
  separate authorization.
* Preserve raw words, timestamps, request bounds, capability-mask status and
  distinct failure outcomes (`unsupported_by_mask`, `mask_unavailable`,
  `modbus_exception`, `communication_error`, `malformed_response`). A zero
  response, mask bit, readable word or historical commissioning record is not
  proof of write acceptance or electrical effect in another mode.

Relevant existing contracts:
[passive-mode-registers](../research/passive-mode-registers.md),
[remote-power-block commissioning](../research/remote-power-block-0x1105-commissioning.md),
[feed-in limitation inventory](../research/feed-in-limitation-and-control-inventory-2026-12-18.md),
[feed-in commissioning plan](../research/feed-in-limitation-gateway-deployment-and-commissioning-plan.md),
[AC regulation UI](../research/ac-regulation-ui-and-extended-passive-controls.md),
[comprehensive control-restriction audit](../research/comprehensive-control-restriction-audit-20261223.md),
and [Labor Mode-4 physical evidence](../research/labor-mode4-physical-20261223.md).

## Evidence baseline (historical, not a fresh probe)

The following values are already documented in repository evidence. They are
context for the probe, not a claim about the live state at probe time:

| Item | `inverter_home` | `inverter_lab` | Evidence / caveat |
|---|---|---|---|
| `0x1023` feed-in mode | raw `[0]` (disabled) | raw `[0]` (disabled) | Read-verified both; latest listed `2026-12-18T16:39Z`; ARI also restored `[0,0]` after the `2026-12-18` Self-use test |
| `0x1024` feed-in power | raw `[0]` (0 W) | raw `[0]` (0 W) | Same evidence; `0x1023/2` is one grouped read/command block |
| `0x1110` energy-storage mode | raw `[0]` Self-use in prior control evidence | last physically restored to raw `[4]` Peak Shaving on `2026-12-23` | Fresh FC03 readback is required; `4` was restored after the Labor experiment and no later synchronized mode value is assumed here |
| `0x1105` power-control flags | raw `[0]` inactive | raw `[0]` inactive | Earlier read-only evidence; re-read fresh |
| `0x1108` reactive setpoint | raw `[0]` = 0.0 % | raw `[0]` = 0.0 % | Earlier read-only evidence; inactive while flag bit 1 is clear |
| `0x1109` PF setpoint | raw `[100]` = 1.00 p.u. | raw `[100]` = 1.00 p.u. | Earlier read-only evidence; ARI PF `[98]` was physically applied/restored in Self-use on `2026-12-18` |
| `0x1187/6` Passive `Gdes/Blo/Bup` | `[0,0,0,0,0,0]` in prior evidence | restored to `0/0/0` on `2026-12-23` | Required for mode/restoration context |
| `0x1130/4` Peak Shaving thresholds | read evidence `[0,0,0,0]` | synchronized readback **absent**; LCD observation only | Must be captured fresh if a later write test needs an exact restoration snapshot; unknown originals block writes |

Do not treat these historical values as confirmation of the current state. In
particular, the Labor mode readback must be captured freshly before drawing any
mode-specific conclusion.

## 1. Register candidates to read

### 1.1 Capability masks and identity (read first)

Capability masks are gates for interpretation, not proof of handler semantics or
writability. Read the masks before the follow-up blocks where the existing read
path supports them.

| Address / width | Candidate / field | Type / scale | Purpose and confidence |
|---:|---|---|---|
| `0x0044` / 1 | Modbus protocol version | BCD16 | Confirm `01.36` vs `01.08` if not already fresh; existing identity evidence may avoid a new request |
| `0x1000` / 4 | `config_basic_mask` | U64 bitmask | Gates `0x1023/2`; historically declares both supported on both devices. Preserve raw four words and self-bit validity |
| `0x1100` / 4 | Remote1 capability mask (`remote_control_mask`) | U64 bitmask | Gates `0x1104–0x110C` including `0x1105`, `0x1108`, `0x1109`; historically `0x000FFFFFFFFF0FFF` on both and declares `0x1105–0x1109` supported |
| `0x1180` / 4 | Remote3 capability mask (`remote3_mask`) | U64 bitmask | Gates `0x1184–0x118C` Passive fields; historically `0x000003FFFFFFFFFF` on both. A mask bit is not handler proof |

### 1.2 Feed-in Limitation block (primary candidate)

| Address / width | Field | Type / scale | Candidate status and notes |
|---:|---|---|---|
| `0x1023` / 1 | Export Surplus Limitation / `AntiReflux_Control` / feed-in limitation mode | U16 mode | **Documented + locally read-verified, not write-verified in Passive/Peak.** 2021/V1.22: 0 disabled, 1 default anti-backflow, revision-dependent 2/3; V1.41/V1.43: 0 disabled, 1 default, 2 total-power, 3 phase-power. Only 0/1 are cross-revision consistent. Static V120005/V112351 handler is width-2 and accepts first word `<=2`; direct DS mode interaction is unresolved |
| `0x1024` / 1 | `AntiReflux_Power` / feed-in power limit | 2021/V1.22 U16 ×100 W; V1.41/V1.43 I16 ×0.1 kW | **Documented + locally read-verified; signedness/scale conflict for high raw values.** Non-negative raw `0..32767` is numerically identical in both encodings (raw 1 = 100 W = 0.1 kW). Probe must preserve raw words and not assign negative semantics. Read together with `0x1023` as `0x1023/2` where the existing read interval supports it |

Related candidates in the same feed-in/grid-limit area, read only if already
available through the existing read path and useful for context:

| Address / width | Field | Status |
|---:|---|---|
| `0x1060` / 1 | PCC sample-source mode / `PCCSampleMode` | Historical ARI `[1]`, Labor `[0]`; mask-unsupported on both and an explicit research exception. Not a feed-in or PF setpoint; do not request without separate authorization |
| `0x118D/2`, `0x118F/2` | V1.41/V1.43 Passive scheduling "Allowed feed-in power" / "Allowed grid import power" | **UNVERIFIED** and conflicting with 2021 `Gdzup`/`Gdzlo`; static V120005/V112351 images have no readback fill or write handler in the Passive path. Do **not** request as a substitute for `0x1023/2` |

### 1.3 Power Factor / reactive power setpoint candidates

| Address / width | Documented field | Type / scale | Candidate status and notes |
|---:|---|---|---|
| `0x1105` / 1 | `Power_Control` / power-control flags | U16 bitmask | **Documented + locally read-verified.** Bit 0 active limits, bit 1 reactive enable, bit 2 reactive mode (`0` reactive-Q target `0x1108`, `1` PF target `0x1109`); bits 3–4 (and higher) are version-dependent/unconsumed and must not be written. PF control requires bits 1 and 2 set |
| `0x1106` / 1, `0x1107` / 1 | Active export/import limits | U16 ×0.1 % | Context only for the atomic `0x1105/5` block and exact restoration; not PF setpoints |
| `0x1108` / 1 | `Reactive_Power_Setting` (reactive-Q setpoint) | signed I16 ×0.1 % | **Documented + locally read-verified, address known; mode applicability UNVERIFIED.** Alternative reactive target in Q mode (`0x1105` bit 1 set, bit 2 clear). Not a PF setpoint; preserve signed raw |
| `0x1109` / 1 | `Power_Factor_Setting` (PF setpoint) | signed I16 ×0.01 p.u. | **Primary documented PF candidate, locally read-verified, but PF write/mode binding UNVERIFIED.** Address is documented in 2021 PDF, V1.22 row 615, V1.41/V1.43 and community mappings; historically `[100]` = 1.00 p.u. on both. Whether it is the effective PF control in Passive/Peak and accepted on V112351 is not established. `0x1105` bits 1+2 must be set for PF mode |
| `0x110A` / 1, `0x110B` / 1 | Active limit speed / reactive response time | U16 / U16 ×0.1 s | Documented and earlier read `[100]`/`[1]`, but current persisted evidence is missing and semantics/grouping are unresolved. Read-only context; do not include in a write test |
| `0x110C` / 1 | `SVG_Fixed_Reactive_Power_Setting` | signed I16 ×0.1 kvar | **UNVERIFIED / do not request.** V1.22-only, absent from 2021 PDF, mask-unsupported on both local devices; not a PF setpoint |

Measurement-only PF registers in `0x0480/62` (`0x0491`, `0x049C`, `0x04A7`,
`0x0495`, `0x04A0`, `0x04AB`, `0x04BD`) and CHINT meter PF registers
(`0x202A`, `0x202C`, `0x202E`, `0x2030`) are **not setpoints**. They are
read-only telemetry/candidates already covered by the stored AC evidence; the
local inverter PF words were mostly unsupported zeros or constant negative
near-unity values. Do not confuse them with `0x1108`/`0x1109`.

### 1.4 Current energy-storage mode and related context

| Address / width | Field | Type / scale | Purpose |
|---:|---|---|---|
| `0x1110` / 1 | `Energy_Storage_Mode_Control` | U16 mode | **Required.** Documented enum: `0` Self-use, `1` TOU, `2` timed, `3` Passive, `4` Peak Shaving; `5`/`6` (and community `7`) are unresolved and must be preserved as raw unknown values, never remapped. Static firmware differs: V120005 accepts up to 8, V112351 rejects `>6`; only modes physically observed locally are 0, 3 and 4 |
| `0x1112` / 1 | Timed control enable | U16 bitmask | Context only; historically `[0]` both |
| `0x1184` / 1, `0x1185` / 1 | Passive timeout / timeout action | U16 s / U16 mode | Read-only context; historically `[0,0]` both (disabled/inert). Action-1 meaning conflicts across protocol revisions |
| `0x1187` / 6 | Passive `Gdes/Blo/Bup` | 3× signed I32 W, high word first | Mode/restoration context; read only through existing allowlist if available. Passive schedule writes require stored mode 3; `0x1187/6` must be restored exactly before mode restoration |
| `0x1130` / 4 | Peak Shaving thresholds | 2× U32 W, high word first | Mode/restoration context for Mode 4. Historically `0x1130/2` and `0x1132/2` returned zero or were not synchronized; `0x1134`/`0x1135` are mask-unsupported. **If no exact readback exists, a later threshold/restoration write test must remain blocked** |

## 2. Mode-state verification procedure

No mode is changed by this probe.

1. Read `0x1110` on `inverter_home` and `inverter_lab` through the existing FC03
   path. Record the raw word, capture time, mask status and outcome.
2. Read the capability masks (`0x1000/4`, `0x1100/4`, optionally `0x1180/4`),
   then read `0x1023/2`, `0x1105/5` (or its individually allowlisted words),
   `0x1108`, `0x1109` and the mode-context registers in the **current** mode.
   Record for each device:
   * current `0x1110` raw value and documented label (`0`, `3`, `4`, or unknown);
   * whether `0x1023` and `0x1024` returned `success` in that current mode, plus
     raw words, mask declaration, timestamp and any Modbus exception;
   * same readability record for `0x1105`, `0x1108`, `0x1109`;
   * whether combined context (`0x1187/6`, `0x1130/4`, `0x1184/2`) was captured
     or is unavailable.
3. Preserve the distinction: **readable in the current mode is not proof that
   the register is writable, accepted, or effective in Passive or Peak Shaving**.
   Reading in Self-use does not establish Passive readability; reading in Peak
   Shaving does not establish Passive readability or Passive/Peak register
   independence. A read-only probe cannot establish "mode-independent" control;
   that requires later, separately authorized mode-specific observation/tests.
4. If the live current mode is already Passive or Peak Shaving (for example
   Labor may still be in Mode 4), record that exact mode and do not assume it
   from the earlier restoration. If the current mode is Self-use, record both
   feed-in and PF candidates as readable only in Self-use.

Probe result table (to be filled by the operator, one row per device/parameter):

| Device | UTC | Mode `0x1110` | Address / width | Mask status | Outcome | Raw words | Decoded candidate | Notes |
|---|---|---:|---|---|---|---|---|---|

## 3. Safe write-test preconditions (for a later, separate authorization)

This probe creates no write authority. Any later write test requires all of
the following before transmission, in addition to the existing safety
invariants (fresh electrical/fault/BMS preflight, verified grid-connected
state 2, active verified `remote_rtu` gateway path with exact device identity,
no vague/unknown fault bits, independent shutdown ready, on-site operator,
immediate FC03 readback and no automatic retry):

1. **Ownership lease held.** The single communication owner/lease is held for
   the target inverter; redundant acquisition, browser, second master or
   concurrent gateway command is excluded; the gateway is healthy, not
   busy/quarantined and advertises the exact device/firmware/protocol/channel
   identity and exact FC16 rule. SOLARMAN v5 is never a write transport.
2. **Authorization scope extended to include grid-constraint parameters.**
   There is no generic `grid_constraint` scope in the current code. The
   authorization must be explicitly extended and exact-bound to the reviewed
   scopes:
   * `feed_in_limit`: `0x1023/2` FC16, mode bounds `[0,1]`, non-negative
     100 W-step power bounds inside the deployed gateway rule (currently
     reviewed maxima `[0,500]` W on the deployed ARI rule; do not assume Labor
     has that rule until verified read-only);
   * `remote_power_block`: exact `0x1105/5` FC16 block for PF/reactive/active
     limits, with flag bounds limited to reviewed bits 0–2, PF target bounds,
     Q/PF mutual exclusion and exact allowed-block/field bounds;
   * `operating_mode` and `passive_schedule` only if the test needs to enter or
     restore Passive/Peak modes or restore the captured schedule; any Peak
     Shaving mode test needs its own reviewed `operating_mode` value `4`/
     `peak_shaving` policy and, if thresholds are involved,
     `peak_shaving_thresholds` with a separate class-B/decision gate.
   **Explicit statement:** the current authorization scopes
   `operating_mode` (`0x1110/1`, modes `{0,3}` in current grants) and
   `passive_schedule` (`0x1187/6`) do **not** cover Feed-in Limitation
   (`0x1023/2`) or Power Factor (`0x1109`, part of the `0x1105/5` remote block)
   writes. The EMS controller's autonomous/supervised authorization parser
   accepts only those two scopes today; the Viewer's default authorization can
   include `remote_power_block`, but `feed_in_limit` remains explicit opt-in
   and no existing grant or commissioning record may be reused. Historical ARI
   Self-use commissioning is not Labor authority and not Passive/Peak authority.
3. **Restoration snapshot captured.** Capture an immutable, digest-bound
   snapshot from fresh gateway FC03 pre-write readback immediately before the
   test, containing exact original words for every block that can be touched or
   whose mode/state affects interpretation: `0x1110` mode, `0x1023/2`
   feed-in block, `0x1105/5` complete remote block (including flags, limits, Q
   and PF), `0x1187/6` Passive schedule, `0x1184/2` timeout/action and, for
   Mode 4, `0x1130/4` thresholds. The snapshot must be complete and match live
   pre-write readback; missing/unknown originals (for example a non-synchronized
   Labor threshold pair) abort the test rather than fabricate or assume values.
   Record ordered restoration: remote block first (disable remote control),
   then feed-in original, then schedule/mode (and Peak thresholds/mode under
   their separate gate); require immediate exact FC03 readback and audit-chain
   verification. Restoration software is not electrical isolation.
4. **Write budget headroom confirmed.** The active authorization has room for
   at least one experimental write plus every projected restoration write, and
   enough session/validity time; check the authoritative budget breakdown
   (`commands_available_for_experiments > 0` after reserving
   `commands_reserved_for_restoration`, `total_remaining_capacity`, command
   cap, session duration and validity including the restoration allowance).
   Keep change-only writes, no duplicate writes, no automatic retries, and the
   bounded gateway/minimum-interval protections. If the authorization is
   restoration-only or the reserve would be consumed by the proposed write,
   abort and obtain a new bounded grant.

## 4. Unknowns that block a write path

* **PF setpoint write address/mode binding is not verified.** `0x1109` is the
  strongest documented/read-verified candidate (`Power_Factor_Setting`, signed
  I16 ×0.01 p.u. in the `0x1105` remote block, requiring flag bits 1 and 2).
  `0x1108` is the reactive-Q alternative, and `0x110C` SVG is UNVERIFIED and
  mask-unsupported. No local physical evidence exists for a PF write on
  `inverter_lab` or for PF control in Passive/Peak on either device. Until the
  address, required flag/grouping semantics and mode applicability are confirmed
  from a SOFAR protocol definition or a separately authorized read-only
  register investigation, PF control cannot be built or written.
* **`0x1023/0x1024` effectiveness in Passive and Peak Shaving is undocumented
  and unmeasured.** Existing physical evidence covers ARI Self-use only
  (`[1,1]` mode 1 / 100 W applied, read back and restored to `[0,0]` on
  `2026-12-18`). Static firmware shows a width-2 handler accepting first word
  `<=2`, but direct DS control role, interaction/precedence with Passive
  `Gdes`/`Blo`/`Bup`, and Peak Shaving thresholds are unresolved.
* **Firmware write acceptance is not established for the required cases.**
  ARI `V120005/01.36` accepted `0x1023/2` in Self-use, but not in Passive/Peak;
  Labor `V112351/01.08` has no physical write evidence for `0x1023/2` or for
  PF via `0x1105/5`; ARI PF was tested only in Self-use. Revision-conflicting
  feed-in modes 2/3, `0x110C` SVG, non-reviewed remote flag bits and
  `0x118D/0x118F` extended Passive fields remain unresolved/unsupported and
  must not be included in a write test.
* **Restoration gaps can block a test independently of the target register.**
  In particular, no synchronized Labor `0x1130/4` threshold readback is
  preserved; Peak Shaving threshold restoration is class-B/capture-dependent
  and must not be assumed from LCD text.

## 5. Recommended next action

1. **Run only the bounded read-only FC03 probe above** through the existing
   gateway read path on both `inverter_home` and `inverter_lab` (using the
   already reviewed plans/allowlist where available; no gateway/service
   modification, no new write path). Record per-device mode, exact raw words
   and readability outcomes for `0x1023`, `0x1024`, `0x1105`, `0x1108`,
   `0x1109`, optional mode context and masks.
2. **Interpret the probe conservatively.** If `0x1023/0x1024` are readable and
   the current mode/readback is captured, this establishes only readability in
   that observed mode. Before proposing any Passive/Peak write, require
   confirmation of mode behavior/acceptance from protocol/firmware evidence or
   a later explicitly authorized mode-specific test. Because this probe does
   not switch modes, a single read-only run cannot by itself prove
   "mode-independent".
3. **If readiness is later confirmed**, propose a **single-point write test on
   `inverter_lab` only (not `inverter_home`)** under the separate authorization
   and preconditions in section 3: one register/block at a time (for example
   feed-in `0x1023/2` first, or one reviewed PF block only after its semantics
   are verified), with a full exact restoration snapshot, exact original
   restoration, immediate FC03 readback and independent electrical
   measurement. Do not combine feed-in, PF, mode and schedule changes in one
   write; do not retry automatically; keep ARI untouched as the reference.
4. **If the PF address/mode binding remains unknown** (`0x1109` vs `0x1108`
   plus `0x1105` flags, or any unverified alternative), state that **PF control
   cannot be built until the address and flag/mode mapping are confirmed** via
   the official SOFAR protocol definition for the installed revisions or a
   separately authorized read-only register scan. Do not write `0x1109` or
   `0x1105` speculatively in the meantime.

## 6. Stop conditions

Abort the probe (read-only) only for safety/operational reasons: gateway or
acquisition unhealthy, unexpected protocol/mask/exceptions, service restart
needed, or any attempt to change configuration/allowlists. For a later write
test, abort on missing/invalid authorization, scope mismatch, missing gateway
rule/identity, stale/missing snapshot, mismatched pre-write readback, no
restoration budget, unexpected electrical/fault/BMS state, post-write readback
mismatch, or any operator shutdown request; preserve raw evidence and audit
records, and do not retry blindly.
