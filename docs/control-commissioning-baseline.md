# Inverter control software commissioning baseline

Status: 2026-12-19, branch `research/external-energy-management`, revised
after ARI supervised Remote on/off `0x1104/1` physical commissioning; updated
2026-12-21 for equal ARI/Labor operator control; updated 2026-12-31 to record
the supervised 2026-12-30 ARI Passive-mode evidence and the shared per-device
applicability/evidence model aligned across Manual and EMS paths. This is the authoritative
software/physical-commissioning baseline for systematic electrical research at
ARI and Labor. It is **not** a write allowlist. Both `V120005`/`01.36` (ARI)
and `V112351`/`01.08` (Labor) are supported firmware-specific command profiles
with independent explicit per-device operator commissioning; physical evidence
remains bound to the exact inverter identity and is never copied between them. All
five existing gateway command rules were preserved; the reviewed `0x1104/1`
read interval and exact `0x1104/1 {0,1}` FC16 rule plus matching source patch
were deployed earlier and remain unchanged. On 2026-12-19 the supervised ARI
Self-use Remote on/off sequence `1→0→1` completed with exact immediate
readbacks and restoration; Remote on/off is now physically commissioned for
ARI `inverter_home` `V120005`/`01.36` Self-use only, remains explicit-opt-in,
and is never electrical isolation.

Evidence dimensions are deliberately separate and never interchangeable:
**documented** → **readable/FC03 verified** → **software implemented** →
**deployed gateway supported** → **mode-compatible** → **physically command
verified (FC16 accepted + exact immediate readback)** → **restored (exact
original words re-written and read back)** → **electrical regulation
characterised**. A successful register write/readback is never proof of
electrical regulation, priority, settling or energy-transfer outcome.

## 1. Concise status matrix

| Function / register | Implemented | Gateway-supported (deployed) | Mode-compatible (verified) | Physically command-verified | Restored | Status / next action |
|---|---:|---:|---|---:|---:|---|
| Self-use / Passive mode `0x1110/1` FC16 `{0,3}` | Yes | Yes (`0x1110/1 {0,3}`) | Self-use `0`, Passive `3` | **Yes** (ARI mode `0↔3`) | **Yes** | Physically commissioned. Electrical Passive/Self-use behaviour remains observational. |
| Gdes / Blo / Bup `0x1187/6` | Yes | Yes (six-word rule) | Passive `3` only | **Yes** (ARI six-word block) | **Yes** | Physically commissioned. Watchdog remains stored `0/0`; zero targets are not electrically neutral. |
| Reactive power target Q `0x1108` in `0x1105/5` | Yes | Yes (five-word rule) | Self-use `0` applicable; Passive unverified | **Yes** (supervised Q test) | **Yes** | Physically commissioned for register command/restore; Q sign/effect relation measured only in supervised tests, not fully characterised. |
| Power factor target `0x1109` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; **ARI Passive `3` physically verified**; Labor Passive unverified | **Yes** (ARI Self-use 2026-12-18 `[6,1000,1000,0,98]`; **ARI Passive 2026-12-30 `[6,1000,1000,0,95]`**) | **Yes** (`[0,1000,1000,0,100]`) | Physically commissioned and restored on ARI Self-use and ARI Passive (mode-3 evidence includes +20 var observed on inverter AC; mode/identity-specific, not inherited by Labor). |
| Active output limitation `0x1106` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; Passive unverified | **Yes** (2026-12-18 `[1,900,1000,0,100]`) | **Yes** (`[0,1000,1000,0,100]`) | Physically commissioned and restored on ARI Self-use; electrical behaviour observational. |
| Active input limitation `0x1107` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; Passive unverified | **Yes** (2026-12-18 `[1,1000,900,0,100]`) | **Yes** (`[0,1000,1000,0,100]`) | Physically commissioned and restored on ARI Self-use; electrical behaviour observational. |
| Feed-in limitation `0x1023/2` | Yes | **Yes — deployed `0x1023/2` rule verified read-only 2026-12-18** | Self-use `0` applicable; **ARI Passive `3` qualified experimental**; electrical effectiveness unverified; Labor Passive unverified | **Yes** command/readback/restore (ARI Self-use 2026-12-18 `[1,1]`; ARI Passive 2026-12-30 `[1,1]`) | **Yes** (`[0,0]`) | Physically command/readback/restore verified on ARI Self-use and qualified ARI Passive; Passive electrical effectiveness remains unverified (no energy-flow change observed) and is **not** proven curtailment. Explicit opt-in remains mandatory; effective power bound preserved (0..500 W in 100 W steps in current EMS research configuration) and displayed directly. |
| Unbalanced Support `0x1038/1` | Legacy scope/implementation retained | Yes (`0x1038/1 {0,1}`) | Self-use `0` applicable; Passive unverified | **No** — one supervised ARI write rejected with Modbus exception `0x04`, unchanged | Not applicable (unchanged) | Not commissioned. Resolve device/firmware/installer/state cause before any retry; do not sweep. |
| Extended Passive `0x1187/10` (`0x118D`/`0x118F`) | Codec/validation retained but **unsupported/withheld for installed firmware profiles** | Gateway rule missing/not offered | Passive only; not physically applicable | **No** | **No** | Static installed-firmware evidence found no readback/write handler or runtime consumer for `0x118D`/`0x118F`; sign/scope, ten-word grouping/order and gateway rule remain unresolved. Keep blocked and classified unsupported/withheld; legacy recovery parsing preserved. |
| Passive watchdog `0x1184/2` + `0x1185/1` | Read-only only | No write rule | Passive only | **No** | Preserved | No write procedure. Action-1 and watchdog reset/fallback semantics unresolved; keep stored `0/0`. |
| PCC purchase `0x106A/1`, `0x106B/1`; bias `0x1069/1` | Display only | No write rule | Unverified | **No** | Not modified | Mask declares unsupported; `0x1069` strictly read-only calibration. No procedure. |
| Peak Shaving `0x1110=4`, `0x1130–0x1135` | Mode 4 selection/restore and atomic threshold path implemented; mode-4 entry requires thresholds 100..65535 W; threshold apply restricted to verified Self-use (unit 0) | Gateway `0x1110 [0,3,4]` and `0x1130/4` verified on ARI and Labor; no deployment change required | Mode 4 selectable for reviewed identities; **ARI Passive 3↔4 selection/readback/restore physically verified 2026-12-30** with thresholds and schedule unchanged; electrical Peak Shaving response untested | **Mode transition Yes (ARI)**; threshold apply not physically exercised | **Mode restore Yes (ARI)**; ARI threshold retention class B accepted | ARI persisted thresholds are 100/100 W with accepted classification-B decision; Labor observed 0/0 W cannot be exactly restored and threshold writes remain unavailable pending a separate operator decision. `0x1134/0x1135` mask-unsupported. Shared applicability blocks threshold applies outside Self-use and blocks controller/Manual inheritance of ARI evidence by Labor. |
| TOU `0x1110=1` / timed `0x1110=2`, `0x1112`, `0x1113–0x112F` | Display/matrix only | No write rule | Unverified | **No** | Not modified | Rule/selector semantics not acquired; not exposed. |
| Remote on/off `0x1104/1` | **Yes — software implemented and physically commissioned (ARI Self-use 2026-12-19)** | **Read-only interval + exact `0x1104/1 {0,1}` write rule deployed and verified** (6 rules, 35 read intervals; capability `verified_supported`) | Self-use `0` commissioned; Passive/others fail closed | **Yes** (ARI `[1]→[0]`, session `90fd69d8`) | **Yes** (`[0]→[1]`) | Physically commissioned for ARI `inverter_home` `V120005`/`01.36` Self-use only and exposed with normal Inverter AC controls; explicit `remote_on_off` opt-in remains mandatory. FC16 write ACK + immediate FC03 readbacks verified; RS485 remained available while stopped; expected fault 162 `RemoteShutdown` appeared only while stopped and cleared after restore; state returned to grid-connected `2`; exact original restored and session ended with no unresolved restoration. Operational stop/start only, **not electrical isolation**; any other/unmapped fault still blocks. |
| SVG `0x110C/1`; ramp `0x110A`, response `0x110B` | Display/research only | No write rule | Unverified | **No** | Not modified | `0x110C` mask-unsupported; `0x110A` units/grouping conflict; `0x110B` interaction/fresh readback unresolved. |
| Per-phase active/reactive setpoints / future mechanisms | None documented | None | None | **No** | Not modified | No validated API found. Requires manufacturer/evidence validation before implementation; Unbalanced Support is not a per-phase power target. |

The authoritative function/command applicability model is per exact
device/firmware/protocol and is shared by Manual Viewer preflight and the EMS
controller apply actions. Existing restoration actions are not gated by new
apply applicability restrictions. The EMS Controller Viewer interface exposes
the existing guarded controller actions through the same confirmation/status
path without duplicating command implementations.

Capability responses (`control_capabilities` / `capabilities` / `manual_research`)
expose `physical_command_verified`, `restoration_verified`,
`restoration_verification_status`, `commissioned_in_operating_modes`,
`commissioning_mechanisms` and per-command/function `commissioning_evidence`
(`physical_commissioning_evidence_v1`) in addition to `software_implemented`,
gateway capability, mode applicability, physical commissioning and active
authorization. Evidence is bound to the exact inverter identity, firmware,
protocol, operating mode and command mechanism; a different inverter identity
with matching firmware does not inherit it.

## 2. Communication verification record

Every `apply`/`restore` command outcome now carries:

* `result_classification` — one of `software_refusal`, `gateway_refusal`,
  `communication_failure` (including uncertain/unknown outcomes, flagged
  separately by `outcome_unknown`), `inverter_rejection`,
  `readback_mismatch`, `verified_readback`, or
  `already_original_no_write`;
* `verification_record` (`physical_command_verification_v1`) — selected
  inverter identity (`device_id`, `firmware`, `protocol_version`,
  `gateway_channel`, `slave_id`), verified operating mode before/after,
  proposed engineering value, encoded register words/address/width, gateway
  response summary/status and raw request/response hex where available,
  Modbus acknowledgment flag and exception code/category, pre-write readback,
  immediate post-write FC03 readback and match, execution timing,
  preflight status/blocker codes and `no_automatic_retry`;
* `timing` (`physical_command_timing_v1`) — review, preparation, preflight
  acquisition waits, pre-write readback, gateway write (includes atomic
  immediate readback), local readback verification, asynchronous post-write
  refresh request and total time, with gateway write-ack/readback split when
  supplied;
* the same evidence is persisted in the hash-chained physical audit
  (`physical_commands` and `physical_audit_events`, including a
  `physical_command_verification_recorded` event) and rendered in Diagnostics.

Failure distinction used by the viewer and audit:

| Classification | Meaning / examples |
|---|---|
| `software_refusal` | Preflight, mode/applicability, authorization, budget/time/precondition or restoration-scope refusal before any serial transmission (`physical_transmission=false`). |
| `gateway_refusal` | Gateway rejected the command/readback: capability/rule missing, `register_not_allowed`, `value_not_allowed`, `function_not_allowed`, identity mismatch, replay/busy/rate/request conflict. |
| `communication_failure` | Transport/network/timeout/gateway unavailable/connection loss/invalid response or outcome unknown after transmission; no automatic retry. |
| `inverter_rejection` | Valid Modbus exception returned by the inverter (for example exception `0x04`), preserving exception code/category and exact readback state. |
| `readback_mismatch` | FC16 acknowledged but immediate FC03 readback did not match the requested words/value. |
| `verified_readback` | FC16 acknowledged and immediate readback exactly matches requested encoded words/value. |
| `already_original_no_write` | Fresh pre-write readback already equals the restoration target; no write sent. |

These distinctions are recorded separately from electrical measurements and
never alter measurement calculations, fault qualification or freshness policy.

## 3. Individual commissioning checklist

Use one checklist per function. A function is complete only when all applicable
items are evidenced; electrical regulation remains a separate research record.

**Self-use / Passive mode (`0x1110/1`)**
- [x] Software implemented; gateway rule `0x1110/1 FC16 {0,3}` deployed.
- [x] Mode compatibility matrix: Self-use `0`/Passive `3` offered.
- [x] Selected inverter identity/firmware/channel/slave captured in review,
      audit and verification record.
- [x] Proposed value and exact encoded word (`[0]`/`[3]`) verified.
- [x] Gateway response, Modbus ack/exception and immediate readback recorded.
- [x] Exact original restoration verified; session finish requires restored
      state. Electrical behaviour of Passive is observational only.

**Gdes / Blo / Bup (`0x1187/6`)**
- [x] Software implemented; exact six-word gateway rule deployed; ten-word
      extension remains separate/withheld.
- [x] Mode compatibility: Passive only; apply refuses in Self-use.
- [x] Fresh electrical/fault/BMS/mask/pre-write readback preflight; proposed
      words/readback recorded.
- [x] Ordered restoration (original schedule while Passive, then original
      mode) verified; stale persisted readback after a verified write is a
      warning, fresh newer mismatch still blocks.
- [x] Repeated schedule changes and temporary Passive prerequisite restoration
      covered synthetically.
- [x] Electrical Gdes/Blo/Bup response remains observational; not proof of
      grid-import/BMS intention.

**Reactive power target Q (`0x1108` in `0x1105/5`)**
- [x] Software implemented; exact five-word gateway rule deployed; Q inside
      the block physically exercised/restored.
- [x] Mode compatibility: verified Self-use only; Passive unverified/fail-closed.
- [x] Requested/verified/measured Q and baseline Δ kept separate; sign
      convention not conflated with power base.
- [x] Repeated Q changes with stale persisted diagnostics, fresh external
      mismatch blocking, readback persistence and exact block restore covered.
- [ ] Electrical power-base/sign relationship and full regulation behaviour
      remain research observations.

**Power factor target (`0x1109` in `0x1105/5`)**
- [x] Implemented and gateway-supported in reviewed Self-use scope.
- [x] Mode compatibility Self-use; Passive unverified.
- [x] Physically command-verified and restored — **completed 2026-12-18**
      (`[6,1000,1000,0,98]` → restore `[0,1000,1000,0,100]`, session
      `bc19d742-cf65-4bf2-8868-fbd76ebf578a`).

**Active output limitation (`0x1106` in `0x1105/5`)**
- [x] Implemented and gateway-supported in reviewed Self-use scope.
- [x] Mode compatibility Self-use; Passive unverified.
- [x] Physically command-verified and restored — **completed 2026-12-18**
      (`[1,900,1000,0,100]` → restore `[0,1000,1000,0,100]`, session
      `fb7b756b-3b5a-43eb-b49e-802b24820d5e`).

**Active input limitation (`0x1107` in `0x1105/5`)**
- [x] Implemented and gateway-supported in reviewed Self-use scope.
- [x] Mode compatibility Self-use; Passive unverified.
- [x] Physically command-verified and restored — **completed 2026-12-18**
      (`[1,1000,900,0,100]` → restore `[0,1000,1000,0,100]`, session
      `4291b2dd-a7ff-4b7c-8443-46ad5f4a1752`).

**Feed-in limitation (`0x1023/2`)**
- [x] Implemented behind explicit opt-in; modes `{0,1}` only.
- [x] Deployed gateway read interval/rule — **verified read-only**
      (`command_write_rule_count=5`, exact `0x1023/2` rule mode `[0,1]`, power
      `[0,500]` W, `allowlist_interval_count=34`; gateway healthy). Do not redeploy.
- [x] Fresh ARI `0x1023/2` persisted readback `[0]`/`[0]` (disabled, 0 W)
      observed `2026-12-18T16:39:09Z` (Labor same). Exact gateway pre-write
      readback remains mandatory per command.
- [x] Physically command-verified and restored — **completed 2026-12-18**
      (`[1,1]` mode 1 / 100 W → restore `[0,0]`, session
      `54678d5a-5fa8-49af-a23b-371e6b45b0d2`). Explicit opt-in authorization
      remains required for every feed-in session.

**Remote on/off (`0x1104/1`)**
- [x] Software implementation, exact `{0,1}` scope, explicit opt-in
      authorization, preflight, readback persistence, audit, ordered
      restoration and standalone recovery implemented synthetically.
- [x] Kept in collapsed Commissioning; not presented as electrical isolation;
      Passive/other-mode operation fails closed.
- [x] Read-only acquisition path deployed: gateway `allowlist_interval_count`
      increased `34 → 35` with exact `0x1104/1` FC03 interval while preserving
      all five command rules, serial parameters, authentication and channel
      ownership; ARI config switched candidate9 → candidate10 with owner-only
      backup; Labor unchanged.
- [x] Exact deployed gateway `0x1104/1 {0,1}` rule + matching source patch —
      **deployed and verified read-only** `2026-12-18T18:22:24Z` (exactly 6
      command rules: all five prior rules preserved plus exact `0x1104/1
      {0,1}`; 35 read intervals; serial/auth/ownership unchanged; no
      quarantine). Backups, diffs, checksums, staged validation and
      `rollback.sh` in owner-only
      `remote-on-off-write-deploy-20261218T182224Z`; capability
      `verified_supported`, explicit `remote_on_off` opt-in available/offered.
- [x] Fresh ARI `0x1104/1` persisted readback `[1]` (`power_on`) observed
      `2026-12-18T18:23:28Z` via candidate10 `remote_on_off` plan (raw `[1]`,
      FC03 success, `remote_control_mask 0x000FFFFFFFFF0FFF` supports offset 4;
      `/control` actual `1`, `physical_readback_complete=true`). At that
      2026-12-18 increment Labor remained candidate8 on the earlier read-only
      configuration with no `0x1104` plan; 2026-12-16 research `[1]` on Labor
      is historical only and the 2026-12-21 equal-access correction supersedes
      the permanent Labor restriction.
- [x] Supervised ARI physical write/readback/observation/restoration —
      **physically commissioned 2026-12-19** in verified Self-use
      (`inverter_home`, `V120005`/`01.36`, session
      `90fd69d8-8db6-4225-b5bb-5f31e8318bfa`): `0x1104` `1→0` FC16 request
      acknowledged with immediate FC03 readback `[0]` at
      `08:25:56.074456Z`, then exact restoration `0→1` acknowledged with
      immediate FC03 readback `[1]` at `08:26:43.058543Z`. Operating state
      moved from grid-connected `2` to `0`, expected fault 162
      `RemoteShutdown` (word 11 address `0x040F` bit 1) was active only while
      stopped and cleared by `08:26:44.837Z`, RS485/FC03 acquisition stayed
      healthy throughout (including 44 persisted signed AC LOAD samples per
      channel: total `160–170 W`, L1 `60–80 W`, L2 `0 W`, L3 `90–110 W`),
      and operating state returned to grid-connected `2` at
      `08:26:53.195Z`. Session ended
      `ended_after_physical_restoration`; original and final verified values
      matched across all 17 captured fields, restoration verified, no uncertain
      write and no unresolved restoration. Device-bound evidence is recorded in
      `CONTROL_COMMISSIONING_EVIDENCE`; V1.22 `0x10A5` remains an apparent
      typo, other modes/devices remain uncommissioned/fail-closed, all
      protections remain in force, and any active/unmapped fault other than
      the narrowly excluded fault 162 during stopped-state restore still
      blocks. See
      [commissioning readiness and gateway deployment plan](research/remote-on-off-0x1104-commissioning-plan.md).

**Unbalanced Support (`0x1038/1`)**
- [x] Software/gateway path exists; mode compatibility Self-use.
- [x] Single supervised write rejection (`0x04`) and unchanged readback recorded.
- [ ] Cause resolved and command/restore physically verified — **blocked**, no
      retry without separate evidence/authorization.

**Extended Passive (`0x1187/10`)**
- [x] Software/gateway rule code implemented behind explicit scope; withheld.
- [ ] `0x118D`/`0x118F` sign/scope and ten-word grouping/order confirmed,
      gateway deployed, physically verified/restored — **pending**.

**Future validated mechanisms**
- [ ] Watchdog/fallback, PCC purchase/bias, Peak Shaving, TOU/timed, remote
      on/off, SVG, ramp/response and per-phase targets require documented
      semantics, reviewed readback/mask evidence and separate implementation
      before any procedure.

## 4. Repeated-operation stability

Synthetic/simulated-hardware coverage now includes:

* **Repeated applications / mode and function switching.** Repeated mode
  `0↔3`, repeated six-word schedule changes and repeated Q adjustments work
  without restarting the session. A persisted diagnostics readback older than
  `session.current_verified_at` is reported as a stale-evidence warning rather
  than blocking the next command; the mandatory fresh gateway FC03 pre-write
  readback must still match the session's last verified state. Fresh/newer
  persisted differences still block (`persisted_operating_mode_mismatch`,
  `persisted_passive_schedule_mismatch`, `persisted_remote_power_mismatch`,
  `persisted_feed_in_limit_mismatch`).
* **Mode switch back to Self-use with non-original schedule.** Restoration
  planning and command-budget counting now include an explicit temporary
  Passive prerequisite (`temporary_restoration_prerequisite=true`), restore the
  original schedule, then restore the captured original mode. Restoration-only
  renewal permits exactly this bounded extra step and still permits only the
  captured original values apart from that temporary Passive step.
* **Failed/uncertain command recovery.** A readback mismatch or
  transmitted-but-uncertain failure records `uncertain_physical_writes` in the
  session. The session can no longer be silently ended while unresolved.
  Restore first performs a fresh read-only gateway FC03 reconciliation readback
  (updating observed current state and hash-chained audit), then proceeds with
  exact restoration; if reconciliation readback fails, restore refuses without
  transmitting and without retry.
* **Session expiry, budgets and restoration reserves.** Existing bounded session
  duration, command budget with restoration reserve, authorization restoration
  allowance, restoration-only renewal after exhaustion/expiry, partial
  restoration and standalone recovery remain enforced and covered.
* **Frontend/backend synchronization.** State API/WebSocket refresh continues
  to reflect active session, verified settings, stale/uncertain warnings,
  restoration requirement, command result classification and verified
  readback; no new physical write path or second acquisition worker was added.
  Commissioned AC functions are in the normal control block; only unresolved
  Unbalanced Support / extended Passive remain under Commissioning. The
  authorization dialog lists each function's required scope and explicitly
  distinguishes scope from the inverter's operating mode.
* **Gateway reconnect/capability refresh.** The read-only `/v1/status` probe
  caches successful results for 5 s but transient failure/unauthorized/HTTP
  results for only 1 s, so a gateway reconnect/deployment is observed promptly
  without continuous probing. All writes still require exact deployed-rule
  verification before serial transmission.

No faults were injected into the live inverter; all negative/uncertain cases
use synthetic clients/fixtures. The new `0x1104` remote on/off path includes
synthetic coverage for scope/gateway validation, missing-gateway refusal,
explicit opt-in and restoration-only renewal, Self-use apply/readback/audit,
Passive-mode refusal, exact restoration and standalone recovery, candidate10
mask-gated read-only acquisition, and stopped-state power-on restore preflight
(non-state-2 allowed only for restore; documented fault 162 excluded only
there; other/unknown faults, missing mode evidence, authorization/mask/readback
fail closed; unchanged schedule/mode recovery preflights skipped only for that
specific restore); gateway rule/capability gating and opt-in availability are
verified, but the control remains uncommissioned pending supervised physical
verification.

## 5. Comfortable operator workflow

The normal panel keeps the workflow: select inverter → authorize session →
choose and verify operating mode → see compatible controls → adjust and press
Apply → receive concise verified-readback confirmation → continue or Restore &
finish. Reactive Q, power factor, active output limit, active input limit and
feed-in limitation now appear in the normal Self-use AC-regulation interface
(feed-in remains explicit-authorization opt-in). The active regulation line
shows whether Q mode or PF mode is active and notes their mutual exclusion,
plus active-limit enable and values. The authorization dialog lists each
function's required scope separately from the operating-mode selector.
Unavailable/unresolved Unbalanced Support, extended Passive and the new
uncommissioned remote on/off `0x1104/1` control remain in the collapsed
Commissioning section. Requested, transmitted and physically verified
values stay distinct; detailed protocol, raw readback, preflight, verification
record, timing and audit evidence remain in Diagnostics.

## 6. Experimental criteria separation

New sessions use observational `inverter_characterization`; grid-import
margins, additional energy consumption and reference criteria are recorded as
observational rows and never block permitted manual controls or classify an
electrically different permitted response as a software failure. Legacy strict
sessions retain their explicit behavior. Mandatory electrical/BMS/freshness,
command-range, authorization, gateway, pre-write readback and exact-restoration
protections are unchanged; measurement calculations and real fault detection
are not modified.

## 7. Individual bounded commissioning procedures (remaining functions)

Rules for every procedure: the **owner explicitly authorizes and performs
each command through the viewer**; no autonomous physical writes, command
sweeps, unsupported-register access or automatic retries. Run exactly one
bounded apply → observe → restore sequence per function, verify its result
before proceeding to another function, keep independent electrical shutdown
ready, and treat any unexpected protection/fault/BMS/meter/state change as an
abort followed by exact restoration or independent shutdown. Electrical
observations are recorded separately from software command verification.

### 7.1 Power factor target `0x1109` inside `0x1105/5`

1. Preconditions: ARI selected (`inverter_home`, `V120005/01.36`, channel
   `inverter_1`, slave 1); verified Self-use `0x1110=0`, on-grid state `2`;
   deployed five-word gateway rule verified; fresh electrical/fault/BMS/mask
   readback and fresh pre-write `0x1105/5` readback. Existing baseline block
   is `[flags=0, export=1000, import=1000, Q=0, PF=100]` (confirm live read).
2. Authorization: explicit short-lived owner file with exact
   `remote_power_block` scope covering the unchanged fields and target PF;
   `operator_on_site`, `independent_shutdown_ready`,
   `explicit_write_authorization` true.
3. First bounded command: enter PF mode preserving unrelated fields, e.g.
   flags `6` (reactive enable bit1 + PF mode bit2, bit0 off), export `1000`,
   import `1000`, Q `0`, PF `98` (`0.98 p.u.`) → encoded words
   `[6, 1000, 1000, 0, 98]`. Do not write `0x110A/0x110B`.
4. Verify gateway ACK, immediate FC03 readback exactly the five words and
   result classification `verified_readback`; record timing separately from
   electrical settling. Observe inverter/PCC P/Q/power factor/battery/PV/DC bus
   and faults over a bounded settling window; readback is not electrical proof.
5. Restore exact original five-word block first (`[0,1000,1000,0,100]`),
   verify readback/classification, then Restore & finish and confirm original
   mode/config and revoked authorization.
6. Abort on any preflight failure, mismatch, exception, operating-state leave
   `2`, unexpected import/export/battery/PV/DC-bus behaviour, fault/BMS change
   or operator stop. Record whether any response is electrically different but
   permitted rather than calling it a software failure.

### 7.2 Active output limitation `0x1106` inside `0x1105/5`

1. Same preconditions/authorization/readback and originally verified Self-use
   mode as 7.1.
2. First bounded command: enable active-limit flag only while preserving
   reactive/PF state, e.g. flags `1` (bit0 on, bit1/2 off), export raw `900`
   (`90.0 %`), import raw `1000` (`100.0 %`), Q `0`, PF `100` → words
   `[1, 900, 1000, 0, 100]`. Use only within the reviewed `0..1000` raw bound.
3. Verify exact readback/classification and observe inverter output/PCC/battery
   response; do not assume a percentage maps to a fixed watt value or a PCC
   export ceiling.
4. Restore exact original five-word block first and verify, then finish.
5. Abort conditions as 7.1; any unexpected curtailment/export/import or
   protection change triggers restore/independent shutdown.

### 7.3 Active input limitation `0x1107` inside `0x1105/5`

1. Same preconditions/authorization/readback and Self-use mode as 7.1.
2. First bounded command: flags `1` (bit0 on, reactive/PF off), export raw
   `1000`, import raw `900` (`90.0 %`), Q `0`, PF `100` → words
   `[1, 1000, 900, 0, 100]`.
3. Verify exact readback/classification and observe inverter AC input/PCC
   import/battery charging/PV response; do not infer battery BMS permission or
   grid-code compliance from the register value.
4. Restore exact original five-word block first, verify, then finish.
5. Abort conditions as 7.1.

### 7.4 Feed-in limitation `0x1023/2`

1. No gateway deployment is pending: read-only `/v1/status` verification on
   2026-12-18 confirmed the gateway is healthy with 5 command rules including
   `0x1023/2` modes `[0,1]`, power `[0,500]` W in 100 W steps, and 34 read
   allowlist intervals at that verification (later the reviewed `0x1104/1`
   interval made 35, preserving all feed-in rules/scope). Latest persisted
   ARI/Labor `0x1023/2` readback is
   `[0]`/`[0]` (disabled, 0 W, observed `2026-12-18T16:39Z`); immediately before
   any write the session/gateway fresh readback must still confirm `[0,0]`.
   Stop if it differs.
2. Preconditions: verified Self-use `0x1110=0`, grid state `2`, fresh
   electrical/fault/BMS/meter evidence; explicit `feed_in_limit` opt-in
   authorization with exact bounds mode `[0,1]`, power `[0,100]` W. Modes 2/3
   are never authorized.
3. First bounded command: mode `1` (default feed-in/anti-backflow), power
   `100 W` → words `[1, 1]`. Verify gateway ACK/immediate FC03 readback
   `[1,1]`, classification, timing; observe independent PCC L1/L2/L3/total
   export/import, inverter AC/battery/PV/DC bus. If aggregate controlled export
   stays below 100 W, little/no curtailment response is expected; do not treat
   permitted electrical behaviour as a software failure.
4. Restore exact captured `[0,0]`, verify readback, Self-use mode unchanged,
   no residual authorization/session.
5. Abort on fresh read mismatch, any mode/state/fault/BMS/meter anomaly,
   unexpected import increase/export beyond limit+tolerance, or operator stop.

### 7.5 Unbalanced Support `0x1038/1` — blocked

Do not retry on the live inverter until the documented Modbus exception `0x04`
cause is resolved (device/firmware/installer/state prerequisite) and separately
approved. If a future supervised retry is authorized: verify fresh read `[1]`,
Self-use mode `0`, state `2`, Parallel Control `0x1035=0`, fresh protections;
propose exact `[0]` only; if rejected with exception `0x04`, stop, confirm
readback unchanged `[1]`, make no retry, and keep restoration no-op. Never
write `0x10EB–0x10EE` calibration or invent per-phase active-power targets.

### 7.6 Extended Passive `0x1187/10` — withheld

No physical procedure until `0x118D`/`0x118F` sign/scope and ten-word FC16
grouping/order are authoritatively confirmed and the exact ten-word gateway/
client scope is separately deployed and offered. After confirmation, the same
bounded schedule rules apply: Passive `3` prerequisite, exact ten-word block
proposal within explicit scope, immediate readback, measured sign/scope
verification and exact ten-word original restoration before mode restoration.

### 7.7 Remote on/off `0x1104/1` — physically commissioned (ARI Self-use, 2026-12-19)

Supervised ARI physical commissioning completed on 2026-12-19 without retry or
additional writes beyond the single intended `1→0→1` sequence:

- Session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa` started `08:24:46.545870Z`
  and finished `08:26:43.298267Z` with status
  `ended_after_physical_restoration`; audit hash chains for both the control
  and physical event streams are intact.
- Stop apply (`1→0`): FC16 request `01 10 11 04 00 01 02 00 00 A6 D5`,
  acknowledged response `01 10 11 04 00 01 45 34`, immediate FC03 readback
  `[0]` match at `08:25:56.074456Z`.
- Exact restore (`0→1`): FC16 request `01 10 11 04 00 01 02 00 01 67 15`,
  acknowledged response `01 10 11 04 00 01 45 34`, immediate FC03 readback
  `[1]` match at `08:26:43.058543Z`.
- While stopped, persisted cycles continued with `communication_outcome=success`
  and fresh fault/BMS/mode auxiliary reads; RS485/FC03 remained available over
  the bounded stop interval. Operating state changed `2→0` and returned
  `0→1→2`, reaching grid-connected `2` at `08:26:53.195Z` with conversion
  recovery observed afterward.
- Fault word 11 (`0x040F`, bit 1) decoded as fault 162 `RemoteShutdown` was
  the only active fault bit while stopped; it cleared after restore
  (`08:26:44.837Z` reads all zero). Fault 162 remains narrowly excluded only
  for restoration from verified operational stop; any other or unmapped active
  fault still blocks, and apply still requires fault-free evidence.
- Original and final verified values matched across all 17 captured fields;
  restoration verified, uncertain-write reconciliation null, no active
  authorization or unresolved restoration remains.

The control is now exposed with normal **Inverter AC** controls for ARI
Self-use as an explicit-opt-in commissioned control; uncommissioned/mode-limited
or unavailable gateway states remain in Commissioning. `0x1104=0` remains an
operational stop, **never electrical isolation**, and Labor/Passive/other modes
remain fail-closed. Gateway rules were not modified.

### 7.8 Future validated mechanisms

Watchdog/fallback (`0x1184`/`0x1185`), PCC purchase (`0x106A`/`0x106B`), PCC
bias (`0x1069` read-only calibration), Peak Shaving (`0x1110=4`,
`0x1130–0x1135`), TOU/timed modes and rule blocks, SVG (`0x110C`),
ramp/response (`0x110A`/`0x110B`) and per-phase setpoints require documented
semantics, reviewed readback/mask evidence, implementation and separate
authorization before a procedure can be written. They remain display/read-only
research inventory; no write route is offered.


## 8. Supervised ARI physical commissioning results (2026-12-18)

All four commands ran in verified Self-use mode `0` on ARI `inverter_home`,
firmware `V120005`, protocol `01.36`, channel `inverter_1`, slave `1`.
Audit confirms exact identities, Modbus write acknowledgments, immediate FC03
readbacks, captured-original restoration and ended/restored sessions.

| Function | Apply words | Restore words | Physical verification timing | Session / audit |
|---|---|---|---|---|
| Power factor 0.98 | `[6,1000,1000,0,98]` | `[0,1000,1000,0,100]` | apply total `0.474 s` (write `0.163 s`, gateway `152.311 ms`, ack `88.764 ms`, readback `63.408 ms`); restore total `0.888 s` (write `0.562 s`, gateway `554.595 ms`, ack `491.353 ms`, readback `63.204 ms`) | `bc19d742-cf65-4bf2-8868-fbd76ebf578a` / ended_after_physical_restoration |
| Active output limit 90 % | `[1,900,1000,0,100]` | `[0,1000,1000,0,100]` | apply total `0.903 s` (write `0.583 s`, gateway `573.311 ms`, ack `509.937 ms`, readback `63.261 ms`); restore total `0.424 s` (write `0.162 s`, gateway `150.616 ms`, ack `87.310 ms`, readback `63.196 ms`) | `fb7b756b-3b5a-43eb-b49e-802b24820d5e` / ended_after_physical_restoration |
| Active input limit 90 % | `[1,1000,900,0,100]` | `[0,1000,1000,0,100]` | apply total `0.481 s` (write `0.173 s`, gateway `161.964 ms`, ack `97.666 ms`, readback `64.190 ms`); restore total `0.438 s` (write `0.166 s`, gateway `153.742 ms`, ack `90.198 ms`, readback `63.445 ms`) | `4291b2dd-a7ff-4b7c-8443-46ad5f4a1752` / ended_after_physical_restoration |
| Feed-in mode 1 / 100 W | `[1,1]` | `[0,0]` | apply total `0.564 s` (write `0.124 s`, gateway `115.246 ms`, ack `51.997 ms`, readback `63.097 ms`); restore total `0.355 s` (write `0.133 s`, gateway `117.883 ms`, ack `53.355 ms`, readback `64.429 ms`) | `54678d5a-5fa8-49af-a23b-371e6b45b0d2` / ended_after_physical_restoration |

All eight physical writes had `result_classification=verified_readback`,
`modbus_acknowledgment=true`, no Modbus exception, exact immediate readback
match and persisted verification/timing evidence in the hash-chained physical
audit. Each session recorded `physical_restoration_sequence_completed` with
`restoration_verified=true`; all sessions are ended, no active authorization
file exists, and no unresolved restoration or uncertain physical write remains.
Immediate readback evidence for `0x1105/5` and `0x1023/2` is also persisted in
the production auxiliary evidence as `physical_command_verified_readback`.

### BMS readiness finding

The persistent "Limited — BMS unverified" indicator is from the broad
read-only readiness report (`/control-readiness`), which conservatively lists
unknown BMS permission/dynamic-limit/alarm-bit-28 and incomplete fault-map
coverage as `BLOCKED_BY_BMS`. It is **provisional display evidence, not an
active protection condition and not a command-preflight failure**: every
successful command preflight was `READY_FOR_EXPLICIT_PHYSICAL_COMMAND` with no
blockers, fresh electrical/fault/BMS evidence, zero BMS protection bits and
unresolved alarm bit 28 preserved as a warning. Protections were not weakened.

### Historical preparation-only audit session

The old `in_progress` audit row `f3beadf8-61d7-4bc0-8c4e-fe56d0933703`
(2026-12-17) was reviewed read-only: it contains only preparation events
(session requested, proposal updated, review), **zero physical commands and
zero physical audit events**, with `physical_transmission=false` and no
matching recovery snapshot. It is not an active session or unresolved
restoration; its historical audit rows and hash chain were left untouched.

### Remote on/off `0x1104/1` increment (gateway read/write rules deployed; no physical write)

The remote on/off mechanism is implemented behind an explicit `remote_on_off`
opt-in, exact gateway rule gating, preflight, immediate-readback persistence,
audit, ordered restoration and standalone recovery. On 2026-12-18 the reviewed
read-only path was deployed: gateway read intervals `34 → 35` with exact
`0x1104/1` FC03 interval, ARI diagnostics candidate9 → candidate10, and
production monitor revision `4a05da8bafe4754e837f45681430988293caf513`; fresh
persisted ARI acquisition returned `[1]` (`power_on`) with `remote1_mask
0x000FFFFFFFFF0FFF`; Labor remained candidate8/read-only/unchanged in that
earlier increment (superseded by equal operator access 2026-12-21). On
2026-12-18T18:22:24Z the exact `0x1104/1 {0,1}` FC16 rule and matching gateway
source patch were deployed after explicit owner approval. Read-only
authenticated status verified exactly 6 command rules (all five prior rules
preserved), 35 read intervals, unchanged serial/auth/ownership, no quarantine.
Production capability reports `gateway_capability_available=true`,
`gateway_capability_status=verified_supported`, and explicit
`remote_on_off` opt-in `available=true`/`offered=true`; fresh post-deployment
ARI readback `18:23:28Z` is `[1]`. That 2026-12-18 increment performed no
physical write. On 2026-12-19 the separately authorized ARI Self-use
commissioning session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa` completed the
single `1→0→1` sequence with exact readbacks, expected fault 162 only while
stopped, fault clearance after restore, return to grid-connected state 2, and
a completed session with no unresolved restoration; the control is now
explicit-opt-in commissioned for ARI and exposed with normal Inverter AC
controls. Backups, diffs, checksums, staged validation and `rollback.sh` remain
in the owner-only `remote-on-off-write-deploy-20261218T182224Z` directory. See
[remote on/off 0x1104 control](research/remote-on-off-0x1104-control.md),
[commissioning readiness and deployment plan](research/remote-on-off-0x1104-commissioning-plan.md)
and `docs/research/control-coverage-and-latency.md` for full evidence and
remaining other-mode/device restrictions.

## 9. Software capability completion update (2026-12-21, offline only)

See [control capability completion](control-capabilities-completion.md). The
exhaustive audit inventory, firmware-semantic interpretation, five outstanding
question resolutions, independent disabled-by-default supervised regulation
proposals and reproducible configuration profiles are implemented and
offline/bench tested. The recent live Emonio Viewer/device integration was
removed by the independence correction; no Emonio configuration or background
task remains. No new physical execution authority was
granted, no production service/gateway/config was changed, and all previously
blocked functions remain blocked with explicit reasons.


## 10. Capability completion Viewer integration (2026-12-21)

The integrated Viewer now exposes the capability audit/maturity matrix,
configuration profiles (save/inspect/compare/advisory reproduction plan) and
independent EMS advisory proposal inspection. The live Emonio measurements
strip/provenance drawer and localhost Viewer API/CSV source were removed so
SOFAR Monitor remains standalone; the compact SOFAR dashboard layout is
restored. All new surfaces are read-only/preparation only; no new physical
command was commissioned or enabled. Exact outstanding
blockers remain visible for unresolved manufacturer-supported functions
(watchdog, ramp/response, PCC bias/purchase/source, Peak Shaving/TOU/timed,
SVG, per-phase, Self-use deadband), and Extended Passive/Unbalanced Support
remain blocked. Operator control is independently configurable for both ARI
and Labor (`V120005`/`01.36` and `V112351`/`01.08` command profiles); Labor is
no longer restricted to read-only by installation identity, and no ARI physical
commissioning evidence is inherited. See
[control capability completion](control-capabilities-completion.md) §9 and
[EMS](ems.md) §18.
