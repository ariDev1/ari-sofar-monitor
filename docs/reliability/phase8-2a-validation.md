# Phase 8.2A Validation Record — EMS Safety, State Integrity and Recovery

Status: **implementation and isolated synthetic validation complete; not
deployed and not production verified**, 2026-12-26. No production service,
database, configuration, device, ownership, authorization or operating profile
was changed; no physical command or selector write was transmitted; no
production restart/deployment was performed.

Related documents:

- [Production reliability audit](production-readiness-audit.md)
- [Measurement integrity audit](measurement-integrity-audit.md)
- [Reliability acceptance plan](reliability-acceptance-plan.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Backup and recovery plan](backup-and-recovery-plan.md)
- [EMS safety and recovery design](ems-safety-and-recovery.md)
- [Findings register](findings-register.md)

## 1. Baseline and published commits

- Branch: `feature/autonomous-ems-controller`.
- Baseline HEAD at start: `0c0ff37` (clean working tree, local/remote in sync).
- Observed Workstation deployed revision: `0c0ff37`, manifest version `0.11.0`,
  schema v9, clean tree; previous deployment `b6c2333`. Monitor user service
  active/running with unit file state disabled (`auto_start=false`); token/
  config/runtime modes remained private. Deployment snapshot count 92 (~882 MB
  per recovery inventory; earlier audit observed ~912 MB after snapshot count
  changes). No production deployment was performed in this assignment.
- Omarchy/control side was assessed from retained evidence only (no network
  connection): trial final state showed automatic dual-PCU disabled
  (`pcu_dual=None`, gateway `pcu_telemetry.configured=false`, `rules=[]`),
  selector restored `[1]`, EMS `active_regulation` Fixed Passive `3/0/100/400`
  with timeout/action `0/0`, `write_count_boot=7`, original restoration
  obligation preserved and `restoration_verified=false`. Current live state is
  not assumed from historical evidence.
- Published commits:
  - `a01e794` — sanitized Phase 8.1 audit documentation and remediation plan
    (four `docs/reliability/` documents; no production code/config/evidence
    data).
  - `198d452` — Phase 8.2A WP-01/WP-02 EMS safety/state integrity/PCU readiness
    implementation and regression tests.
  - `94141c9` — WP-09/WP-07 non-destructive recovery inventory/capacity/
    manifest/restore-rehearsal tooling and synthetic tests.
  - Documentation commit for this record, `findings-register.md`,
    `ems-safety-and-recovery.md`, `backup-and-recovery-plan.md`, and audit
    count corrections (see Git log).

## 2. Containment and production boundaries

- Automatic dual-PCU remained disabled; no selector authority was added or
  enabled; no gateway rule/token/config was changed.
- EMS operating profile, ownership, authorization, original restoration
  snapshot, recovery evidence and autonomous Fixed Passive operation were not
  modified or restarted.
- Labor was untouched and remains read-only.
- No production Modbus/serial/network request, physical write, selector write,
  service restart/reload, deployment, config edit, DB write/checkpoint/
  compaction, backup creation, host reboot, firmware change or destructive Git
  operation was performed.
- Retained evidence and private technical material remain local/untracked;
  only sanitized docs/source/tests are committed.

## 3. Backup and recovery readiness (WP-09/WP-07 baseline)

Read-only assessment at 2026-12-26T14:04:58Z (live WAL fluctuates):

- Measurement DB `ari-sofar.sqlite`: 10,007,539,712 B, WAL 11,919,192 B,
  92.6% freelist (~9.27 GB reusable), mode 0644.
- EMS research DB: 3,171,586,048 B, 95.89% freelist, mode 0644.
- Control audit DB: 151,252,992 B, 0 freelist, mode 0644.
- System Log DB: 327,680 B + 2.42 MB WAL, mode 0644.
- Live SQLite total: ~13.35 GB; filesystem free: ~11.30 GB (~10.52 GiB, 96%
  used); conservative backup output ~13.35 GB; default reserve ~12.49 GB;
  required with reserve ~25.83 GB; shortfall ~14.53 GB (~13.53 GiB).
- No complete verified backup set exists; older same-filesystem backup ~12.26
  GB predates current trial/measurement DB; no backup timer/service exists.
- Recovery tooling now supports read-only inventory/permission audit,
  capacity refusal before destination creation, explicit complete-scope
  profiles (`workstation_viewer`, `omarchy_control`) / declared required roles,
  manifest provenance (application/deployment/dependency/venv/SQLite), WAL-aware
  SQLite online backup sets, integrity/hash/mode validation, and new-destination
  restore rehearsal. Incomplete manifests and no-hardlink filesystems fail
  closed. No production backup/rehearsal was executed.
- Remaining production recovery requirements: provision independent ~50–100 GB
  destination; inventory Omarchy live configs/state/journals/summaries/sessions/
  controller state/original snapshot/systemd units read-only; create complete
  verified set; rehearse restore to new paths; schedule backups/rotation and
  permission remediation under separate approval.

## 4. WP-01/WP-02 finding results

Every finding below addresses its original root cause with synthetic regression
evidence. All are **Offline verified** in `198d452`; deployment/live acceptance
is still pending and production is not changed.

| ID | Original severity | Root cause corrected | Correction | Validation (representative) |
|---|---|---|---|---|
| EMS-01 | P0 | PCU gate accepted ownership lease as EMS active proof; first selector write preceded activation | Authoritative `/v1/execution` readiness contract bound to owner/generation/authorization/obligation/fresh supervision; background bounded cache; pre-dispatch recheck; decoded safety value gate; explicit continuous/bounded authorization; restoration priority preserved | `test_pcu_phase8_2a.py` startup waits for confirmed EMS, first write timestamp after activation, pre-dispatch race refusal, real `/v1/execution` integration, background non-blocking cache |
| EMS-02 | P1 | Snapshot refresh stamped stale execution status as freshly evaluated | Separate publication vs execution-status evaluation timestamp/monotonic age/freshness; refresh preserves true execution evaluation time; evaluator cross-checks serialized timestamps/age | `test_ems_phase8_2a.py::test_snapshot_refresh_preserves_execution_evaluation_freshness`; `test_pcu_phase8_2a.py` timestamp spoof test |
| EMS-03 | P1 | Serial on-demand preflight held lock and widened lease-before-activation | Start/transfer/stop-restore/recovery preflight use coherent snapshot reader; protected command readback remains authoritative direct read; ownership released on blocked preflight | Snapshot preflight/stop-restore tests; supervised contention/readback proxy test |
| EMS-04 | P1 | `active_regulation` true for transitional/restoring states | True only for persisted active state with valid restoration obligation; explicit `regulation_confirmed`, transitional labels/blockers | Active flag matrix and optional readiness tests |
| EMS-05 | P1 | Restart during starting/restoring unnormalized/stuck | Deterministic normalization matrix for all persisted states; starting/restoring fail closed; supervised restart remains fault; unknown/corrupt fail closed; ownership cleared | Restart normalization matrix, supervised restart, corrupt/orphan tests |
| EMS-06 | P1 | Final restoration failure lacked durable record/bypassable by Start | Durable `restoration_failed`/`restoration_failure` on timeout mismatch, final readback failure, exception, crash-during-restoring; ownership release; Start/Transfer/Pause/Manual blocked; read-only reconcile or fresh-preflight Stop & Restore | Timeout/action, final readback, exception, bypass-guard tests |
| EMS-07 | P1 | Corrupt/state-load/persist failures failed open or silent | Checksummed v2 state; legacy v1 migration; corrupt bytes preserved and writes blocked; explicit corruption recovery; atomic temp/fsync/replace/dir fsync; persistence failure latch blocks all supervision/recovery/actions; durable pre-dispatch inflight marker crash windows | v1 migration, six corruption cases, persist failure start/active/comm recovery, inflight crash before/after dispatch, corrupt recovery/orphan tests |
| EMS-08 | P1 | Uncertain target selector write attached to module 2 blocked instead of bounded restore | Definite pre-transmission refusal differs from uncertain/attempted write; selector `[1]` verifies read-only, `[2]` consumes single reserved bounded restore; unexpected/exhausted/uncertain fail closed; no target retry | `test_pcu_phase8_2a.py` uncertain target apply/restore tests; no retry/budget assertions |
| EMS-09 | P2 | Supervision exceptions swallowed | Controller emits error and calls fail-closed supervision failure handler: state fault, ownership release, persisted event; no stale active publication | `test_ems_phase8_2a.py::test_supervision_exception_is_emitted_and_fails_closed` |
| EMS-10 | P2 | PCU prereqs checked only block freshness | Decoded fault/BMS/protection/alarm/firmware/temp/dynamic-limit eligibility required; bit-28 indication allowed only under shared documented policy | `test_pcu_phase8_2a.py` safety-value blocker/bit-28 policy tests |
| EMS-11 | P2 | No short-lived per-run auth; zero caps allowed unbounded switching | Explicit `continuous_mode=true` required for zero-cap enablement; activation mode/event/snapshot status exposed; production remains disabled | Config refusal/authorization event/snapshot status tests |
| EMS-12 | P2 | Communication-loss recovery skipped ownership renewal/active without lease | Renew/verify local+gateway leases every attempt and before active; conflict yields manual; missing/expired gateway lease fault; obligation required before active | Lease expiry, manual takeover, missing gateway lease, missing obligation tests |
| EMS-13 | P2 | Trial-ledger persistence failure blocked restoration | Ledger persistence error stops new transactions only, tracked/emitted, active pcu2 restoration/verification continues | Trial-ledger OSError injection tests |

## 5. Before/after execution-state and readiness semantics

- **Before:** `active_regulation=true` for `active_regulation`, `activating`,
  `starting`, `restoring`; publication refresh stamped reused execution status
  as freshly evaluated; PCU gate checked only lease/prefix/profile/freshness;
  restart during starting/restoring undefined; corrupt state silently reset
  default; persistence errors swallowed; no durable inflight marker; final
  restoration failure could be bypassed after lease expiry; uncertain target
  selector write required operator decision even with selector `[2]`.
- **After:** `active_regulation=true` only in verified active state with valid
  restoration obligation; `regulation_confirmed` and
  `optional_operation_readiness` are fail-closed; publication freshness is
  separate from execution freshness; PCU operations require fresh confirmed
  active regulation/owner generation/authorization/decoded safety values/
  obligation/recovery cleanliness; all restart states deterministic; corrupt
  state evidence preserved and explicitly recoverable; persistence failures
  latch fail-closed; pre-dispatch inflight marker conservatively recovers to
  read-only reconciliation; restoration failures durable/explicit; selector
  uncertain target `[2]` has one bounded reserved restoration path; trial
  ledger failure no longer suppresses restoration.

## 6. Deterministic failure-injection and safety-invariant results

Synthetic tests cover:

- Startup: delayed activation, lease-before-preflight, failed preflight,
  starting/activating/restoring states, stale supervision, fresh publication
  with stale execution, mismatched owner/generation, profile mismatch, missing
  protection, valid active with normal restoration obligation, restart with
  cached status, manual takeover/collision, controller unavailable/timeout,
  background readiness cache non-blocking.
- Runtime: loss of EMS readiness immediately before selector dispatch (including
  ready-at-cycle-start/no-longer-ready-at-dispatch race), authorization loss,
  ownership transfer/expiry, delayed supervision, communication timeout,
  gateway restart/missing lease, stale snapshots, clock advances, concurrent
  status reads, Viewer disconnect independence.
- Recovery: restart normalization for all persisted states; crash before
  dispatch, after dispatch/before ack, after ack/before readback, after
  readback/before durable persistence; crash during restoration; corrupt
  execution state (empty/truncated/invalid/wrong schema/wrong device/checksum);
  corrupt recovery evidence preservation; orphan original snapshot; disk-full/
  atomic replacement/fsync/persistence failure; expired authorization with
  unresolved restoration; restart with outstanding obligation; uncertain
  selector target `[2]`, definite pre-transmission refusal, uncertain restore,
  trial-ledger persistence failure; transient Stop & Restore read failure.
- Invariants verified: no automatic selector write before confirmed
  `active_regulation`; no transitional state reports active; fresh publication
  cannot mask stale supervision/execution; no unauthorized/no-retry uncertain
  command replay; unresolved/recovery/restoration obligation not silently
  cleared or bypassed; original snapshot not silently overwritten; manual
  takeover priority; no additional serial acquisition owner; recovery bounded;
  autonomous operation independent of Viewer; readiness background refresh never
  blocks acquisition cycle/snapshot lock.

## 7. Test commands and results

Executed isolated synthetic tests only (no production config/DB/device/network):

```text
.venv/bin/python -m py_compile src/ari_sofar/ems_controller/execution.py \
  src/ari_sofar/ems_controller/controller.py \
  src/ari_sofar/local_acquisition/ems_readiness.py \
  src/ari_sofar/local_acquisition/config.py \
  src/ari_sofar/local_acquisition/cli.py \
  src/ari_sofar/local_acquisition/owner.py \
  src/ari_sofar/local_acquisition/pcu_dual.py \
  src/ari_sofar/recovery.py src/ari_sofar/backup.py
```
Passed.

```text
.venv/bin/python -m pytest -q \
  tests/test_pcu_phase8_2a.py tests/test_ems_phase8_2a.py \
  tests/test_recovery_tooling.py \
  tests/test_pcu_dual_startup_gating.py tests/test_pcu_dual_acquisition.py \
  tests/test_pcu_dual_commissioning_validation.py \
  tests/test_shared_acquisition.py tests/test_ems_controller.py \
  tests/test_ems_autonomous_execution.py \
  tests/test_supervised_ems_commissioning.py \
  tests/test_ems_controller_viewer.py \
  tests/test_v092_backup_recovery.py tests/test_v092_measurement_integrity.py
```
**185 passed, 0 failed in 58.26 s** (final focused/integrated run after all
review corrections).

```text
scripts/test.sh component --base 0c0ff37
```
Compiled 16 changed Python files; documentation links ok (159 files, 854
links); selected 50 affected/control-safety test files; **685 passed, 1
existing multiprocessing fork DeprecationWarning in `test_modbus_rtu.py`, 0
failed in 200.03 s (3:20)**. No browser/full-release suite was run.

```text
scripts/test.sh focused tests/test_recovery_tooling.py
```
**7 passed, 0 failed** (isolated synthetic recovery tooling).

Documentation validation: `scripts/test.sh docs` passed (links ok, `git
diff --check` clean). Full release regression was not run (no operator
approval and not required for this focused change).

## 8. Independent review findings and resolution

A separate reviewer context inspected the actual integrated diff (not only the
implementation summary). Confirmed findings and resolutions:

1. **High — readiness HTTP synchronous inside acquisition lock every cycle.**
   Fixed by a bounded background readiness refresher thread with short TTL
   cache for the real client; acquisition cycles/pre-dispatch perform only
   in-memory cache/freshness/owner/generation checks; stale cache fails closed;
   tests prove a blocked provider does not block `run_cycle`.
2. **High — failed start/transfer communication loss auto-activated without
   original snapshot/obligation.** Fixed: permanent pre-activation preflight
   communication failure stays FAULT; supervision/communication recovery and
   optional readiness require a valid original obligation; added tests.
3. **Medium — corrupt state recovery dead-end/orphan original snapshot.**
   Fixed: explicit `reconcile({"corruption_recovery": true, "confirm": true})`
   preserves corrupt bytes as evidence and recovers into explicit restoration
   obligation (or paused/no-obligation); orphan original snapshots adopt a
   fail-closed obligation rather than being discarded; tests added.
4. **Medium — Stop & Restore read failure misclassified as timeout/action
   mismatch.** Fixed: transient read/communication failure returns
   `restoration_preflight_blocked` without creating `restoration_failed`;
   test added.
5. **Medium — recovery manifest validation allowed incomplete sets.** Fixed:
   explicit profiles/complete scope, fail-closed validation/rehearsal by
   default, capacity/profile preflight before destination creation; tests
   added.
6. **Low/Medium — manifest metadata lacked documented provenance.** Fixed:
   manifest and SQLite `.backup.json` metadata now record application version,
   deployment revision/ID/source, dependency and venv fingerprints, SQLite
   version and creation time; tests assert.
7. **Low/Medium — persistence-failure latch not enforced by recovery and marker
   written after state.** Fixed: persistence failure always sets fault/releases
   ownership/emits; all supervision/recovery/action entry points check latch;
   removed misleading post-write marker; tests cover recovery/comm-loss
   persistence failure.
8. **Low — evaluator trusted controller-supplied ages without timestamp
   cross-check.** Fixed: evaluator now independently checks serialized
   `evaluated_at`, `published_at`, `execution_status_evaluated_at`, future skew
   and age/timestamp consistency; spoof tests added.
9. **Low — audit/roadmap/register counts stale.** Fixed: summary counts
   reconciled to per-finding headings **P0 1, P1 21, P2 28, P3 8**; MI-08
   correctly P2; register states/commits/evidence updated.
10. **Low — missing/weak regression coverage.** Added real controller
    `/v1/execution` → evaluator integration test, predispatch TOCTOU race test,
    failed-start auto-activation test, Stop & Restore read-error test, corrupt
    recovery/orphan test, background cache non-blocking test, timestamp spoof
    test, manifest completeness/no-hardlink tests; tightened snapshot fetch
    count assertions.

Re-run after corrections: 185 focused/integrated tests and 685
component-selected tests passed, including revised supervised assertions; no
unresolved review finding remains.

## 9. Remaining lifecycle status and production acceptance

- Offline verified: EMS-01..EMS-13 (commit `198d452`), recovery tooling portion
  of WP-09/DEP-05 (commit `94141c9`); not deployment pending/verified because
  production deployment is explicitly not authorized here.
- Still Open: all other Phase 8.1 findings (MI, EN, ACQ, NET, RES, STG, DEP
  except DEP-05 investigated/tooling-only). No production readiness claim.
- Remaining exact production acceptance requirements: complete verified
  backup/restore rehearsal on independent storage; 72 h read-only observation;
  seven-day acceptance with staging restart/crash/backup drills; production
  deployment after explicit approval; supervised bounded dual-PCU re-trial only
  after separate authorization proving first physical selector write strictly
  after confirmed fresh active regulation and adding durable per-write audit
  (STG-04 still open); physical power-cycle/long-loss verification remains
  unproven.

## 10. Resource, timing and mixed-version implications

- Acquisition cycles with automatic PCU enabled perform no readiness HTTP I/O
  under the owner lock; background readiness refresher uses one bounded
  thread, default 0.20 s cadence, 0.50 s cache max age, 1.0 s request timeout.
  When `pcu_dual.enabled=false` (current production), no thread/network/token
  read is created.
- Pre-dispatch target writes require fresh cached readiness, ownership
  generation, decoded safety values and profile checks; restoration/recovery
  remains prioritized independently.
- Controller state v2 is checksummed; old binaries cannot parse v2, so rollback
  requires restoring pre-upgrade state or keeping writes disabled with
  original snapshot preserved. Recommended mixed-version order: gateway
  unchanged; controller new first; local acquisition new second; Viewer
  optional; automatic dual-PCU remains disabled until both controller and local
  acquisition are new and separately authorized/re-trialed.

## 11. Recommended next coordinated work package

**WP-03/WP-04 followed by WP-05/WP-08/WP-09/WP-10** as prioritized in the
roadmap: measurement attribution/provenance/mask/unit correctness (MI-01..MI-08)
and energy accounting correctness (EN-01..EN-07) are required before scientific
reliance on Viewer energy/PCU evidence; acquisition/API responsiveness and
audit/event/backup/deployment hardening follow. Keep electrical experimentation
suspended and automatic dual-PCU disabled until the safety, measurement, energy,
recovery and acceptance work packages pass.
