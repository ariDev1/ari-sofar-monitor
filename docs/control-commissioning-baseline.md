# Inverter control software commissioning baseline

Status: 2026-12-18, branch `research/external-energy-management`, base revision
`8745ad5` plus the focused stability/capability changes described below.
This is the authoritative software-commissioning baseline for systematic
electrical research at ARI and Labor. It is **not** a write allowlist. No
physical Modbus command, gateway deployment/restart, authorization file or
production permission change was performed during this work.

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
| Power factor target `0x1109` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; Passive unverified | **No** | **No** | Software-ready, untested. Run bounded PF procedure below. |
| Active output limitation `0x1106` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; Passive unverified | **No** | **No** | Software-ready, untested. Run bounded output-limit procedure below. |
| Active input limitation `0x1107` in `0x1105/5` | Yes | Yes (same five-word rule) | Self-use `0` applicable; Passive unverified | **No** | **No** | Software-ready, untested. Run bounded input-limit procedure below. |
| Feed-in limitation `0x1023/2` | Yes | **Yes — deployed `0x1023/2` rule verified read-only 2026-12-18** | Self-use `0` applicable; Passive unverified | **No** | **No** | Ready for supervised commissioning; no gateway redeploy needed. Fresh persisted read `[0,0]` observed; run bounded procedure. |
| Unbalanced Support `0x1038/1` | Legacy scope/implementation retained | Yes (`0x1038/1 {0,1}`) | Self-use `0` applicable; Passive unverified | **No** — one supervised ARI write rejected with Modbus exception `0x04`, unchanged | Not applicable (unchanged) | Not commissioned. Resolve device/firmware/installer/state cause before any retry; do not sweep. |
| Extended Passive `0x1187/10` (`0x118D`/`0x118F`) | Yes | **Prepared, not deployed**; withheld | Passive only; applicability documented but withheld | **No** | **No** | Requires resolution of `0x118D`/`0x118F` sign/scope and ten-word FC16 grouping/order, gateway rule deployment and explicit scope. |
| Passive watchdog `0x1184/2` + `0x1185/1` | Read-only only | No write rule | Passive only | **No** | Preserved | No write procedure. Action-1 and watchdog reset/fallback semantics unresolved; keep stored `0/0`. |
| PCC purchase `0x106A/1`, `0x106B/1`; bias `0x1069/1` | Display only | No write rule | Unverified | **No** | Not modified | Mask declares unsupported; `0x1069` strictly read-only calibration. No procedure. |
| Peak Shaving `0x1110=4`, `0x1130–0x1135` | Display/matrix only | No write rule | Unverified | **No** | Not modified | Parameters unread/conflicting/mask-unsupported; not offered. Needs read-only acquisition and semantics first. |
| TOU `0x1110=1` / timed `0x1110=2`, `0x1112`, `0x1113–0x112F` | Display/matrix only | No write rule | Unverified | **No** | Not modified | Rule/selector semantics not acquired; not exposed. |
| Remote on/off `0x1104/1`; SVG `0x110C/1`; ramp `0x110A`, response `0x110B` | Display/research only | No write rule | Unverified | **No** | Not modified | `0x1104` not electrical isolation; `0x110C` mask-unsupported; `0x110A` units/grouping conflict. |
| Per-phase active/reactive setpoints / future mechanisms | None documented | None | None | **No** | Not modified | No validated API found. Requires manufacturer/evidence validation before implementation; Unbalanced Support is not a per-phase power target. |

Capability responses (`control_capabilities` / `capabilities` / `manual_research`)
now expose `physical_command_verified`, `restoration_verified` and
`restoration_verification_status` per command and function in addition to
`software_implemented`, gateway capability, mode applicability, physical
commissioning and active authorization. Explicit device commissioning alone
never marks a function physically verified or restored.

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
- [ ] Physically command-verified and restored — **pending supervised
      procedure below**.

**Active output limitation (`0x1106` in `0x1105/5`)**
- [x] Implemented and gateway-supported in reviewed Self-use scope.
- [x] Mode compatibility Self-use; Passive unverified.
- [ ] Physically command-verified and restored — **pending supervised
      procedure below**.

**Active input limitation (`0x1107` in `0x1105/5`)**
- [x] Implemented and gateway-supported in reviewed Self-use scope.
- [x] Mode compatibility Self-use; Passive unverified.
- [ ] Physically command-verified and restored — **pending supervised
      procedure below**.

**Feed-in limitation (`0x1023/2`)**
- [x] Implemented behind explicit opt-in and capability gate; modes `{0,1}` only.
- [x] Deployed gateway read interval/rule — **verified read-only**
      (`command_write_rule_count=5`, exact `0x1023/2` rule mode `[0,1]`, power
      `[0,500]` W, `allowlist_interval_count=34`; gateway healthy). Do not redeploy.
- [x] Fresh ARI `0x1023/2` persisted readback `[0]`/`[0]` (disabled, 0 W)
      observed `2026-12-18T16:39:09Z` (Labor same). Exact gateway pre-write
      readback remains mandatory per command.
- [ ] Physically command-verified and restored — **pending supervised
      procedure below**.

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
* **Gateway reconnect/capability refresh.** The read-only `/v1/status` probe
  caches successful results for 5 s but transient failure/unauthorized/HTTP
  results for only 1 s, so a gateway reconnect/deployment is observed promptly
  without continuous probing. All writes still require exact deployed-rule
  verification before serial transmission.

No faults were injected into the live inverter; all negative/uncertain cases
use synthetic clients/fixtures.

## 5. Comfortable operator workflow

The normal panel keeps the workflow: select inverter → authorize session →
choose and verify operating mode → see compatible controls → adjust and press
Apply → receive concise verified-readback confirmation → continue or Restore &
finish. Requested, transmitted and physically verified values remain visually
distinct; mode-incompatible/uncommissioned functions stay in the collapsed
Commissioning section; detailed protocol, raw readback, preflight, verification
record, timing and audit evidence remain in Diagnostics. Normal refusal text
stays concise and ends with “No write sent.”; exact status codes/blockers stay
in Diagnostics/audit.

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
   allowlist intervals. Latest persisted ARI/Labor `0x1023/2` readback is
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

### 7.7 Future validated mechanisms

Watchdog/fallback (`0x1184`/`0x1185`), PCC purchase (`0x106A`/`0x106B`), PCC
bias (`0x1069` read-only calibration), Peak Shaving (`0x1110=4`,
`0x1130–0x1135`), TOU/timed modes and rule blocks, remote start/stop
(`0x1104`), SVG (`0x110C`), ramp/response (`0x110A`/`0x110B`) and per-phase
setpoints require documented semantics, reviewed readback/mask evidence,
implementation and separate authorization before a procedure can be written.
They remain display/read-only research inventory; no write route is offered.
