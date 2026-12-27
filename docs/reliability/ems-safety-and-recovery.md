# EMS Safety, Readiness and Recovery — Phase 8.2A

Status: **source implementation and isolated synthetic validation only**,
2026-12-26. No production code/configuration/service/database/device was
changed, no physical command was transmitted, and no production deployment or
restart was performed. Automatic dual-PCU remains disabled.

Related documents:

- [Production reliability audit](production-readiness-audit.md)
- [Measurement integrity audit](measurement-integrity-audit.md)
- [Reliability acceptance plan](reliability-acceptance-plan.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Backup and recovery plan](backup-and-recovery-plan.md)
- [Achieved validation record](phase8-2a-validation.md)
- [Findings register](findings-register.md)

## 1. Corrected execution state model

`active_regulation` is true **only** when the persisted/current execution state
is `active_regulation` and a valid original restoration obligation exists.
Transitional states are never represented as verified active regulation.

```mermaid
stateDiagram-v2
    [*] --> monitoring
    monitoring --> starting: Start EMS (explicit action)
    paused --> starting: Start EMS
    manual_ownership --> starting: Start EMS (ownership handover)
    fault --> starting: Start EMS (fresh preflight)
    starting --> fault: preflight blocked / persistence failed
    starting --> activating: fresh preflight + original snapshot persisted
    activating --> active_regulation: change-only write verified + persisted
    activating --> fault: verified activation failure
    activating --> recovery_required: uncertain/unverified write
    active_regulation --> active_regulation: supervision verified unchanged
    active_regulation --> communication_lost: communication failure
    active_regulation --> recovering: inverter state transition
    active_regulation --> manual_ownership: external change / manual takeover
    active_regulation --> fault: preflight/protection/authorization/persistence failure
    active_regulation --> communication_lost: transient evidence/mask degradation (bounded, no write)
    communication_lost --> active_regulation: complete coherent fresh matching evidence + valid leases + obligation
    communication_lost --> fault: limit exceeded / ownership conflict / obligation missing / confirmed safety mismatch
    communication_lost --> recovering: confirmed state transition observed (missing operating state never counts)
    recovering --> active_regulation: fresh preflight + change-only verification
    recovering --> fault: preflight/budget/persistence block
    active_regulation --> restoring: Stop & Restore
    paused --> restoring: Stop & Restore
    manual_ownership --> restoring: Stop & Restore
    communication_lost --> restoring: Stop & Restore
    fault --> restoring: Stop & Restore
    recovery_required --> restoring: Stop & Restore after reconciliation (restoration_failed)
    restoring --> monitoring: final readback verified + obligation cleared
    restoring --> recovery_required: failed/uncertain restoration / crash
    active_regulation --> paused: Pause EMS (no settings change)
    active_regulation --> manual_ownership: Manual Control handover
    active_regulation --> recovery_required: uncertain write
    fault --> recovery_required: unresolved write / corrupt state / restoration failure
    recovery_required --> paused: read-only reconcile confirmed
    recovery_required --> monitoring: restoration reconciliation matches original
```

### Restart normalization matrix

| Persisted state at restart | Normalized state | Behavior |
|---|---|---|
| No state file (fresh install) | `monitoring` | Clean initial state; no physical action |
| `monitoring`, `paused`, `manual_ownership`, `fault`, `recovery_required` | unchanged | Ownership cleared; no automatic writes/restore |
| `starting` | `recovery_required` | Restart during startup; explicit read-only reconcile before new operations |
| `activating` | `recovering` | Fresh preflight/change-only recovery; no blind replay |
| `active_regulation`, `communication_lost`, `recovering` | `recovering` | Fresh preflight/change-only recovery; original obligation preserved |
| `restoring` | `recovery_required` + `restoration_failed` | No automatic retry; read-only reconcile or fresh-preflight Stop & Restore required |
| supervised commissioning active/transitional | `fault` | No automatic recovery/reactivation; fresh explicit authorization required |
| Any state with persisted `inflight_write` marker | `recovery_required` + `unresolved_write` | Conservative read-only reconciliation; no blind retry |
| Unknown persisted state value | `fault` | Fail closed, explicit blocker |
| Corrupt/empty/truncated/checksum-mismatch/device-mismatch state | `recovery_required` | Corrupt evidence preserved; new physical operations blocked until explicit corruption recovery |
| Existing valid original snapshot without state digest | `recovery_required` + `restoration_failed` | Adopts orphan obligation fail-closed; explicit read-only reconcile/Stop & Restore |

## 2. Authoritative readiness contract

The controller publishes `GET /v1/execution` using the authenticated read-only
status API. Local acquisition's automatic PCU gate consumes only this contract;
an `autonomous_control` lease or a fresh publication alone is never enough.

Key fields of `ems_controller_execution_v1`:

- `state`: must be exactly `active_regulation`.
- `active_regulation`: true only for verified active state; false for
  `starting`, `activating`, `restoring`, `recovering`, `fault`, etc.
- `regulation_confirmed`: requires verified active state, fresh healthy
  supervision, valid authorization, held ownership, valid normal restoration
  obligation, and no unresolved/restoration-failed/corrupt/persist-failed state.
- `optional_operation_readiness` (`ems_optional_operation_readiness_v1`):
  `ready`, `blockers`, `state`, `active_regulation`, `regulation_confirmed`,
  `authorization_valid`, `ownership_held`, `ownership_mode`, `owner_id`,
  `generation`, `supervision`,
  `last_successful_supervision_at`, `supervision_max_age_s`,
  `normal_restoration_obligation_present`, `recovery_obligation_present`,
  `unresolved_write`, `restoration_failed`.
- `supervision`: `healthy`, `fresh`, `age_s`, `max_age_s`, last successful
  supervision/execution-verification/ownership-renewal/communication-failure
  timestamps and blockers.
- `status_publication`: publication freshness (`fresh`, `stale`, `age_s`,
  `max_age_s`) **separate** from execution-status evaluation freshness
  (`execution_status_evaluated_at`, `execution_status_evaluated_age_s`,
  `execution_status_max_age_s`, `execution_status_fresh`,
  `execution_status_stale`, `execution_status_stale_reason`,
  `execution_status_source`).
- `authorization.valid`, `ownership.held/mode/owner_id`, `unresolved_write`,
  `recovery_required`, `restoration_required`, `restoration_failed`.

### Readiness invariants

1. **Normal restoration obligation vs recovery obligation:** an outstanding
   `restoration_required=true` obligation is normal while autonomous regulation
   is verified and is explicitly allowed. A failed/unresolved/corrupt recovery
   obligation (`unresolved_write`, `restoration_failed`, `recovery_required`,
   missing original obligation) blocks optional physical operations.
2. **Failure is fail-closed:** missing, stale, mismatched, transitional,
   unauthorized, unresolved, corrupt returns `ready=false` with explicit
   blockers.
3. **Freshness is not spoofed:** publication refresh preserves the true
   execution-status evaluation timestamp/monotonic timestamp and reports it
   separately; the local readiness evaluator independently checks serialized
   `evaluated_at`, `published_at`, and `execution_status_evaluated_at` against
   its own clock with bounded skew/age and rejects age/timestamp inconsistency.
4. **Binding to the held lease:** the evaluator requires the controller
   ownership `owner_id` and generation to match the locally held
   `ems-autonomous:<device>:<generation>` lease. A different generation/owner
   fails closed.
5. **No new serial acquisition owner:** local acquisition remains the only
   scheduled serial reader; the controller's readiness endpoint is a
   loopback-only authenticated read, and protected command transactions still
   pause/drain/revalidate through the existing ownership mechanism.
6. **Background cache, no acquisition-lock HTTP:** the local owner refreshes
   controller readiness in a single bounded background thread (real client
   only; default 0.20 s cadence, 0.50 s maximum cache age, 1.0 s request
   timeout). Acquisition cycles perform only an in-memory cache check; stale or
   missing cache fails closed. Pre-dispatch new target selector writes require
   a fresh cache result; restoration/recovery steps do not require healthy EMS
   regulation, preserving the independently authorized selector-restoration
   path.
7. **Viewer independence:** none of the readiness contract depends on a
   Workstation/Viewer being online.
8. **Timestamp integrity (Phase 8.5A):** snapshot blocks, partial-mask
   on-demand fallback responses and direct on-demand responses require a
   timezone-qualified `response_received_at` that is non-future and within
   `max_age_s`; snapshot `generated_at` must be valid/non-future and optional
   `request_started_at` must not be malformed, future or after the response.
   Missing, malformed, timezone-naive, stale, future or inconsistent-age
   evidence fails closed at the read client and again at downstream
   preflight/supervision with explicit `invalid_evidence`/`stale_evidence`
   blockers; no write is transmitted and any existing restoration obligation
   is preserved. On-demand responses must also echo the exact generated
   `request_id`, requested `address`/`quantity`, and local-acquisition
   provenance `device_id`/`gateway_session_id`; partial-mask fallback binds
   those fields to the pinned snapshot's device and gateway session, and
   missing/mismatched identity fails closed as `invalid_response` without
   accepting raw words. Direct legacy gateway FC03 reads remain separate from
   this snapshot/on-demand contract.
   Per-boot write budgets retain an exact guaranteed restoration reserve for
   the captured original restore plan: normal autonomous writes are refused
   before dispatch with `write_budget_reserved_for_restoration` rather than
   consuming slots needed by explicit `Stop & Restore`. Restoration planning
   (Phase 8.7D) simulates each intermediate step: original mode 0 with current
   mode 0 and a differing Passive schedule orders mode 3 -> schedule -> mode 0
   so final readback verifies the original mode and schedule; supported
   original/current mode and matching/differing schedule combinations retain
   the exact plan count (bounded by three writes). The restoration reserve is
   computed from the captured original profile and the normal Fixed Passive
   target profile; explicit `Stop & Restore` prechecks remaining per-boot
   slots and authorization commands against the actual steps planned from the
   currently observed state before its first write, so an externally changed
   state needing more than the reserved budget fails closed without partial
   restoration. The authorization
   `max_commands` limit preserves the same reserve: normal commands that
   would consume reserved authorization slots are refused before dispatch with
   `authorization_command_limit_reserved_for_restoration`, and explicit
   `Stop & Restore` prechecks remaining per-boot slots and authorization
   commands before its first write so insufficient budgets fail closed without
   partial restoration. Zero-write
   change-only/restart recovery performs no physical write and does not
   increment `restart_recovery_writes`; that counter advances only by actual
   physical recovery writes and cannot block a verified matching recovery.
9. **Transient evidence degradation (Phase 8.6):** temporary capability-mask
   reacquisition and missing/stale communication evidence remain bounded
   recoverable degradation rather than an inverter transition or immediate
   terminal fault. Preflight pins one coherent local-acquisition snapshot
   generation across snapshot-derived masks and blocks; explicit partial-mask
   on-demand reads may complete in the same or a later acquisition cycle while
   that snapshot session stays pinned, subject to the same timestamp/freshness
   checks. Mixed snapshot generations, missing/unknown generations, or
   on-demand evidence older than the pinned snapshot reject
   (`evidence_generation_incoherent`). Missing operating state is never
   interpreted as an inverter transition. Degradation suspends writes,
   reports `active_regulation=false`/`regulation_confirmed=false`, retains
   ownership, restoration obligations and write counters, and resumes
   automatically only after complete coherent fresh matching evidence.
   `communication_loss_limit` bounds consecutive degradation; exhaustion and
   confirmed safety/configuration failures remain terminal `fault` and
   release ownership.
10. **Timeout/action 0/0:** unchanged; Passive timeout/action is never written.
   Loss of software supervision may leave the inverter at previously applied
   physical settings because no firmware fallback is assumed. Independent
   electrical shutdown remains the out-of-band safety backstop.

## 3. Ownership, supervision and PCU selector recovery

- Local ownership and gateway command ownership use the existing
  `autonomous_control` lease and exact gateway rules; no wrapper bypasses,
  broadens or duplicates ownership.
- On any restart, persisted live ownership flags are cleared; recovery must
  acquire fresh local and gateway leases.
- Healthy supervision renews ownership and records the renewal timestamp.
  Communication-loss recovery renews/verifies local+gateway ownership on every
  attempt and again immediately before returning to `active_regulation`;
  conflict yields to manual ownership (`manual_ownership`), missing/expired
  gateway lease fails closed (`fault`/`fault`/blocker).
- Supervision exceptions are no longer swallowed. The controller emits an
  error event, calls `execution.record_supervision_failure()`, sets `fault`,
  releases ownership best-effort, and persistence fails closed.
- Automatic dual-PCU startup and runtime prerequisites require all of:
  correct autonomous ownership with valid generation; confirmed fresh
  `active_regulation`/`optional_operation_readiness`; valid authorization;
  fresh essential/protection evidence; unchanged verified profile
  `3/0/100/400` and timeout/action `0/0`; decoded active fault/BMS/current-limit/
  temperature/firmware eligibility (bit-28 low-temperature indication allowed
  only under shared documented policy); no unresolved write/recovery/failed
  restoration; selector baseline/module identity; and bounded-trial or explicit
  continuous-mode authorization.
- **Uncertain selector target write:** a definite pre-transmission refusal
  (`serial_write_attempted=false`, `outcome_unknown=false`) never consumes a
  restoration write; a fresh readback `[1]` clears read-only after identity
  verification; an attempted/uncertain write with selector `[2]` permits the
  single reserved bounded restore write; unexpected selector states, exhausted
  restore budget, or uncertain restore write block with
  `selector_mismatch_requires_operator` or `restore_attempt_budget_exhausted`.
  Target select is never retried and authorized bounds are never exceeded.
- **Trial-ledger persistence failure:** stops new optional transactions but no
  longer suppresses active selector-2 capture, restoration or verification;
  the ledger error is tracked and emitted separately.
- **Corrupt state recovery:** `reconcile` with explicit
  `{"corruption_recovery": true, "confirm": true}` copies the corrupt
  `execution.json` to a new owner-only `execution.json.corrupt-<timestamp>-<pid>`
  evidence file, then writes a clean fail-closed state. If a valid original
  snapshot exists it becomes an explicit `restoration_failed` obligation for
  read-only reconciliation or fresh-preflight Stop & Restore; if no original
  snapshot exists the controller becomes paused with no physical write
  authority. Without the explicit acknowledgement, state stays corrupt and
  fail-closed.
- **Transient Stop & Restore read failure:** communication/read failure or
  missing timeout values is classified as `restoration_preflight_blocked`, not
  as a durable `restoration_timeout_action_mismatch`.

## 4. Persistent-state durability guarantees

- Schema: new state is checksummed v2
  (`ari_sofar_ems_controller_execution_v2`, canonical SHA-256 `state_checksum`);
  existing valid v1 state is accepted for migration and rewritten as v2 on the
  next persist.
- Absent file on a genuine first installation is clean/default; existing empty,
  truncated, invalid JSON, unsupported schema, wrong device, or checksum
  mismatch is corruption: corrupt bytes are preserved, an error event is
  emitted, state is `recovery_required`, and `_persist()` refuses to overwrite
  the corrupt file.
- Atomic replacement writes an owner-only temp file, fsync file, `os.replace`,
  and fsync parent directory; directory fsync failure propagates as a
  persistence failure.
- **Safety-critical persistence failure latch:** any `_atomic_json` failure
  sets `state_persistence_failed`, moves to `fault`, releases ownership, emits
  an error event, and blocks new operations/recovery/activation for the process
  lifetime (even if a later disk write succeeds). All supervision/recovery
  entry points check the latch; no active/verified transition is emitted while
  latched.
- **Durable pre-dispatch inflight marker:** before every physical command
  dispatch the controller persists `inflight_write` (register, expected/pre
  words, request id, nonce, phase, authorization digest) atomically. It is
  cleared only after verified immediate and fresh readback plus durable state
  persistence. A crash before dispatch, after dispatch before acknowledgement,
  after acknowledgement before readback, or after readback before final state
  persistence recovers conservatively into `unresolved_write` /
  `recovery_required`; read-only `reconcile(confirm=true)` is required and no
  automatic retry occurs.
- Original restoration snapshot remains a separate immutable
  `original-snapshot.json` with schema v1, owner-only permissions and SHA-256
  digest; it is never overwritten by a restart/manual session/desired-config
  update. Missing original with an active/digest obligation fails closed.
- Evidence/state files remain owner-only; recovery evidence files are new
  owner-only files and never overwrite existing evidence.

## 5. Operator-visible failure states and actions

| Condition | Status/blockers | Available action |
|---|---|---|
| `starting`/`activating`/`restoring` | `active_regulation=false`, state label keeps transitional name | Wait/observe; no optional PCU action |
| Stale supervision/publication | `regulation_confirmed=false`, `supervision_stale` or execution-status stale | Restore supervision freshness; optional PCU remains blocked |
| Ownership lost/manual takeover | `manual_ownership`, ownership not held | Explicit Return/Start or manual control priority |
| Communication lost / transient evidence degradation | `communication_lost` (or bounded `recovering` for restart recovery), writes suspended, regulation unconfirmed, timeout/action 0/0 noted | Automatic bounded recovery with lease renewal only after complete coherent matching evidence; manual override prioritized; limit exhaustion fails closed |
| Uncertain write | `recovery_required`, `unresolved_write` details | Read-only `reconcile` with confirm; never automatic retry |
| Restoration failure | `recovery_required`, `restoration_failed` + failure record | Read-only reconcile if matches original, or explicit fresh-preflight Stop & Restore |
| Corrupt state | `recovery_required`, `execution_state_corrupt`, evidence preserved | Explicit corruption recovery acknowledgement, then restoration reconciliation/Stop & Restore |
| Persistence failed | `fault`, `state_persistence_failed` latched | Stop/operator storage repair + restart; no writes while latched |
| Selector uncertain target/restore failure | PCU blocked reason `selector_mismatch_requires_operator` / `restore_attempt_budget_exhausted`; journal pending | Operator-supervised selector restoration within authorized bounds; no retry |
| Continuous automatic PCU without bounded trial | Config validation error unless explicit `continuous_mode=true` | Explicit bounded trial or documented continuous authorization; still disabled by default |

## 6. Compatibility, migration, deployment and rollback

### Mixed-version compatibility matrix

| Pair | Compatibility | Requirement |
|---|---|---|
| New gateway ↔ old/new local acquisition/controller | Compatible | Gateway protocol/rules/ownership unchanged; no config/rule changes required; selector rules remain disabled until separately authorized |
| New controller ↔ old Viewer | Compatible read-only | Additive fields; `active_regulation` is safer (false in transitional states); old Viewer can still display state labels |
| New controller ↔ old local acquisition | Read-only safe; **automatic dual-PCU unsafe** | Old local gate is lease-only and ignores new readiness contract; keep `[pcu_dual] enabled=false` until local acquisition is upgraded |
| Old controller ↔ new local acquisition | Fail-closed safe | New readiness client requires `optional_operation_readiness`/fresh execution; old controller lacks it so automatic PCU blocks |
| New local acquisition ↔ old controller | See above | No automatic selector operation until matching new controller is active |
| New local acquisition ↔ old/new gateway | Compatible | Only existing ownership/command endpoints; exact selector rule still separate approval |
| Workstation/Viewer offline | Compatible/required independence | Controller/local safety does not depend on Viewer or tunnels |

### Compatibility and migration requirements

- Controller `GET /v1/execution`/`/v1/status` remain additive
  `ems_controller_execution_v1`; new fields are additive. Existing tools that
  read `active_regulation` must understand it is now only true in verified
  active state (previously transitional states also true).
- Controller execution state v1 is accepted and migrated to checksummed v2.
  **Old controller binaries cannot parse v2 state.** Before any deployment,
  back up `execution.json` and `original-snapshot.json`; rollback to an older
  controller must restore the matching pre-upgrade `execution.json` (or keep
  writes disabled and recover via the preserved original snapshot) rather than
  letting old code silently reset to a clean default. Never delete
  `original-snapshot.json` during rollback.
- Local acquisition `[pcu_dual]` adds optional controller readiness endpoint/
  token/timeout/refresh fields and explicit `continuous_mode`; when
  `pcu_dual.enabled=false` (current production) none of the new fields/network/
  token reads are required. Existing local acquisition configs remain valid.
- Viewer proxy/panel remains compatible; status fields are additive and
  transitional states remain labelled distinctly.
- Gateway configuration/rules/tokens require no change for WP-01/WP-02; PCU
  selector authority remains separately disabled and unauthorized.

### Deployment ordering (future, separately authorized)

1. Back up controller `execution.json`, `original-snapshot.json`, local
   acquisition config/state/journals, viewer config and rollback bundle; verify
   complete backup capacity/readback first.
2. Deploy new controller first (additive API/state migration; keep execution
   writes/pcu dual disabled), verify `/v1/status` and `/v1/execution` report
   truthful `active_regulation=false`/blockers in non-active states and state
   file migrated with checksum.
3. Deploy new local acquisition (still `pcu_dual.enabled=false`), verify
   acquisition cadence/snapshot API unchanged and no readiness network calls
   while disabled.
4. Deploy Viewer/frontend if consuming changed status semantics; verify
   transitional states never show active regulation.
5. Do not enable automatic dual-PCU or issue any physical command as part of
   deployment. Future selector re-trial requires separate explicit
   authorization, gateway selector rule/token provisioning, bounded-trial
   config, and supervised acceptance with temporal first-write-after-activation
   verification.

### Rollback requirements

- Stop/restart policy must preserve original restoration obligation; rollback
  does not authorize automatic restoration.
- Restore pre-upgrade controller state file before starting old controller, or
  keep execution disabled; preserve corrupt/evidence files and original
  snapshot as evidence.
- Rollback local acquisition to prior build with `pcu_dual` disabled; no
  gateway changes needed.
- Verify no duplicate serial acquisition owner/lease and no unintended writes
  during rollback.

## 7. Remaining live acceptance requirements

Offline implementation does not establish production readiness. Remaining:

- Supervised/read-only 72 h and seven-day acceptance per
  [reliability-acceptance-plan.md](reliability-acceptance-plan.md).
- Verify actual controller `/v1/execution`/readiness integration over live
  loopback with production wall clock and concurrent status readers.
- Verify acquisition cadence and snapshot lock latency with `pcu_dual` enabled
  in synthetic/staging timing tests; production must remain disabled.
- Separate authorized bounded automatic dual-PCU re-trial proving first
  physical selector write strictly after fresh confirmed active regulation
  (including temporal ordering test), per-write durable audit (STG-04 remains
  open until separately approved), uncertain-target restoration failure
  injection, and restoration verification.
- Real inverter power-cycle/long communication-loss behavior with timeout/
  action 0/0 remains physically unverified.
- Complete backup/restore rehearsal and operational storage/network fixes from
  the roadmap remain separate work packages.
