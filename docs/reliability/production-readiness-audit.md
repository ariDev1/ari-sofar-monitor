# Production Reliability Audit — Phase 8.1

Status: **read-only engineering audit, 2026-12-26**, baseline branch
`feature/autonomous-ems-controller`, commit `0c0ff37`, application version
`0.11.0`, database schema v9.

No production code, configuration, database, service, device or electrical
state was changed during this audit. No physical write, selector write, Modbus
request, service restart, deployment, compaction or full regression suite was
performed. Database and runtime checks used read-only SQLite/file metadata and
retained evidence.

Companion documents:

- [Measurement integrity audit](measurement-integrity-audit.md)
- [Reliability acceptance plan](reliability-acceptance-plan.md)
- [Remediation roadmap](remediation-roadmap.md)

## 1. Executive assessment

**The platform is not yet ready for dependable unattended 24/7 operation or
scientific measurement.** The core read-only acquisition path is substantially
stronger than the surrounding operational and control layers: essential and
protection cadence stayed fresh during the retained trials, raw-before-decode
persistence is implemented, gateway framing/timing/no-retry safeguards are
present, and selector restoration completed successfully. However, the audit
found confirmed safety-gate, recovery, measurement, energy-accounting, storage,
backup and deployment defects that are material enough to invalidate a
"production-ready" claim.

The most serious findings are:

1. **P0 safety-gate failure (EMS-01):** the automatic dual-PCU startup gate
   treated an `autonomous_control` ownership lease as proof of active EMS
   regulation. In the 2026-12-26 trial, the first physical selector write
   occurred **7.305 s before** EMS `active_regulation` was confirmed.
2. **EMS recovery/state integrity defects (EMS-02..EMS-13):** stale execution
   status can be published as fresh; transitional/restoring states report
   `active_regulation=true`; crash/restart during `starting`/`restoring` is not
   normalized; final restoration readback failure can enter
   `recovery_required` without a reconciliation record; execution-state load and
   persistence failures are not fail-closed.
3. **Measurement/attribution defects (MI-01..MI-08):** local acquisition
   bypasses capability-mask gating; shared-snapshot `/energy` sign semantics are
   wrong; inconsistent PCU selector brackets still publish selected-module
   values as fresh; Viewer projection discards snapshot provenance and decodes
   with the Viewer catalogue.
4. **Energy accounting error (EN-01..EN-07):** the 24.993 Wh trial result is
   explained exactly by summing 15 whole minute buckets over 899.76 s instead of
   the requested 873.73 s window. Coverage was capped at 1.0 and masked the
   boundary error.
5. **Operational readiness defects (STG/DEP/NET/ACQ):** the main evidence DB is
   10.0 GB with ~93% freelist while the filesystem has only ~11.3 GB free; there
   is no verified full-stack backup; shipped systemd templates contradict their
   example configurations; the boot launcher depends on the mutable working
   tree; the snapshot tunnel carries ~0.7 MB/s (~65 GB/day) because of repeated
   uncompressed full payloads and un-cursored polling; the Viewer process uses
   ~0.85 GB RSS with 1.0–1.8 GB peaks; and automatic PCU selector writes lack
   durable hash-chained per-write audit evidence (STG-04).

### Priority summary

| Severity | Count | Meaning |
|---|---:|---|
| P0 | 1 | Immediate safety-gate violation; keep affected physical path disabled and fix before any re-trial |
| P1 | 21 | High-severity safety, recovery, measurement, storage or availability defect |
| P2 | 27 | Moderate defect/risk requiring correction before unattended acceptance |
| P3 | 9 | Low-priority hardening, edge-case or evidence-methodology issue |

The exact finding counts by document are: production readiness 43
(EMS-01..13, ACQ-01..04, NET-01..05, RES-01..03, STG-01..07, DEP-01..11);
measurement/energy 15 (MI-01..08, EN-01..07); total 58 findings.
P3 items are evidence-backed but are not the reason for the overall verdict.

## 2. Deployed state and evidence base

### Workstation/Viewer host (read-only runtime inspection)

- Running deployment revision `0c0ff37`, manifest version `0.11.0`, clean
  working tree, schema v9; previous deployment `b6c2333` preserved.
- The monitor user service is active, but its unit file state is `disabled`
  (`auto_start = false`); user linger is enabled.
- Snapshot, controller and another tunnel user unit are enabled and active; the
  latter is enabled despite its own unit comment describing it as
  prepared/disabled pending approval.
- 92 immutable deployment snapshots retained under `.ari-sofar-runtime/`
  (about 912 MB).
- Private `config.toml`, EMS config, tokens and runtime state are mode 0600 or
  0700; however evidence databases and some sidecars/backups in the 0775
  repository directory are mode 0644/0664 (DEP-09).
- Main measurement DB `ari-sofar.sqlite`: 10,007,539,712 bytes, 93% freelist,
  WAL ~5.36 MB. EMS research DB: 3,171,586,048 bytes, ~95.9% freelist. Control
  audit DB: 151,252,992 bytes. System Log DB: 327 KB plus 1.83 MB WAL.
- Filesystem free space: ~11.3 GB (4.5%); retention warning is active.
- Viewer process RSS observed ~848 MB, with retained journal peaks of
  1.0–1.8 GB; continuous main-DB write rate measured ~2.1 MB/s.
- No verified `*.backup.json` backup of the main/EMS/audit/System-Log stores
  was found in the inspected locations; no scheduled backup timer/service was
  found.

### Omarchy/control side (retained evidence only; no network contact)

- Retained 2026-12-26 trial evidence is preserved in the local private evidence
  archive (not published in Git).
- Trial completed its own cap: 15 selector transactions / 30 physical FC16
  writes to `0x6044/1`, all acknowledged and readback-verified; selector
  restored and verified `[1]`; switching and authority disabled afterwards.
- EMS remained `active_regulation`, desired/actual `3/0/100/400`, timeout/action
  `0/0`, `write_count_boot=7`, restoration obligation preserved.
- Local acquisition direct loopback stayed healthy during the trial/tunnel
  incident (638/638 trial-window snapshots OK, 0 essential/protection stale,
  0 overruns). The interruption was in the workstation↔Omarchy WiFi/SSH tunnel
  path, not inverter/RS485/gateway.
- Automatic dual-PCU remains disabled in restored configuration; gateway
  `pcu_telemetry.configured=false` and no selector command rules remain.

## 3. EMS execution and safety findings

### Confirmed first-write ordering failure (evidence timeline)

| UTC time (2026-12-26) | Event |
|---|---|
| 13:09:51.868 | EMS supervision preflight blocked; ownership generation 20 released; state `fault` |
| 13:09:52.800 | EMS local/gateway `autonomous_control` lease acquired for Start |
| 13:09:54.603 | PCU startup probe ready; trial ledger starts |
| 13:09:54.736–13:10:10.756 | Published EMS status still `fault` / `active=false`; `overall=matches` because the stale execution view was displayed beside fresh config evidence |
| 13:10:00.654 | First selector precheck read `[1]` |
| **13:10:04.539–13:10:04.668** | **First physical selector write to module 2 acknowledged/readback verified** |
| 13:10:05.563 | Selector readback `[2]` |
| 13:10:08.629 | First PCU 2 electrical read (selector-2 exposure began) |
| 13:10:10.694 | Restore write to selector 1 acknowledged |
| **13:10:11.845** | **EMS emitted `autonomous_ems_activated`, state `active_regulation`** |
| 13:10:12.795 | Published status first showed `active_regulation` |

The first physical selector write preceded confirmed EMS active regulation by
**7.305 s**; selector-2 exposure on the first transaction was **6.026 s**
entirely before activation. This is a real defect, not an evidence artifact.

---

### EMS-01 — P0 — Confirmed defect

**Title:** Automatic dual-PCU startup/runtime gate accepts ownership lease as
proof of confirmed EMS active regulation.

- **Source:** `src/ari_sofar/local_acquisition/owner.py:1142-1219`
  (`_pcu_dual_prerequisites`), used at `owner.py:825-884`;
  `src/ari_sofar/local_acquisition/pcu_dual.py:806-883,1142-1181`;
  `src/ari_sofar/ems_controller/execution.py:3098-3128,3218-3261`;
  `src/ari_sofar/gateway/ownership.py:176-182,307-312,431-443`.
- **Evidence:** Trial event ordering above; the gate checks only active
  `autonomous_control` lease with `ems-autonomous:*` owner plus fresh
  blocks/profile. It never checks EMS execution state `active_regulation`,
  `overall_status`, activation verification, controller generation, or
  publication freshness. Gateway authorization also sees only the lease, so it
  allowed selector writes while EMS was still starting/faulted.
- **Consequence:** Physical selector switching can occur while EMS is
  starting, activating, faulted, communication-lost or restoring; the trial
  clock/budget is consumed under unconfirmed regulation; PCU module 2 can be
  exposed by a faulted controller.
- **Correction:** Require fresh, fail-closed controller-confirmed execution
  (`state == active_regulation` with completed activation/readback,
  overall/readiness matching, controller generation matching the lease) at
  startup and immediately before each new selector transaction. Do not infer
  activity from lease presence alone.
- **Regression coverage:** Extend `tests/test_pcu_dual_startup_gating.py` for
  lease-present with EMS states `fault`, `starting`, `activating`, `restoring`,
  `communication_lost`, stale publication and owner-generation mismatch; assert
  no trial arm/clock/no selector write until confirmed active.
- **Acceptance criteria:** Zero selector writes before fresh confirmed
  `active_regulation`; first-write timestamp is strictly after confirmation; all
  blocker/stale states fail closed and preserve restoration.
- **Deployment implications:** Keep `[pcu_dual] enabled=false`, gateway
  selector telemetry disabled, and require fresh authorization + supervised
  re-trial after fix. Currently disabled state is correct.

### EMS-02 — P1 — Confirmed defect

**Title:** Snapshot-refresh publication stamps stale execution status as freshly
evaluated.

- **Source:** `src/ari_sofar/ems_controller/controller.py:686-710` (line 709
  stamps `execution_status_evaluated_at` from the publication time),
  `controller.py:754-784` (reuses previous execution status).
- **Evidence:** During the trial, `source=snapshot_refresh` publications reported
  `fresh=true` and incrementing sequence while carrying the earlier `fault`
  execution status; after ~13:10:02 publication age grew to 9.1 s while still
  `fresh=true`.
- **Consequence:** Consumers using the documented freshness contract can trust
  stale execution state/active flags; stale `active_regulation=true` is
  possible after supervision failure or lock contention.
- **Correction:** Preserve the true execution-status evaluation timestamp and
  age separately; mark execution status stale/unknown when not freshly
  evaluated; do not present copied execution status as evaluated at
  publication time.
- **Regression coverage:** Controller refresh tests asserting
  `execution_status_evaluated_at` is unchanged and execution becomes stale;
  slow-supervision/action-lock test.
- **Acceptance criteria:** `fresh=true` applies only to fields evaluated at that
  time; stale execution state is explicitly stale/blocking.
- **Deployment implications:** Controller-only deploy; until fixed, do not treat
  `status_publication.fresh` as execution freshness.

### EMS-03 — P1 — Confirmed defect

**Title:** Start/restore/recovery preflight uses slow serial on-demand reads and
holds the execution lock, creating a long lease-before-activation window.

- **Source:** `src/ari_sofar/ems_controller/execution.py:1620-1626,1681-1691`,
  `3098-3128`, `4237`, `4306`, `3669-3670`; compare fast snapshot reader at
  `execution.py:4653-4655,4115-4116`;
  `src/ari_sofar/ems_controller/snapshot_client.py:231-279`;
  `src/ari_sofar/local_acquisition/owner.py:1649-1812`.
- **Evidence:** Lease acquired 13:09:52.800 and activation 13:10:11.845
  (19.04 s); Start/restore/recovery paths perform 16 sequential on-demand
  reads instead of using the validated snapshot reader. The trial's status
  publication stalled while execution held its lock.
- **Consequence:** Widens lease-active/unconfirmed window, delays emergency
  restore, and lets preflight evidence age across many seconds before dispatch.
- **Correction:** Use the coherent snapshot reader for read-only preflight and
  restoration/recovery planning in snapshot mode; reserve paused direct reads
  for the protected command transaction; if preflight fails, release/disable
  the lease unless activation completes.
- **Regression coverage:** Slow on-demand fake tests for start, stop-restore,
  recovery and communication recovery; assert snapshot reader use, bounded
  latency, continued publication and no lease held on blocked preflight.
- **Acceptance criteria:** Start/restore/recovery preflight bounded to snapshot
  cadence (~1–2 s, not N×poll); lease never active-but-unconfirmed for a
  material window; preflight timestamps remain fresh at dispatch.
- **Deployment implications:** Controller deploy with EMS-01/02; avoid
  restarting controller during `starting`/`restoring` until EMS-05 is fixed.

### EMS-04 — P1 — Confirmed defect

**Title:** `active_regulation` is reported true for transitional and restoring
states.

- **Source:** `src/ari_sofar/ems_controller/execution.py:4922-4928`.
- **Evidence:** The boolean includes `active`, `activating`, `starting` and
  `restoring`; UI/docs treat `active_regulation` as confirmed regulation.
- **Consequence:** Any consumer/gate using this field can pass before original
  snapshot capture, preflight, write verification or restoration completes.
- **Correction:** Make `active_regulation` true only in verified
  `active_regulation` state; expose transitional/restoring separately, or add a
  strict `regulation_confirmed`/`activation_verified` field.
- **Regression coverage:** Status API tests for every non-active state
  (starting, activating, restoring, fault, communication_lost, recovering,
  manual, paused, recovery_required).
- **Acceptance criteria:** Only verified active state reports true; all
  transitional/recovery states report false.
- **Deployment implications:** Controller API semantics change; coordinate
  Viewer/consumers and revalidate acceptance scripts.

### EMS-05 — P1 — Confirmed defect

**Title:** Crash/restart during `starting` or `restoring` is not normalized and
can leave a stuck/falsely active state.

- **Source:** `src/ari_sofar/ems_controller/execution.py:1350-1371` (restart
  normalization omits `STATE_STARTING` and `STATE_RESTORING`),
  `4049-4072`, `4381-4384`, `3616-3622`, `2999-3015`.
- **Evidence:** Both `start_ems` and `transfer_and_activate` persist `starting`;
  `stop_and_restore` persists `restoring`; supervision/recovery/start guards
  handle neither state. This is a deterministic static state-machine defect
  (not observed in the trial).
- **Consequence:** After crash during start, state remains `starting` with
  `active_regulation=true`, stale ownership flags and no recovery. After crash
  during restoration, state remains `restoring`, Stop & Restore is refused as
  invalid state and automatic recovery is skipped; Start may later reactivate
  over a partially restored state.
- **Correction:** Map both states to explicit fail-closed recovery on restart
  (`fault`/`recovery_required`/`recovering`), clear ownership, block Start/
  Transfer, preserve restoration obligation and make explicit restoration/
  reconciliation reachable; never blind-replay.
- **Regression coverage:** Restart tests with persisted state `starting`,
  `activating`, `restoring`; assert fail-closed state, false active flag,
  ownership reset, blocked Start/Transfer, explicit recovery path.
- **Acceptance criteria:** Every persisted state has defined restart behavior;
  no stuck non-terminal state; restoration obligation preserved/reachable.
- **Deployment implications:** Controller deploy; avoid killing controller
  during start/restore until fixed.

### EMS-06 — P1 — Confirmed defect

**Title:** Restoration failure paths can enter `recovery_required` without a
reconciliation record and be bypassed by Start after lease expiry.

- **Source:** `src/ari_sofar/ems_controller/execution.py:3692-3705` (timeout/
  action mismatch), `3775-3800` (final restoration readback failure),
  `3598-3604`, `4387-4394`, `2938-2959`, `2999-3030`, `3292-3310`.
- **Evidence:** Final readback failure sets `recovery_required` without
  registering an unresolved write or releasing ownership; timeout/action
  mismatch does not register unresolved state and releases only if acquired in
  that call. `reconcile` returns no-change when `_unresolved_write` is absent,
  while `start_ems`/transfer block only `active` state.
- **Consequence:** Operator can be stuck in `recovery_required` with no
  reconciliation path, or after lease TTL expiry can Start/Transfer over a
  failed/unverified restoration.
- **Correction:** Persist an explicit recovery/restoration failure record on
  every failure path, release ownership, make `_validate_ready`,
  `start_ems` and transfer refuse any recovery-required/non-terminal state,
  and expose a reviewed read-only reconciliation/fresh-preflight restoration
  path. Never automatic retry/bypass.
- **Regression coverage:** Final-readback failure and timeout/action mismatch
  tests asserting durable record, ownership release, Start/Transfer refusal,
  read-only reconcile and explicit restoration recovery.
- **Acceptance criteria:** `recovery_required` cannot be silently bypassed;
  explicit recovery path clears only after fresh verified readback; evidence
  preserved.
- **Deployment implications:** Controller safety fix before unattended
  operation; current active EMS restoration obligation must be preserved.

### EMS-07 — P1 — Confirmed defect

**Title:** Execution-state load and persistence failures fail open/silently.

- **Source:** `src/ari_sofar/ems_controller/execution.py:1422-1435`
  (`_load_state` returns default on missing **or corrupt/invalid/mismatched**),
  `1437-1450` (`_persist` swallows `OSError`), `1243-1278`, `2727`,
  `1472-1481`, `3007-3014`, `3052-3095`.
- **Evidence:** State file corruption/schema/device mismatch resets
  `unresolved_write`, restoration obligation, ownership and
  `supervised_attempt`; disk-full/permission/fsync failures are ignored.
- **Consequence:** Uncertain-write lockouts and restoration obligations can
  vanish; a supervised authorization could be reused for a second activation;
  unsafe state may exist only in RAM.
- **Correction:** Add integrity/schema checksum to execution state, distinguish
  absent first-start from corrupt state, fail closed to recovery on corruption,
  make safety-critical persistence failures visible/blocking, retain independent
  durable attempt/restoration markers.
- **Regression coverage:** Corrupt/truncated/wrong-schema state, unwritable/
  read-only state dir, write/fsync failure injection, repeated supervised
  authorization digest test.
- **Acceptance criteria:** No silent default on corrupt state; safety-critical
  persist failure blocks writes/activation; locks/obligations survive file
  damage/write failure.
- **Deployment implications:** Controller code/state-format change; back up
  state/original snapshot before deployment; keep writes disabled during
  upgrade.

### EMS-08 — P1 — Confirmed defect (static branch; not exercised in trial)

**Title:** Uncertain target selector write that moved the selector to module 2
is not automatically restored and blocks with
`selector_mismatch_requires_operator`.

- **Source:** `src/ari_sofar/local_acquisition/pcu_dual.py:1597-1615,1674-1689,
  1836-1857`.
- **Evidence:** Any failed `select_pcu2` result calls
  `_enter_capture_restore_failure(..., allow_restore=False)` regardless of
  `serial_write_attempted`/uncertain outcome. Recovery then refuses restoration
  if selector reads `[2]` because `restore_allowed is False` and
  `target_write_ok is not True`.
- **Consequence:** A timeout/lost response after a physically successful FC16
  can leave selector on module 2 indefinitely despite a reserved restoration
  write and available authority. Fail-closed, but restoration obligation not
  discharged.
- **Correction:** Distinguish definite pre-transmission refusal from
  attempted/uncertain write. After uncertain target write, fresh selector
  readback `[2]` permits the single reserved bounded restore write; `[1]`
  verifies completion read-only; require operator only for unexpected state or
  exhausted/failed restore. Never retry target select.
- **Regression coverage:** Tests for target `fail_after_apply_next` with
  selector 2, pre-transmission failure selector 1, unexpected selector change,
  and uncertain restore; assert exact `[2,1]` pattern and journal verification.
- **Acceptance criteria:** Uncertain target write with fresh readback `[2]`
  completes bounded restoration; pre-transmission refusal with selector `[1]`
  sends no extra write; unexpected states remain fail-closed.
- **Deployment implications:** Local acquisition fix before any re-enabled
  automatic dual-PCU trial.

### EMS-09 — P2 — Confirmed defect

**Title:** Execution supervision exceptions are swallowed with `except
Exception: pass`.

- **Source:** `src/ari_sofar/ems_controller/controller.py:480-484`.
- **Evidence:** Any exception in `execution.supervise()` is discarded; no event,
  blocker or stale marker is emitted.
- **Consequence:** Loss of lease renewal, protection monitoring or persistence
  can be invisible while publication appears healthy.
- **Correction:** Catch exceptions, emit an error event with category, mark
  execution/publication stale and fail closed (stop writes/handle ownership).
- **Regression coverage:** Inject execution exception; assert event, blocker,
  stale/non-active publication, no writes and ownership handling.
- **Acceptance criteria:** No silent supervision exception path; fail-closed
  visibility tested.
- **Deployment implications:** Controller deploy.

### EMS-10 — P2 — Confirmed defect

**Title:** PCU prerequisites check protection/BMS block freshness but not
protection/fault values or charging eligibility.

- **Source:** `src/ari_sofar/local_acquisition/owner.py:1142-1172` (freshness
  only), compare shared safety evaluation in
  `src/ari_sofar/ems_controller/execution.py:297-377,2780-2806`.
- **Evidence:** No active BMS protection word, unknown alarm bit, inverter
  fault word, current-limit or temperature-eligibility check in the PCU
  prerequisite path.
- **Consequence:** Selector switching can continue while protection/fault
  values are active as long as the blocks are freshly read and the lease exists.
- **Correction:** Add fresh decoded safety-value evaluation/controller safety
  blocker check to PCU startup and every new transaction; fail closed on
  unknown/missing values.
- **Regression coverage:** Active protection word, unknown alarm bit, active
  fault, inadequate current limit, low temperature; assert no selector action.
- **Acceptance criteria:** No automatic PCU action under active/unknown
  protection/fault/BMS blockers.
- **Deployment implications:** Local acquisition/controller coordination fix
  before re-trial; keep disabled.

### EMS-11 — P2 — Potential risk

**Title:** Automatic dual-PCU mode has no short-lived per-run authorization;
zero trial caps permit indefinite selector switching once enabled.

- **Source:** `src/ari_sofar/local_acquisition/config.py:525-605`;
  `src/ari_sofar/local_acquisition/pcu_dual.py:517-566`;
  `src/ari_sofar/local_acquisition/cli.py:96-107`; contrast manual
  commissioning authorization in `pcu_commissioning.py:171-360`.
- **Evidence:** Trial caps are optional; `enabled=true` with all zero caps
  creates no bounded ledger expiry, and ownership relies on config/token
  discipline rather than a per-run authorization artifact.
- **Consequence:** Accidental enablement could cause unbounded periodic physical
  selector writes without explicit expiry/budget or activation audit.
- **Correction:** Require positive bounded caps plus explicit continuous-mode
  acknowledgment/separate owner-only short-lived authorization; log activation
  and surface mode in status/config check.
- **Regression coverage:** Config tests rejecting enabled unbounded unless
  explicit authorized mode; activation audit/status tests.
- **Acceptance criteria:** Enabling selector writes is explicit, bounded or
  separately authorized and auditable; config alone cannot silently produce
  indefinite switching.
- **Deployment implications:** Keep disabled; decide policy before next trial.

### EMS-12 — P2 — Confirmed defect

**Title:** Communication-loss recovery skips lease renewal and can report
`active_regulation` with an expired/missing lease.

- **Source:** `src/ari_sofar/ems_controller/execution.py:4049-4076`,
  `4117-4142`, `4304-4364`; `config.py:179,500-502` (30 s default TTL).
- **Evidence:** `_supervise_communication_recovery` succeeds and sets
  `STATE_ACTIVE` without calling `_ownership_renew`; while communication is
  lost, slow sequential reads can outlast the 30 s lease.
- **Consequence:** State may claim active without authority; operator manual
  takeover may occur; recovery can take far longer than configured loss limit.
- **Correction:** Renew/verify or explicitly release ownership during
  communication loss; require fresh valid local/gateway leases and preflight
  before returning to active; use snapshot reader for recovery cadence.
- **Regression coverage:** Communication failure >30 s, manual takeover during
  outage, lease expiry; assert no active state without valid lease and bounded
  recovery.
- **Acceptance criteria:** No active state with missing/expired lease; recovery
  either reacquires fresh ownership or stays fail-closed/yields.
- **Deployment implications:** Controller deploy; coordinate with EMS-03.

### EMS-13 — P2 — Confirmed defect (condition-dependent)

**Title:** Trial-ledger persistence failure after selector-2 write can suppress
mandatory restoration.

- **Source:** `src/ari_sofar/local_acquisition/pcu_dual.py:568-583,656-674,
  1142-1147,1597-1617`.
- **Evidence:** `_trial_update` sets `self._blocked_reason =
  "trial_state_persist_failed"` on `OSError`; `next_action` returns `None`
  before recovery phase whenever `_blocked_reason` is set.
- **Consequence:** A disk/full-write error on trial accounting after a physical
  target write leaves selector at 2 and delays automatic restoration until
  process restart/operator action.
- **Correction:** Separate "stop starting new trials" from mandatory
  restoration/recovery. Once a selector write was attempted, restoration and
  verification must remain runnable even if trial-ledger persistence fails;
  record the ledger error explicitly.
- **Regression coverage:** Fault-inject `PcuDualTrialLedger.save` `OSError` on
  target and restore writes; assert selector returns to verified `[1]` and no
  new transaction starts.
- **Acceptance criteria:** No selector-2 endpoint left without attempted
  restoration solely because trial accounting failed.
- **Deployment implications:** Fix before re-enabling automatic dual-PCU.

## 4. Acquisition and concurrency findings

### ACQ-01 — P1 — Confirmed defect

**Title:** Shared-snapshot cache timestamp is captured before the blocking
fetch, and failures retry every block in the same cycle.

- **Source:** `src/ari_sofar/transport/shared_snapshot.py:93-118,151-152`;
  `src/ari_sofar/acquisition.py:388-437,715-720`.
- **Evidence:** Baseline snapshot latency p50 589 ms; the 0.5 s cache TTL is
  often already expired when the response arrives, so the next block fetches
  another full snapshot. Snapshot timeout/unavailable errors are not treated as
  connection loss, so one failed cycle may retry 4 s timeouts for each of 8
  essential blocks. Retained incident: 5 failed cycles spanned ~184 s and
  produced 7 `snapshot_timeout` events/36 HTTP 503s.
- **Consequence:** One tunnel timeout is amplified into 30–40 s cycles, extra
  airtime and Viewer/API cascades.
- **Correction:** Set `_fetched_mono` after fetch completion; single-flight
  refresh and short negative cache; classify snapshot timeout/unavailable as
  transport-lost so the cycle stops after the first failed fetch while
  preserving already-read raw blocks and retry backoff.
- **Regression coverage:** Fake SnapshotClient with >TTL latency and 4 s timeout
  asserting one fetch per cycle, one failed attempt per failed cycle, preserved
  raw blocks and recovery.
- **Acceptance criteria:** Simulated 4 s timeout causes ≤1 snapshot request and
  cycle completes near 4 s; healthy slower-than-TTL fetch serves cached snapshot
  for full intended TTL after completion.
- **Deployment implications:** Viewer/shared-snapshot transport deploy; high
  availability benefit for tunnel degradation.

### ACQ-02 — P2 — Confirmed defect

**Title:** Acquisition owner holds its RLock for the entire serial cycle,
blocking the snapshot API for 0.8–0.9 s.

- **Source:** `src/ari_sofar/local_acquisition/owner.py:112-113,581-582,
  764-1053,1314-1319`.
- **Evidence:** Measured `/v1/snapshot` blocking 0.8076 s during a 0.8077 s
  cycle; baseline p50 snapshot latency 589 ms; 360/630 samples >500 ms.
- **Consequence:** Every snapshot/status request waits for a full cycle; with
  tunnel latency this exceeds 4 s Viewer timeout and drives 503/retry storms.
- **Correction:** Publish an immutable completed snapshot buffer under a very
  short lock at cycle end; serve `/v1/snapshot` and `/v1/status` from that
  buffer without holding the acquisition lock; serialize JSON outside lock.
- **Regression coverage:** Concurrent snapshot threads during 0.8–0.9 s fake
  cycle; assert low snapshot latency, consistent completed sequence, unchanged
  acquisition cadence.
- **Acceptance criteria:** Snapshot p95 <50 ms and max <100 ms during normal
  cycle; 10 concurrent clients do not delay acquisition.
- **Deployment implications:** Local acquisition service restart required.

### ACQ-03 — P2 — Confirmed defect

**Title:** Local snapshot API uses HTTP/1.0 (no keep-alive) and unbounded
`ThreadingHTTPServer` with default backlog 5.

- **Source:** `src/ari_sofar/local_acquisition/api.py:95-127,601-609`;
  `src/ari_sofar/local_acquisition/client.py:131-141`.
- **Evidence:** Handler defines no `protocol_version`, so responses close each
  connection; client sends keep-alive but closes on `will_close`. An 8 s
  read-only loopback sample observed 4.1 new TCP connections/s, each becoming a
  new SSH forwarded channel; no socket timeout or bounded worker pool.
- **Consequence:** Connection/thread churn, extra CPU on low-power host, and
  amplification under slow/timeout conditions.
- **Correction:** Enable HTTP/1.1 keep-alive with proper connection handling,
  bounded worker/connection pool or semaphore, per-socket timeout and safe
  backlog; reuse/pooled SnapshotClient connections in Viewer.
- **Regression coverage:** Sequential requests over one connection; concurrent/
  slow-client timeout tests; bounded thread count; loopback/auth invariants.
- **Acceptance criteria:** Steady-state repeated requests reuse connections;
  bounded workers under concurrency; overload returns explicit failure rather
  than unbounded threads.
- **Deployment implications:** Local acquisition deploy/restart; API remains
  loopback-authenticated read-only.

### ACQ-04 — P3 — Potential risk

**Title:** PCU commissioning HTTP handler calls `owner.run_cycle()`
concurrently with `run_forever`.

- **Source:** `src/ari_sofar/local_acquisition/pcu_commissioning.py:1788-1807`;
  `src/ari_sofar/local_acquisition/api.py:305-317`;
  `src/ari_sofar/local_acquisition/cli.py:129`.
- **Evidence:** Commissioning handler loops calling `run_cycle()` every 0.05 s
  while normal owner loop runs. Owner RLock prevents simultaneous serial
  corruption, but two drivers can execute back-to-back cycles.
- **Consequence:** Higher-than-1 Hz essential cadence and scheduler competition
  during commissioning. Endpoint is disabled in production/trial config.
- **Correction:** Make the owner loop the sole cycle driver, or explicitly
  pause/hand ownership to a single commissioning runner.
- **Regression coverage:** Concurrency test with `run_forever` and
  commissioning endpoint; assert single cadence within budget.
- **Acceptance criteria:** One cycle driver; commissioning does not raise
  essential cadence beyond configured schedule.
- **Deployment implications:** Fix before re-enabling commissioning endpoints.

## 5. Network and resource efficiency findings

### Measured tunnel traffic

The reported ~4.34 GB is total traffic on the snapshot SSH tunnel (all HTTP
endpoints through port 18082), not only `/v1/snapshot`. Over ~6090 s it measured
~713 KB/s (~2.57 GB/h, ~61.6 GB/day); a live 10 s kernel-counter sample showed
~750 KB/s (~64.8 GB/day). The dominant measured contributors are repeated bulk
event/history polling and repeated full snapshots, amplified by HTTP/1.0
connection churn and uncompressed duplicate payload fields.

### NET-01 — P1 — Confirmed defect

**Title:** Snapshot payload duplicates full `last_success`/last-verified data
and is uncompressed.

- **Source:** `src/ari_sofar/local_acquisition/owner.py:521-578,581-700`;
  `src/ari_sofar/local_acquisition/api.py:102-127`.
- **Evidence:** Post-disable snapshot 61,274 B; `last_success` alone 23,189 B;
  removing it cuts 38.5%; removing last-verified payloads cuts 53.1%. Trial
  snapshot 75,448 B including ~17.6 KB `pcu_dual`. zlib level 6 reduces
  61,274→5,779 B (10.6×) and 75,448→7,580 B (10×); no `Content-Encoding` is
  emitted. `base_prov` is recomputed per block even when unused.
- **Consequence:** Avoidable WiFi/tunnel airtime, JSON/GC CPU and memory on low-
  power hardware.
- **Correction:** Omit/compact duplicate `last_success` raw/provenance copies,
  move last-verified captures to a separate/change-triggered representation,
  compute provenance once, add gzip/deflate HTTP content encoding and optional
  ETag/delta/sequence responses; consider SSH compression.
- **Regression coverage:** Snapshot contract tests, payload-size budget, gzip
  round-trip/auth, stale/last_success semantics.
- **Acceptance criteria:** Uncompressed snapshot ≤~20 KB or gzip ≤~6 KB with PCU
  data; no duplicate raw words in `last_success`; active steady-state traffic
  reduced by at least 5–10×; contracts preserved.
- **Deployment implications:** Local acquisition + Viewer client deploy;
  backward-compatible content negotiation preferred.

### NET-02 — P1 — Confirmed defect

**Title:** Every Viewer request/consumer fetches a fresh full snapshot with no
shared cache/connection reuse, and decodes synchronously on the event loop.

- **Source:** `src/ari_sofar/web/snapshot_views.py:18-30,916-921`;
  `src/ari_sofar/web/routes.py:529-601,962-990,1422-1427`;
  frontend refresh loops in `app.js`, `history.js`, `measurements.js`.
- **Evidence:** New client per request; `/latest` ≈355 KB; synchronous
  `snapshot_to_latest` decode in aiohttp handler; browser adds `/latest`,
  diagnostics (10 s), balance (4 s), history (4 s) and registry (30 s) per
  client. Multi-client traffic scales roughly linearly.
- **Consequence:** Duplicate snapshot fetches/decodes multiply tunnel bytes and
  Omarchy CPU; event-loop blocking worsens 503 behavior and multi-client use.
- **Correction:** Viewer-side shared snapshot cache/single-flight with TTL
  matched to acquisition cadence (~0.5–1 s), pooled client connections, reuse by
  latest/diagnostics/balance/registry, request coalescing and offload decode/
  projection to worker threads; prefer pushed derived updates over polling.
- **Regression coverage:** Multi-client test asserting fetch rate ≤~2/s
  independent of clients; coalescing; event-loop p95 latency; contract tests.
- **Acceptance criteria:** N=5 clients keeps Viewer→Omarchy snapshot fetch rate
  ~1–2/s and sublinear bytes; API event-loop p95 <100 ms; payload semantics
  unchanged.
- **Deployment implications:** Viewer-only change; read-only contract unchanged.

### NET-03 — P1 — Confirmed defect

**Title:** System Log remote event polling fetches 1000 events every 5 s without
cursor and parses the entire remote event log each time.

- **Source:** `src/ari_sofar/control/system_log.py:4385,4449-4459,4522-4540`;
  `src/ari_sofar/ems_controller/events.py:196-218`;
  `src/ari_sofar/web/frontend/js/system-log.js:1265-1288`.
- **Evidence:** Last 1000 local events serialized to 684,704 B; every 5 s while
  a System Log WebSocket subscriber exists ⇒ ~137 KB/s (~0.49 GB/h) on the
  snapshot tunnel. Omarchy `EventLog.read` opens every segment and parses every
  line; log bound is 8 MiB×8 (worst-case ~64 MiB scan per poll). Panel-closed
  WS remains subscribed.
- **Consequence:** Large share of measured tunnel traffic and remote CPU/GC,
  scaling with log growth and client count.
- **Correction:** Store per-source monotonic sequence cursor in Viewer RAM,
  request only deltas (`after_sequence`, bounded limit), index/tail-read remote
  `EventLog` instead of full parse, apply same cursor to EMS events, stop
  polling when no subscriber and allow closed/hidden panel to release/suspend
  stream with cursor catch-up.
- **Regression coverage:** Delta-only poll returns tiny payload/no duplicates;
  large-log benchmark independent of total history; reconnect catch-up; hidden
  panel behavior.
- **Acceptance criteria:** Steady-state no-event poll <2 KB and O(limit) parse;
  missed events recovered on reconnect; dedupe/order preserved.
- **Deployment implications:** Viewer + Omarchy local-acquisition deploy; keep
  read-only provenance/hash chain.

### NET-04 — P2 — Confirmed defect

**Title:** Persistent history and Battery Energy Balance refetch full windows
every 4 s.

- **Source:** `src/ari_sofar/web/frontend/js/history.js:729-773,846-864`;
  `src/ari_sofar/web/routes.py:1422-1459`;
  `src/ari_sofar/web/frontend/js/measurements.js:2977-3003`.
- **Evidence:** History refresh sends `after=null`, `limit=2000`,
  `include_raw=true`, up to 12 pages every ≥4 s. Retained local-history response
  is ~379–531 KB for 617 samples; 900 s RAM window can reach ~0.35–0.55 MB per
  channel per refresh. Balance refreshes full snapshot plus two sequential
  history queries every ≥4 s.
- **Consequence:** Repeated large payloads, RAM-ring scans and tunnel load
  scaling with clients/window width.
- **Correction:** Use `after`/measurement cursor incrementally for persistent
  history, omit `include_raw` unless inspected, query only visible series,
  downsample/wider windows via summaries, briefly cache/coalesce; balance
  should reuse cached snapshot and combine channels into one query.
- **Regression coverage:** Incremental cursor no duplicate IDs; payload-size
  test per refresh; resolution/boundary; balance snapshot reuse.
- **Acceptance criteria:** Steady-state history refresh transfers only new
  samples/small summaries; no repeated IDs; per-client history traffic bounded
  without changing displayed semantics.
- **Deployment implications:** Frontend + Viewer routes; Omarchy history API
  already supports cursors.

### NET-05 — P3 — Potential risk

**Title:** SSH tunnel blackhole detection/recovery can take ~95–105 s.

- **Source:** `docs/ari-sofar-snapshot-tunnel.service.example:14`;
  `src/ari_sofar/lifecycle.py:452-463`.
- **Evidence:** `ServerAliveInterval=30`, `ServerAliveCountMax=3`,
  `ConnectTimeout=10`, `Restart=always`, `RestartSec=5`; retained WiFi incident
  took ~51 s to recover. A half-open TCP blackhole may take ~90 s detection plus
  restart/connect plus Viewer backoff.
- **Consequence:** Long data gaps during silent link loss despite local
  acquisition remaining healthy; Viewer stale/503 cascade.
- **Correction:** Evaluate shorter alive interval × count, explicit TCP
  keepalive and tunnel health watchdog; align Viewer timeout/backoff; bound
  reconnect target.
- **Regression coverage:** Synthetic tunnel stall/blackhole unit/config test;
  assert detection/reconnect bound, loopback-only and pinned host-key.
- **Acceptance criteria:** Half-open failure detected/reconnected within agreed
  bound (e.g. <30–45 s); no fabricated data during outage.
- **Deployment implications:** Tunnel unit/config change during maintenance only.

### RES-01 — P2 — Confirmed defect (footprint confirmed; leak mechanism unproven)

**Title:** Viewer process uses ~848 MB RSS with observed 1.0–1.8 GB peaks.

- **Evidence:** Live `/proc/147706` VmRSS 848,024 kB, Pss ~833 MB, 13 threads;
  systemd memory 920.6 MB/peak ~1 GB; retained overnight journal peaks 972 MB,
  1.1 GB, 1.3 GB, 1.4 GB, 1.8 GB. Likely contributors are repeated large
  payload allocations, caches and long-lived Python/glibc arenas; no single
  leak mechanism was isolated from read-only inspection.
- **Source:** Viewer runtime allocations in `web/routes.py`,
  `web/snapshot_views.py`, `control/system_log.py`, history/remote caches.
- **Consequence:** Not suitable for low-power embedded target; memory-pressure
  and allocator/GC latency risk under multiple clients.
- **Correction:** Profile with tracemalloc/RSS sampling on synthetic/copied
  workload; bound caches/queues and large JSON copies, stream responses, share
  projections; define service memory budget and alert.
- **Regression coverage:** Repeated-request memory plateau test; 24 h soak with
  bounded RSS/thread/fd assertions for single and multi-client.
- **Acceptance criteria:** Steady-state Viewer RSS below agreed embedded budget
  (target <200 MB) and flat over 24 h; peak bounded under concurrency.
- **Deployment implications:** Viewer optimization deploy; establish budget
  before choosing embedded hardware.

### RES-02 — P3 — Confirmed defect

**Title:** Modbus RTU transport creates threads per read/write/flush and gateway
logs every request at INFO.

- **Source:** `src/ari_sofar/transport/modbus_rtu.py:877-925,1074-1107,782-812`;
  `src/ari_sofar/gateway/server.py:1143-1150`.
- **Evidence:** Gateway observed ~10.6 requests/s; each transaction spawns
  multiple short-lived threads for bounded I/O/close (≈40+ threads/s) and logs
  ~10.6 INFO lines/s (~180 MB/day raw journald before rotation/compression).
- **Consequence:** Thread churn/CPU/GC and journald disk wear on embedded
  gateway; latency spikes during failures.
- **Correction:** Use nonblocking/select/poll or bounded pyserial timeouts with
  hard monotonic deadlines; move per-request success logs to DEBUG/rate-limited
  aggregate metrics. Preserve 20 ms gap, CRC, quarantine and no-retry.
- **Regression coverage:** Serial timing/gap/quarantine/no-retry tests; thread-
  count stability over 2 h synthetic load; log-level rate tests.
- **Acceptance criteria:** Flat thread count per transaction over 2 h; bounded
  CPU/log volume; all serial safety invariants preserved.
- **Deployment implications:** Gateway deploy/restart; no protocol changes.

### RES-03 — P3 — Potential risk

**Title:** Blocking fsyncs and per-block ownership file locks execute inside the
acquisition cycle.

- **Source:** `src/ari_sofar/local_acquisition/pcu_dual.py:237-261,379-409`;
  `src/ari_sofar/local_acquisition/ownership.py:95-103,215-261`;
  per-essential-block ownership checks in `owner.py:804-935`.
- **Evidence:** PCU journal/trial writes do file+directory fsyncs inside selector
  transactions; each cycle performs ~16–20 lease file open/flock/read checks
  (fallback local lease also fsyncs every second).
- **Consequence:** On slow flash, stalls can cause overruns or extend selector-2
  dwell; flash wear from repeated fsyncs.
- **Correction:** Cache/validate ownership once per cycle or at explicit
  handoff/TTL margin without weakening conflict detection; minimize/combine
  durable selector records; benchmark worst-case fsync latency on target
  hardware.
- **Regression coverage:** Simulated 200–500 ms fsync delay asserting cycle
  budget/dwell/no stale essential/protection; ownership handoff tests.
- **Acceptance criteria:** Under slow-fsync simulation, no staleness/overrun
  beyond policy; bounded ownership checks per cycle; durability unchanged.
- **Deployment implications:** Relevant to Omarchy embedded storage and re-trial.

## 6. Storage and event integrity findings

### STG-01 — P1 — Confirmed operational risk

**Title:** Evidence databases retain 93–96% freelist pages while the filesystem
is 96% full; backup/VACUUM cannot safely run with current capacity.

- **Source:** `src/ari_sofar/storage.py:136-150`; `retention.py:139-222`;
  `backup.py:220-300`; `docs/retention.md:156-176,255-273`.
- **Evidence:** `ari-sofar.sqlite` 10,007,539,712 B, freelist 2.27M pages
  (~9.32 GB, 93%); `ari-sofar-ems.sqlite` 3,171,586,048 B, freelist ~3.04 GB
  (95.9%); filesystem free ~11.3 GB (4.5%); retention warning active though
  cleanup succeeds. `auto_vacuum=0`; backup has no destination-free-space
  preflight and requires a full working copy.
- **Consequence:** A full backup or offline VACUUM would exhaust remaining space
  and jeopardize acquisition/WAL; high-water footprint hinders migration and
  embedded deployment.
- **Correction:** Add backup destination capacity preflight and external/offline
  target requirement; operator-approved maintenance to checkpoint/VACUUM/rebuild
  on a verified copy or filesystem with sufficient free space; add actionable
  storage warning guidance; never delete WAL/SHM manually or auto-VACUUM live.
- **Regression coverage:** Backup low-disk refusal before temp creation; storage
  warning/actionability; compaction/reopen integrity and evidence-hash equality.
- **Acceptance criteria:** Free space after maintenance ≥ allocated DB + WAL/
  growth reserve + backup copy headroom; backup refuses safely on insufficient
  capacity; integrity/foreign-key checks and evidence export hash equality pass.
- **Deployment implications:** No backup/compaction on current filesystem until
  space is reclaimed or separate storage attached; maintenance needs explicit
  operator approval and downtime.

### STG-02 — P2 — Confirmed defect

**Title:** EventLog crash-tail recovery can concatenate new events onto a
truncated line and reset sequence/hash chain if last segment has no valid row.

- **Source:** `src/ari_sofar/ems_controller/events.py:67-85,103-124,126-173`.
- **Evidence:** `_load_tail` scans only the newest segment; `append` uses
  `O_APPEND`/single `os.write` without newline repair/truncation of a partial
  tail or directory fsync on new segment; rotation unlinks oldest before new
  event is safely written.
- **Consequence:** After power loss/disk-full short write, next event can merge
  into corrupt tail and be lost; if final segment has no valid row, sequence and
  hash chain restart at zero; audit continuity breaks.
- **Correction:** Scan newest valid row newest-to-oldest across segments;
  truncate incomplete trailing line or start new segment before append; loop
  writes for short writes; fsync directory on segment creation; report skipped
  corrupt bytes.
- **Regression coverage:** Truncated tail, corrupt last segment, rotation with
  crash injection; assert strict sequence monotonicity/hash linkage.
- **Acceptance criteria:** Append after truncated tail preserves new event;
  sequence increases and hash links to last valid record; skipped corruption
  explicit.
- **Deployment implications:** Local acquisition/EMS controller journal restart;
  recovery handles existing corrupt tails, no manual deletion.

### STG-03 — P2 — Confirmed defect

**Title:** System Log writer permanently discards events if initial store open
fails and does not count failed appends as dropped.

- **Source:** `src/ari_sofar/control/system_log.py:1089-1136,938-978,1228-1231`.
- **Evidence:** If `SystemLogStore` constructor fails at startup, writer leaves
  `store=None`, consumes queue forever and discards events while `_dropped`
  stays 0 and no retry occurs; append failures only set `_storage_error`.
- **Consequence:** Operational log silently stops recording after transient
  startup failure or append errors; loss extent not visible; restart required.
- **Correction:** Retry store initialization with bounded backoff; bounded
  retry/spool; increment/report dropped events on storage failure; expose
  recovery state.
- **Regression coverage:** Inject initial open exception then recovery; append
  failure drop-count assertions; health status tests.
- **Acceptance criteria:** Transient open failure recovers without restart;
  dropped count/error accurately reported; no silent loss presented healthy.
- **Deployment implications:** Viewer deploy/restart.

### STG-04 — P1 — Confirmed defect

**Title:** Automatic dual-PCU selector writes are not persisted to a durable
hash-chained audit store or faithfully projected into System Log.

- **Source:** `src/ari_sofar/gateway/server.py:667-679` (only INFO log),
  `src/ari_sofar/local_acquisition/pcu_dual.py:656-674` (counts only),
  `src/ari_sofar/local_acquisition/owner.py:1055-1135`,
  `src/ari_sofar/control/system_log.py:3975-3986`.
- **Evidence:** Trial's 30 selector writes (13:10–13:24 UTC) exist in
  `gateway_trial_audit_journal.txt`/journald text and aggregate trial counts,
  but `ari-sofar-control-audit.sqlite` latest control/physical events are from
  2026-12-25; System Log reports gateway audit available from that DB but omits
  these writes. No per-write request/ack/readback/hash-chain record.
- **Consequence:** Physical selector write history/restoration is not tamper-
  evident or fully visible in Activity/System Log; depends on journald
  rotation and external transcripts.
- **Correction:** With separate explicit approval for physical-control code,
  persist every selector write attempt/ack/readback/failure/restoration as
  hash-chained audit entries (or extend durable PCU journal with chained full
  entries) and project read-only into System Log; do not backfill fabricated
  history for prior trial writes.
- **Regression coverage:** Synthetic gateway/owner tests asserting chain entry
  for every `[2,1]` write and System Log projection/hash verification.
- **Acceptance criteria:** Every physical selector write/restoration has durable
  verifiable chained evidence; System Log exposes it and does not claim audit
  completeness while omitting it.
- **Deployment implications:** Gateway + local acquisition deploy/restart and
  configuration change require separate authorization; preserve journal
  compatibility.

### STG-05 — P2 — Confirmed defect/limited completeness

**Title:** Remote event recovery after Viewer disconnect is capped at newest
1000 events with no cursor pagination and is RAM-only.

- **Source:** `src/ari_sofar/control/system_log.py:4347-4413,4415-4560`;
  `src/ari_sofar/local_acquisition/events.py:175-222`;
  remote API cursor support already exists at `local_acquisition/api.py:163-181`
  and `client.py:280-292`.
- **Evidence:** Fetch always requests `limit=1000`; during outages with >1000
  events older retained events are unreachable through Viewer path; projection
  cache is RAM-only and resets first-reception timestamps on Viewer restart.
- **Consequence:** Audit gaps after high-volume outage; Viewer restart loses
  reception metadata; events can rotate before recovery.
- **Correction:** Use existing `after_sequence`/`before_sequence` with bounded
  multi-page fetch and explicit gap reporting; optionally persist remote
  projection only under explicit storage/retention contract; label RAM-only
  behavior clearly in exports.
- **Regression coverage:** >1000-event cursor recovery test, reconnect catch-up,
  gap/hash/order tests, Viewer restart behavior.
- **Acceptance criteria:** All retained remote events up to remote retention
  boundary recoverable; any missing range explicitly reported; no silent
  omission below cap.
- **Deployment implications:** Viewer + possibly Omarchy endpoint deploy/restart.

### STG-06 — P3 — Potential risk

**Title:** Several read-only SQLite paths lack the missing-WAL-SHM sidecar guard
already present in storage overview.

- **Source:** `src/ari_sofar/control/storage_overview.py:52-76` (guard);
  `src/ari_sofar/retention.py:145-155,245`;
  `src/ari_sofar/local_acquisition/ram_first.py:1002-1010,1061-1077,1365`.
- **Evidence:** Some `mode=ro` connections can attempt to create SQLite WAL
  sidecars or fail when `-shm` is absent; storage overview explicitly avoids
  this, other readers do not.
- **Consequence:** A supposedly read-only query could create sidecars or fail
  on a cleanly shut-down/cleaned WAL DB.
- **Correction:** Reuse sidecar-absence guard or report occupancy unavailable
  without opening; never use unsafe immutable mode for live DBs.
- **Regression coverage:** Missing `-shm` tests for retention/summary/history
  paths asserting no filesystem side effects.
- **Acceptance criteria:** Read-only queries create no `-wal`/`-shm`; missing-
  sidecar DB returns explicit unavailable status.
- **Deployment implications:** Read-only hardening deploy; no migration.

### STG-07 — P2 — Confirmed defect

**Title:** Continuous measurement storage produces ~2.1 MB/s disk writes
(~7.7 GB/h) on a 10 GB database whose cleanup never reduces allocated size.

- **Source:** `src/ari_sofar/storage.py:144-147,893-994`;
  `src/ari_sofar/retention.py:437-444`.
- **Evidence:** `/proc/147706/io` 5 s delta: write_bytes +10.7 MB ≈2.14 MB/s
  ≈7.7 GB/h; WAL/main file mtimes every second; retention cleanup deletes rows
  but `auto_vacuum=0`, no periodic checkpoint/compaction policy, and current
  live data is small relative to allocated file.
- **Consequence:** High flash wear and I/O contention on low-power embedded
  storage; backup/migration footprint stays huge; latency jitter under load.
- **Correction:** Characterize write amplification (Labor continuous mirror,
  transaction/batch/index churn); adopt bounded WAL checkpoint/truncate policy
  and operator-approved compaction/rebuild or incremental auto-vacuum for new
  stores without weakening raw-before-decode durability; set explicit disk
  budget/alert.
- **Regression coverage:** Synthetic steady-state write-byte and file-size
  tests; crash/WAL recovery; compaction/backup integrity.
- **Acceptance criteria:** Steady-state write rate materially reduced and disk
  footprint bounded under configured retention with durability preserved.
- **Deployment implications:** Storage maintenance/format decision needs
  explicit operator authorization/backup first; no live destructive action.

## 7. Deployment and operational reliability findings

### DEP-01 — P1 — Confirmed defect

**Title:** Shipped systemd service examples are incompatible with shipped
example configurations.

- **Source:** `docs/ari-sofar-local-acquisition.service.example:12,22,27-28`
  (`User=ari-acquisition`, `/var/lib` paths) vs
  `config.local-acquisition.example.toml:34,61,71,90-94,117` (`~/.local`,
  `~/.config`); `docs/ari-sofar-ems-controller.service.example:11,22-23,28-29`
  (`ProtectHome=yes`, `/var/lib`) vs `config.ems-controller*.example.toml`;
  `docs/ari-sofar-gateway.service.example:13,19-20` (`ProtectHome=yes`, no
  `--check`).
- **Evidence:** `local-acquisition --check` only checks state dir exists, then
  runtime cannot write under `ProtectSystem=strict`; controller `--check` reads
  home tokens blocked by `ProtectHome=yes`; gateway template conflicts with
  portable `~` token path and lacks ExecStartPre check despite CLI support.
- **Consequence:** Copying shipped templates/configs produces startup/runtime
  failures or inaccessible tokens; only current custom user units work.
- **Correction:** Align templates/examples (system paths + service users or
  documented user units with matching writable/readable paths); add gateway
  `--check`; document unit type clearly.
- **Regression coverage:** Synthetic test parsing each example unit + config
  and validating sandbox path permissions/ExecStartPre; isolated start test.
- **Acceptance criteria:** Fresh installation with shipped template+config
  starts, passes `--check`, writes state and reads token.
- **Deployment implications:** Current Omarchy uses user units, not these
  templates; fix before distributing/installing on new hosts.

### DEP-02 — P1 — Confirmed defect

**Title:** Systemd boot/restart executes a mutable working-tree launcher and the
application PYTHONPATH retains fallback to mutable `src`.

- **Source:** `src/ari_sofar/lifecycle.py:988-1016` (`Environment=PYTHONPATH=
  {root}/src`, ExecStart `-m ari_sofar.lifecycle ... run`),
  `lifecycle.py:254-255,2447-2472` (appends existing PYTHONPATH to snapshot).
- **Evidence:** Boot/crash path loads lifecycle from working tree; child process
  prefers snapshot src but appends mutable root, so missing modules can fall
  back to wrong revision; working tree corruption can break restart despite
  valid snapshot.
- **Consequence:** Breaks immutable deployment/boot recovery guarantee; version
  mixing possible; host reboot after dirty checkout may fail.
- **Correction:** Execute immutable snapshot launcher or stable state-owned
  wrapper; set child `PYTHONPATH` to snapshot src only; include launcher in
  deployment fingerprint/validation.
- **Regression coverage:** Dirty/corrupt root after activation; assert restart
  runs snapshot revision and child path contains only snapshot src.
- **Acceptance criteria:** Dirty working tree cannot affect running/restarting
  deployed revision; no import from mutable root.
- **Deployment implications:** Lifecycle/unit update/deploy needed; current root
  is clean but guarantee is not enforced.

### DEP-03 — P2 — Confirmed defect

**Title:** Deployment snapshots are never pruned (92 snapshots, ~912 MB).

- **Source:** `src/ari_sofar/lifecycle.py:229-234,1139-1161,2370-2378`;
  `.ari-sofar-runtime/deployments/`.
- **Evidence:** 92 directories retained 2026-12-18..26, ~912 MB; active manifest
  only references current/previous; no cleanup logic for unreferenced/failed
  staging directories.
- **Consequence:** Unbounded disk growth on already tight filesystem; stale
  snapshots/audit ambiguity.
- **Correction:** Prune unreferenced snapshots after successful activation while
  retaining active/previous/configured verified set; clean failed staging;
  operator override for retention.
- **Regression coverage:** Repeated updates/rollbacks assert bounded snapshot
  count and preserved rollback target.
- **Acceptance criteria:** Deployment directory count/size bounded by policy;
  rollback to previous verified snapshot works after pruning.
- **Deployment implications:** Reclaim ~912 MB after operator-approved cleanup;
  lifecycle deploy/restart.

### DEP-04 — P2 — Confirmed defect

**Title:** Dependency/version marker does not reinstall project metadata;
transitive dependencies are unpinned and shared venv is mutated before
activation.

- **Source:** `pyproject.toml:7,11,14-18`;
  `src/ari_sofar/lifecycle.py:1283-1331,1359-1406,2338-2341,2364-2377`.
- **Evidence:** venv `.dist-info` stale at `0.9.2.1` while app/manifest 0.11.0;
  dependencies marker spec hash only checks top-level dependencies, not project
  version/packaging; no constraints/hashes; pip install runs in shared `.venv`
  before stopping/activation, so failed update can mutate rollback environment.
- **Consequence:** Host-dependent dependency state, stale entry points/metadata,
  unreproducible rebuilds and unsafe rollback.
- **Correction:** Locked constraints with hashes and recorded freeze/Python
  version; reinstall project when version/packaging changes; validate exact
  pinned versions/Python requirement in preflight; per-deployment/transactional
  venv.
- **Regression coverage:** Version-only change triggers reinstall; wrong
  dependency/Python rejected; failed update leaves prior env unchanged; clean
  rebuild matches lock.
- **Acceptance criteria:** Manifest/version/installed distribution/lock digest
  agree; rollback environment unaffected by failed update.
- **Deployment implications:** Packaging/lifecycle update; requires operator-
  approved dependency reinstall.

### DEP-05 — P1 — Confirmed defect

**Title:** No verified complete backup/restore set exists for all production
stores and sidecars; backup covers only the main inverter DB.

- **Source:** `src/ari_sofar/backup.py:220-300`; `src/ari_sofar/cli.py:391-421`;
  `docs/backup-recovery.md:33-48,104-106`.
- **Evidence:** CLI backs up one configured DB only; docs omit System Log DB,
  immutable control-audit DB, EMS research DB, `control-recovery-snapshots/`,
  Omarchy local summaries/energy checkpoints/protection state/events, EMS
  controller state/original snapshot/journal/trial ledger, PCU last-verified
  records. No scheduled backup timer; no `*.backup.json` found; no capacity
  preflight; combined with STG-01, current local filesystem cannot hold a full
  main-DB copy.
- **Consequence:** Restoring only main DB loses audit/restoration/control/EMS
  evidence and operational state; full host recovery is unproven and currently
  impossible on-host due free space.
- **Correction:** Define per-host complete backup manifest (all stores,
  sidecars, configs, manifests, restoration journals/last-verified records),
  add capacity preflight and external/off-site target support, schedule verified
  backups, and perform restore drills.
- **Regression coverage:** Multi-store synthetic backup/restore round-trip with
  hash-chain and sidecar preservation; low-disk/no-hardlink refusal; missing-
  store detection.
- **Acceptance criteria:** Restored host passes integrity checks on all stores,
  audit/evidence hashes and restoration obligations preserved; backup never
  reports complete while configured store missing; free-space reserve respected.
- **Deployment implications:** Requires external storage or space reclamation
  first; backup automation/restore rehearsal separately approved.

### DEP-06 — P2 — Confirmed defect

**Title:** Main config ignores unknown keys and lifecycle schema guards fail
open when schema lookup fails.

- **Source:** `src/ari_sofar/devices.py:634-775`;
  `src/ari_sofar/lifecycle.py:703-749,1246-1277,1816-1822`.
- **Evidence:** Main loader only reads selected keys; typo like `retention_hour`
  silently leaves unlimited retention. `[service]` unknown keys ignored. Schema
  helper returns `None` on SQLite/OSError and validation/rollback treats `None`
  as compatible, so a locked/corrupt DB can skip downgrade protection.
- **Consequence:** Silent retention weakening or accidental configuration
  change; incompatible deployment activated/rolled back on schema read failure.
- **Correction:** Reject unknown top-level/`[service]` keys and bad types;
  schema guard fails closed when configured DB exists but schema unreadable;
  verify before activation/rollback; distinguish absent DB.
- **Regression coverage:** Unknown-key typo rejection; locked/corrupt/unknown
  schema refuses update/start/rollback without pointer change; fresh absent DB
  allowed.
- **Acceptance criteria:** No silent unknown keys; guarded operations never
  proceed on schema unknown.
- **Deployment implications:** Harden before next config edit/update.

### DEP-07 — P2 — Confirmed defect

**Title:** Viewer tunnel ordering/readiness is incomplete and installed tunnel
units drifted from the hardened example.

- **Source:** `src/ari_sofar/lifecycle.py:44,68,452-463,511-530,988-993,
  1669-1702,2251-2266`; `config.viewer.example.toml:19`;
  `acquisition_control.py:230-246`.
- **Evidence:** Unit `After/Wants` only references `options.tunnel_unit`
  defaulting to gateway tunnel; current host config lacks snapshot tunnel
  ordering, so snapshot/controller tunnel units are independent. Installed
  snapshot/controller units lack `StrictHostKeyChecking=yes`/
  `UserKnownHostsFile` and use shared default identity (no key content read).
  `_verify_acquisition` accepts any non-None actual state including `offline`
  or `paused` as ready. Auto-start lacks linger check.
- **Consequence:** Boot/login race where Viewer starts before snapshot tunnel;
  false-ready status while data path offline; tunnel unit security/ordering
  drift.
- **Correction:** Automatically include snapshot/controller tunnel dependencies
  in rendered unit; reconcile managed/hardened tunnel units and surface drift;
  readiness must distinguish online vs worker-started/offline/paused; check
  linger when auto-start enabled.
- **Regression coverage:** Viewer-only install with old config; unit rendering
  ordering/sandbox/UMask; offline actual not ready; unmanaged unit detection.
- **Acceptance criteria:** Simulated tunnel delay/outage yields ordering or
  explicit degraded status; installed units match hardened template.
- **Deployment implications:** Current tunnels active but ordering/hardening
  drift; reconcile on next authorized maintenance.

### DEP-08 — P2 — Confirmed operational state

**Title:** Viewer auto-start disabled while Labor tunnel is enabled+active in
contradiction to its unit comment.

- **Source:** installed user monitor unit (disabled); `config.toml`
  `[service].auto_start=false`; a separate user tunnel unit enabled/active.
- **Evidence:** Linger enabled; snapshot/controller/gateway/a separate tunnel
  unit enabled; monitor absent from `default.target.wants`. The extra tunnel
  unit's comment says prepared/disabled/not started pending approval/key
  authorization.
- **Consequence:** Power-loss/reboot leaves Viewer stopped despite unattended
  monitoring expectation, while an apparently unapproved tunnel runs
  continuously.
- **Correction:** Confirm operator intent; disable/update the extra tunnel or
  explicitly approve/document it; enable/inventory desired auto-start units and
  add status check for contradictions.
- **Regression coverage:** Status test detecting unexpected enabled unmanaged
  units; reboot acceptance in isolated staging validates exact approved set.
- **Acceptance criteria:** Reboot starts exactly approved services; unit state
  matches configuration intent/comments.
- **Deployment implications:** Operator decision/unit change; not changed in
  audit.

### DEP-09 — P2 — Confirmed defect

**Title:** Evidence databases, sidecars and old config backup are world/group-
readable inside a 0775 directory.

- **Source:** `src/ari_sofar/storage.py:144-150`; `retention.py:68-77`;
  installed monitor unit (no `UMask=0077`); live file modes.
- **Evidence:** `ari-sofar.sqlite*`, System Log, control-audit and EMS DBs mode
  0644; retention state and `config.toml.bak` 0664; repo directory 0775.
  Configs/tokens/runtime/private evidence are correctly 0600/0700.
- **Consequence:** Any local user can read measurement/audit/EMS evidence and
  old configuration backup; access boundary violated even though tokens
  protected.
- **Correction:** Apply `UMask=0077`/explicit restrictive permissions for newly
  created DB/state/sidecar files; on approval chmod existing evidence and
  rotate/remove obsolete config backup.
- **Regression coverage:** Mode assertions for all created stores/sidecars/
  state/logs/backups and service runtime umask test.
- **Acceptance criteria:** All private evidence/config/state files 0600 or
  stricter in private dirs; no world/group-readable sensitive files.
- **Deployment implications:** Operator-approved permission remediation; no
  data content change.

### DEP-10 — P3 — Potential risk

**Title:** Cross-host version compatibility is operator-managed and not
reported/enforced at runtime.

- **Source:** `src/ari_sofar/local_acquisition/client.py:265-276,293-300`;
  deployment evidence mixed revisions `0c0ff37` vs `4c53bc2`.
- **Evidence:** Client validates snapshot/history contract strings but not
  service version/minimum compatibility; Viewer and Omarchy intentionally ran
  mixed revisions based on manual module-diff review.
- **Consequence:** Compatible-contract but behavior-incompatible revision drift
  can go unnoticed; status lacks single version matrix.
- **Correction:** Define compatibility matrix/minimum version per component;
  surface remote service_version/contract in status/acceptance and reject/warn
  unsupported combinations; document approved mixed-revision exceptions.
- **Regression coverage:** Client unsupported-version rejection; status matrix
  test; acceptance script records all host manifests.
- **Acceptance criteria:** Component contracts match documented matrix; mixed
  revisions explicitly listed with test evidence.
- **Deployment implications:** Acceptable for current isolated change; must
  verify before next cross-component contract change.

### DEP-11 — P2 — Confirmed gap

**Title:** No committed standardized 72-hour/7-day read-only soak, failure
injection, restart/power-loss, disk-full, or concurrent API acceptance harness.

- **Source:** `tools/hardware_acceptance.py` (bounded 60-cycle live tool);
  `tools/benchmarks/stability_bench.py` (short synthetic benchmark);
  `tests/test_retention.py:401-422` (compressed 5-day storage simulation);
  private evidence monitors (`monitor.py`, `trial_monitor.py`) are untracked/
  ad hoc; no repository soak/acceptance service.
- **Evidence:** Significant missing test categories: systemd template/reboot/
  linger, mutable launcher restart, power-loss/SIGKILL mid-write, disk-full/
  readonly filesystem, multi-store backup restore, schema-guard fail-closed,
  strict main-config validation, sustained multi-client API/WS stress, and
  committed 72 h/7-day resource/read-only soak. Existing strength is broad
  deterministic/synthetic unit coverage (136 test files, 1241 test functions).
- **Consequence:** Reliability claims rest on ad hoc trials and partial unit
  tests; recurring failures may not be detected before unattended acceptance.
- **Correction:** Implement the deterministic synthetic-first acceptance suite
  and live read-only observation runner defined in
  [reliability-acceptance-plan.md](reliability-acceptance-plan.md); add
  focused missing tests; produce machine-readable pass/fail evidence with
  explicit gap accounting.
- **Regression coverage:** The acceptance suite itself plus focused tests
  mapped per work package in the roadmap.
- **Acceptance criteria:** Synthetic acceptance suite passes reproducibly and
  live 72 h/7-day runs produce complete evidence with no unexplained failures.
- **Deployment implications:** Tooling/docs plus synthetic fixtures; no
  production stress or physical writes.

## 8. Verified strengths and boundaries

- Read-only acquisition boundary remains FC03-only; gateway protocol/TLS/auth,
  exact command rules, ownership revalidation inside channel lock and zero-write
  refusals are implemented and tested. SOLARMAN v5 remains no-write.
- Essential/protection cadence in retained baseline/trial evidence: 0 overruns,
  0 essential/protection stale, cycle duration ~0.61–0.96 s, control blocks ≤3;
  direct loopback stayed healthy during tunnel outage.
- Raw-before-decode persistence, original raw words/timestamps/latency,
  catalogue/decoder provenance, missing≠zero rules, and central historical
  energy integration/gap exclusion are implemented and covered by focused tests.
- Selector restoration journal is atomic, checksummed, owner-only, fsync'd and
  completed verified restoration in the trial; selector write count exactly
  matched; final disabled/restored state verified.
- Gateway/controller/local-acquisition configs are strict about unknown fields
  and owner-only tokens (except system template mismatch and main config
  DEP-06); token contents are not exposed by status/lifecycle/backup.
- Retention cleanup is active/successful under 6 h policy; System Log store is
  bounded with aggregation/dedupe; audit chains are immutable and not pruned.
- Test infrastructure enforces risk-based validation levels and full-suite
  approval/lock safeguards.

## 9. What remains unproven

- Real inverter power-cycle/post-restart Passive behavior and long-duration
  communication-loss behavior with timeout/action `0/0` remain physically
  unverified.
- Full 72 h/7-day unattended run with restart, tunnel outage, retention
  rollover, backup/restore and resource stability has not been executed.
- Post-fix automatic dual-PCU re-trial with confirmed EMS-active gating, active
  protection values, uncertain-write restoration and per-write audit has not
  occurred.
- Full-host reboot/power-loss recovery using shipped units/configs and complete
  backup restoration has not been demonstrated.
- Viewer memory plateau cause and suitability for a specific low-power embedded
  target remain unproven pending profiling/soak.
- BMS/pack/PCU semantic details that are not manufacturer-confirmed remain
  explicitly unresolved in the measurement audit.

## 10. Honest readiness conclusion

**Do not promote the current system to unattended 24/7 production or depend on
it for scientific energy conclusions yet.** Keep automatic dual-PCU selector
switching disabled and preserve the current autonomous Fixed Passive state
without new experiments. The P0/P1 safety, measurement, energy and operational
integrity defects must be corrected and regression-tested in isolated/synthetic
environments, followed by the read-only 72-hour observation and seven-day
acceptance period (with any physical re-trial separately authorized and
supervised). Only then can the platform be accepted as dependable unattended
infrastructure.
