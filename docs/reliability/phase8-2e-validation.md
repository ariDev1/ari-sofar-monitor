# Phase 8.2E Validation Record — Offline/Synthetic

Status: **offline/synthetic implementation and focused validation completed;
not deployed and not production verified**, 2026-12-26. No production
configuration/database/service/backup execution/database compaction/deployment/
service restart/hardware communication or full regression was performed.
Private evidence, databases, configurations and credentials are not part of Git.

Branch: `feature/autonomous-ems-controller`

Base before Phase 8.2E: `b68ce28` (Phase 8.2D documentation/register commit)

Implementation commit: `5c3c1d0` (`feat(reliability): implement Phase 8.2E
recovery and deployment hardening`); this validation/register/documentation
update is published in the following documentation commit.

Related documents:

- [Production readiness audit](production-readiness-audit.md) — DEP-01..DEP-10
- [Remediation roadmap](remediation-roadmap.md) — WP-09/WP-10
- [Findings register](findings-register.md)
- [Backup and recovery plan](backup-and-recovery-plan.md)
- [Backup and recovery contract](../backup-recovery.md)
- [Application lifecycle](../application-lifecycle.md)
- [Installation](../installation.md)
- [Phase 8.2D validation record](phase8-2d-validation.md)

## 1. WP-09 — Complete backup, restore and emergency recovery (DEP-05)

- **Complete profiles:** `workstation_viewer` now requires restoration attempt/
  events/unresolved-session recovery, authorization templates/records,
  catalogues, deployment manifests/active metadata and control snapshots/
  profiles. `omarchy_control` now requires both Phase 8.2D selector audit
  journals (`pcu_dual_selector_audit`,
  `pcu_commissioning_selector_audit`), `pcu_last_verified`,
  `local_acquisition_ownership`, commissioning restoration journal/authorization
  and local authorization; missing required roles refuse before creating
  destination files.
- **Directory assets:** directory roles (control snapshots/profiles,
  authorization material, catalogues, deployment metadata, systemd units,
  local events/sessions directories) are copied as explicit private directory
  trees with per-member hashes/sizes/modes; symlinks/unsafe paths are refused;
  validation/rehearsal detects missing/extra/tampered members and restores to
  new private directories.
- **Companion and generic SQLite stores:** `backup.py` detects/validates known
  companion store kinds (`system_log`, `control_audit`, `ems_research`,
  `summaries`, `recording`, `meter`) while preserving strict schema-v8/v9
  measurement table/index validation; unknown stores require explicit
  `store_kind` and an explicit override cannot bypass a detected known schema.
  Backup metadata/manifest entries/reports include `store_kind`/version while
  measurement `schema_version` remains compatible.
- **Automated verification and rehearsal:** `validate_backup_set`,
  `rehearse_restore_set`, `verify` CLI and backup-set validation perform
  read-only SQLite integrity/FK/schema checks on backup copies, control-audit
  event/physical hash-chain verification for every session, PCU selector audit
  JSONL chain verification (with role/source matching), and restoration
  obligation checks for recognized PCU/EMS/control recovery artifacts.
  Rehearsal restores every store to new paths, verifies hashes/modes/byte
  equality/chains/obligations and writes a private
  `RESTORE-REHEARSAL-REPORT.json`; no source or backup copy is modified.
- **Backup examples:** sanitized user-unit/timer placeholders
  `docs/ari-sofar-backup.service.example` and `.timer.example` document an
  externally targeted, operator-authorized scheduled backup wrapper; nothing is
  enabled, scheduled or executed.

## 2. WP-10 — Deployment, configuration, lifecycle and access hardening

### DEP-01 — Systemd templates and example configuration alignment

Gateway/local-acquisition/EMS-controller/tunnel examples are documented
systemd **user** units using `%h` paths matching portable example configs,
`UMask=0077`, `StateDirectoryMode=0700` for state units, `ExecStartPre ... --check`
for each service, safe sandbox paths, no blocking `ProtectHome=yes`/`User=`
mismatch, and hardened dedicated SSH tunnel identity/host-key options with
bounded keepalive/connect timeouts. `config.gateway.example.toml` defaults token
paths under `~/.config/ari-sofar-gateway/`. Offline `--check` tests exercise
shipped examples with isolated HOME/token/state paths.

### DEP-02 — Immutable state-owned launcher and snapshot-only PYTHONPATH

A state-owned `.ari-sofar-runtime/launcher.py` (mode `0700`, contract/hash bound
in deployment manifests) validates the active manifest/snapshot path/release
contract/required assets and executes snapshot code with `PYTHONPATH=<snapshot>/src`
only, dropping inherited mutable `PYTHONPATH`. Rendered units and standalone
launches use the launcher; deployment validation verifies launcher hash and
snapshot fingerprint. A dirty/corrupt working tree after activation reuses the
verified active snapshot for restart instead of creating a dirty deployment.

### DEP-03 — Bounded deployment snapshot pruning

After successful verified activation/update/rollback, unreferenced completed
snapshots and failed `.staging-*`/`.archive-*` artifacts are pruned while
retaining active + previous verified snapshots (minimum 2; configurable via
`ARI_SOFAR_DEPLOYMENT_RETENTION`). Pruning happens only after verification;
active/previous rollback works after pruning; failed update staging/finalized
unactivated snapshots are cleaned.

### DEP-04 — Reproducible dependencies and transactional environments

Dependency specification digest includes project version, packaging/scripts,
build backend, extras and lock-file digest, so version-only, packaging or lock
changes trigger project/environment refresh. `requirements.lock` pins exact
runtime/transitive versions and supports inline `--hash=sha256:` lines; the
dependency marker records spec hash, project version, Python version/
implementation, installed distributions, freeze list, lock path/digest and
requirements. Per-digest transactional virtual environments are prepared in
staging and validated for exact pins/Python requirement/project version before
publication; failed preparation removes only staging and leaves active/rollback
environments/pointers intact. Stale/corrupt final venv directories are replaced
transactionally on validated rebuild.

### DEP-06 — Strict configuration and fail-closed schema guards

Main configuration rejects unknown top-level keys, unknown/bad-type `[service]`
fields and wrong value types while accepting documented keys/device tables.
Existing database schema inspection fails closed for corrupt/unreadable/locked/
unknown schema while allowing a truly absent database for fresh installation;
start/activation/update/rollback refuse without changing the active pointer.

### DEP-07/08 — Tunnel ordering, hardening/drift, readiness and linger/intent

Rendered viewer units automatically include configured snapshot/controller
tunnel dependencies in `After=`/`Wants=` (and configured generic tunnel when
present). Generated tunnels include `NoNewPrivileges=yes`/dedicated viewer
identity/known-hosts/strict host-key checks; status audits hardening drift and
malformed units without crashing. Acquisition readiness distinguishes online
versus not-started/offline/paused; status reports systemd user linger when
auto-start is required, expected/enabled unit contradictions and unmanaged
enabled extra `ari-sofar-*` units. No production unit or intent state was
changed.

### DEP-09 — Owner-only permissions and explicit remediation

New SQLite main/WAL/SHM files, state/retention/log/audit/EMS/summary/recorder
files are created owner-only (`0600`/`0700`); log rotation re-secures the
recreated active log; templates set `UMask=0077`; lifecycle provides read-only
`audit-permissions` and explicit-confirm-only `remediate-permissions` (no-op
without `--confirm`, never follows symlinks). Existing production permissions
were not changed.

### DEP-10 — Cross-host compatibility matrix and contract validation

`src/ari_sofar/compatibility.py` declares component service versions, minimum
versions, protocol/data contracts, approved mixed-revision exceptions and
version policy; lifecycle status and `/api/v1/compatibility` expose it.
Snapshot, EMS controller proxy and gateway clients validate received
service versions/contracts (rejecting below-minimum/different-major versions,
warning for missing/non-semantic synthetic markers) while preserving existing
compatible fixtures. Gateway/controller responses include service version
metadata.

## 3. Focused validation run

All validation used isolated temporary databases, repositories, synthetic
transports/fake loopback services and temp files only; no production
data/service/device/hardware was accessed and no full release suite was run.

- Final combined focused run covering
  `tests/test_phase8_2e_deployment.py`, `tests/test_phase8_2e_recovery.py`,
  `tests/test_lifecycle.py`, `tests/test_installation.py`,
  `tests/test_devices.py`, `tests/test_remote_rtu.py`,
  `tests/test_pcu_dual_acquisition.py`, `tests/test_phase8_2d_storage.py`,
  `tests/test_phase8_2d_events.py`, `tests/test_phase8_2d_pcu_audit.py`,
  `tests/test_v092_backup_recovery.py`, `tests/test_recovery_tooling.py`,
  `tests/test_retention.py`: **152 passed**.
- Additional directly affected focused suites passed in the workstreams:
  `tests/test_ems_controller.py`, `tests/test_phase8_2c_resources.py`,
  `tests/test_phase8_2c_events.py`, `tests/test_phase8_2c_acquisition.py`,
  `tests/test_ram_first_storage.py`, `tests/test_shared_acquisition.py`,
  `tests/test_system_log.py`, `tests/test_ems_research.py`,
  `tests/test_cli.py`, `tests/test_acquisition_control.py`,
  `tests/test_ems_controller_viewer.py`, `tests/test_storage_overview.py`,
  `tests/test_storage.py`, `tests/test_v092_database_migration.py`.
- Python compile of changed/new files and `git diff --check`: clean.
- `scripts/test.sh docs`: clean (see documentation commit).

## 4. Independent review disposition

An independent adversarial read-only review of the complete uncommitted
WP-09/WP-10 diff was performed. Disposition of findings:

- **Explicit `store_kind` could bypass detected measurement schema** — fixed:
  an explicit store kind conflicting with a detected known schema is refused.
- **Read-only store close mutated backup/source permissions** — fixed:
  ControlAuditStore/SystemLogStore/EmsResearchStore read-only closes never
  chmod; verification/rehearsal no longer mutates backup modes.
- **Lock-only changes/failed final venv could retain invalid environment** —
  fixed: lock digest is part of dependency spec/digest and final environment
  publication uses transactional rename with validation; stale/corrupt final
  environments are replaced only after a validated rebuild.
- **Gateway example portable token path broke/stale existing test fixtures** —
  fixed tests updated to the new portable example path and isolated HOME
  replacement.
- **Log rotation recreated active log group/world-readable** — fixed with
  private rotating handler re-securing active file on every open/rollover.
- **Failed update could leak finalized unactivated snapshots** — fixed:
  cleanup helper removes unreferenced finalized snapshots after preparation/
  activation failure while preserving active/previous.
- **State directories lacked owner-only systemd mode** — fixed:
  `StateDirectoryMode=0700` in local-acquisition/EMS-controller examples.
- **Tunnel audit/hardening gaps** — fixed: generated units include
  `NoNewPrivileges=yes`, audit requires it and a dedicated `ari_viewer`
  identity, handles malformed `ExecStart` quoting; configured snapshot/
  controller tunnel ordering no longer depends on the unit file already
  existing.
- **Recovery obligations/selector artifact verification weak** — fixed:
  unresolved capture requires valid non-empty restoration obligations, selector
  audit role must match journal source, restoration attempt preserves explicit
  obligations.
- **Compatibility unit inventory omitted backup templates** — fixed.
- **Requirements lock artifact hashes** — lock pins exact versions and supports
  inline hashes/digest tracking, but production artifact hashes for every
  mirror were not populated offline; a deployment mirror must add/validate
  them before claiming hash-locked rebuilds. No network/offline wheel fetch was
  performed.
- **Selector audit/backup** — new selector audit journals are required in the
  `omarchy_control` profile and verified in backup validation/rehearsal.

## 5. Remaining production prerequisites / gates

- **No production deployment or maintenance performed.** Shipped/updated user
  units, hardened tunnel units, permissions (`0600`/`0700` and `UMask=0077`),
  obsolete backup rotation, deployment launcher unit update, dependency
  environment reinstall and systemd linger/unit intent reconciliation all
  require separate explicit operator authorization and maintenance.
- **WP-09 production backup:** no independent external destination is attached
  and no production complete backup or restore rehearsal exists. Current
  production stores are large (multiple GB) and free space remains insufficient
  for a complete set plus reserve; provision external/off-site storage
  (~50–100 GB target depending on retention/private-evidence scope), produce a
  verified complete set with `verify`, rehearse restore to new paths on
  independent storage, and only then exercise authorized backup timer/service
  examples. No production backup was created.
- **WP-10 production state:** existing production units/config/permissions were
  not modified; the existing enabled/disabled auto-start and Labor-tunnel unit
  contradiction (DEP-08) still requires operator intent decision; installed
  tunnel drift (DEP-07) requires authorized reconciliation; dependency lock
  artifact hashes must be finalized for the production mirror; actual running
  revision compatibility matrix and mixed-revision exceptions require
  deployment/acceptance evidence.
- **DEP-10/DEP-11 gates:** the compatibility matrix is implemented/tested
  offline, but live cross-host version verification and the standardized 72 h/
  7-day read-only acceptance harness/soak (WP-11) remain outstanding. Gateway
  direct selector-rule invocation outside local acquisition clients remains a
  separately tracked limitation requiring explicit physical-control approval.
- **Full release regression** was not run; focused affected-suite validation is
  the applicable risk-based level for this offline work package.
