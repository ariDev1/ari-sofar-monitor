# Phase 8.2D Validation Record — Offline/Synthetic

Status: **offline/synthetic implementation and focused validation completed;
not deployed and not production verified**, 2026-12-26. No production
configuration/database/service, real serial port, gateway, inverter or logger
was accessed, and no physical command was issued. Private evidence, databases,
configurations and credentials are not part of Git.

Branch: `feature/autonomous-ems-controller`

Base before Phase 8.2D: `2b14e96` (`fix(startup): defer heavy additive index
builds from Viewer readiness`)

Implementation commit: `277cb02` (`feat(reliability): implement Phase 8.2D
storage and journal hardening`); this validation/register document is published
in the following documentation commit.

Related documents:

- [Production readiness audit](production-readiness-audit.md) — STG-01..STG-07
- [Remediation roadmap](remediation-roadmap.md) — WP-07 and WP-08
- [Findings register](findings-register.md)
- [Retention contract](../retention.md)
- [Backup and recovery contract](../backup-recovery.md)
- [System Log contract](../system-log.md)
- [Database migration](../database-migration.md)
- [Phase 8.2C validation record](phase8-2c-validation.md)

## 1. WP-07 — Storage footprint, write amplification and read-only safety

### STG-06 — Shared read-only sidecar guard

`storage_support.py` now provides the shared read-only SQLite open/guard
helpers. Every read-only query/inspection path (retention, storage overview,
RAM-first summaries/session history, Viewer queries, activity log, control
audit/evidence, EMS store/replay, CHINT readers/comparison, physical snapshot
capture, lifecycle inspection, System Log and backup/check source handling)
uses the guard:

- A WAL-mode database whose `-shm` sidecar is absent (including an
  inconsistent `-wal` without `-shm`) is refused without opening SQLite, so
  no `-wal`/`-shm` files are created. Status/reporting paths return explicit
  unavailable reasons; query paths return explicit empty/unavailable results.
- A cleanly closed WAL-header main file with neither `-wal` nor `-shm` at all
  is not a live WAL database. Application query paths may read that complete
  main file with SQLite `mode=ro&immutable=1` without creating files; backup
  snapshots share the model with source-change checks and are normalized to
  self-contained rollback-journal backups. Live WAL data is never read with
  unsafe immutable mode.
- Storage-overview occupancy, retention status/plan inspection and RAM-first
  summary/session/status inspection remain explicitly unavailable when the
  sidecar is missing (the CLI read-only retention plan uses the safe
  clean-closed main-file fallback for existing operator behavior).

### STG-01 — Backup capacity preflight and actionable storage guidance

`create_backup()` and `restore_backup()` preflight destination capacity before
creating any temporary, destination or metadata file. Required space is
conservative source output (main bytes plus current WAL) plus the same reserve
policy as recovery tooling (`max(1 GiB, 5% filesystem total)`, overridable
programmatically). Refusal reports required/available/shortfall bytes and
guidance to use an external or alternate destination; cleanup leaves no files
behind. `storage_report()` and `storage_overview()` add actionable low-disk and
freelist/reusable-page guidance (external destination, verified backup,
operator-approved offline compaction, never manual WAL/SHM deletion or
automatic live VACUUM). `storage_overview_v1` retains existing fields and adds
`warnings`/`storage_guidance`.

### STG-07 — Bounded WAL policy, fresh-store reclaim and offline compaction

- `Store` explicitly sets bounded WAL policy: `journal_mode=WAL`,
  `synchronous=FULL` (durability unchanged; raw-before-decode commit ordering
  preserved), `wal_autocheckpoint=4096` pages, `journal_size_limit=64 MiB`.
  Existing stores retain their current `auto_vacuum`; freshly created stores use
  `auto_vacuum=INCREMENTAL` before schema creation. Retention runs end with one
  bounded non-blocking `PRAGMA wal_checkpoint(PASSIVE)`; no automatic VACUUM.
- `backup.compact_database()` (aliases `compact_sqlite_database`,
  `reclaim_database`; CLI `compact`/`compact-db`) builds a private snapshot of
  an explicit source to a NEW destination, runs VACUUM only on that temporary
  copy, preflights capacity (including working copy plus reserve), verifies
  integrity/foreign keys/schema and deterministic evidence-digest equality, and
  publishes atomically with mode `0600`. Existing destinations are refused;
  source bytes/mtime/sidecars are not modified. Optional
  `--enable-incremental-auto-vacuum` changes only the new copy. Production
  maintenance is not run automatically and still requires a verified backup and
  separate authorization.

Measured synthetic write amplification (`tools/bench_phase8_2d_storage.py
--json`, isolated temporary database, `/proc/self/io` `wchar`, synchronous
FULL preserved):

| Policy | Logical SQLite write bytes |
|---|---:|
| Baseline `wal_autocheckpoint=1000` | 82,160,320 B |
| Phase 8.2D `wal_autocheckpoint=4096`, 64 MiB journal limit | **57,584,104 B** |
| Reduction | **24,576,216 B (29.91%)** |

## 2. WP-08 — Event journals, System Log and physical selector audit

### STG-02 — EventLog crash-tail recovery and rotation

`ems_controller/events.py` scans newest-to-oldest across segments to restore
sequence/hash from the newest valid newline-terminated record, even when newer
segments are empty/corrupt. Incomplete trailing bytes are repaired before
append; complete corrupt trailing lines are preserved and a new segment is
started so new records are never concatenated onto corrupt evidence. Appends
loop short writes, fsync files per policy, fsync the directory on segment
creation, and rotate/delete old segments only after the new event is durable
(failed writes preserve old segments and roll back partial bytes). A bounded
`recovery_report` exposes skipped corrupt lines/bytes, repair/rotation and
pending tail state.

### STG-03 — System Log writer retry, drop accounting and recovery health

`SystemLogRecorder` retries initial store initialization with bounded
exponential backoff without restart, keeps health state explicit
(`store_available`, `store_state`, `store_open_failures`,
`store_open_retries`, `store_next_retry_in_s`, `store_recovery_count`,
`dropped_storage_events`, `last_dropped_reason`, `storage_error`) and emits
health notifications. Failed appends/updates increment dropped counts instead of
silently disappearing; later success clears the error and records recovery.
Queue overflow and store-unavailable drops are both counted and distinguishable.
No recursive logging and bounded queue/flush/close behavior are preserved.

### STG-04 — Durable hash-chained selector audit and System Log projection

New `local_acquisition/pcu_audit.py` implements a fixed-schema, owner-only
(`0600`), fsynced, append-only JSONL selector audit journal with strict
sequence/prev_hash/SHA-256 chain verification, directory fsync on creation,
truncated-tail repair and fail-closed complete-corruption handling. Every
selector write reservation (before physical transmission), result
(ack/readback/failure/uncertain/pre-transmission refusal) and restoration
verification/failure is audited for both the automatic dual-PCU scheduler and
PCU commissioning journal/coordinator/recovery paths. No historical pre-audit
writes are backfilled. Audit reservation failure blocks a new target write
before transmission while mandating restoration remains runnable and is never
suppressed by audit failure. The durable audit entries are projected read-only
into the local EventLog and System Log (`PCU selector audit`,
`pcu_selector_audit_<event>`, preserving audit sequence/hash/prev_hash) without
duplicating raw storage or changing selector authority/limits/register rules.

Default audit journals are sibling files
`pcu-dual-selector-audit.jsonl` and `pcu-commissioning-selector-audit.jsonl`
beside their existing journals; they require inclusion in the complete backup/
recovery manifest under WP-09 before production deployment.

### STG-05 — Bounded multi-page remote event recovery

Viewer remote on-demand event retrieval now uses bounded sequence-cursor
pagination instead of a single newest-1000 fetch, for both Omarchy
local-acquisition events and EMS controller events. It fetches the initial
bounded page, recovers earlier/forward pages with `after_sequence`, deduplicates
and sorts by sequence, and reports explicit `pagination` metadata
(`complete`, `truncated_reason`, page/event caps) plus `sequence_gaps`/pruned
boundaries. Caps are 12 pages / 10,000 events on-demand; duplicate/no-progress
pages and cap hits are explicit truncation rather than silent omission. Live
delta polling retains its bounded cursor catch-up. Remote projection/reception
metadata remains RAM-only between Viewer restarts and is now explicitly
labelled `ram_only_between_viewer_restarts` in statuses, metadata, notes and
exports. Steady-state no-event polls remain under the existing <2 KB budget.

## 3. Deferred additive index verification under acquisition contention

`tests/test_phase8_2d_deferred_indexes.py` creates a representative isolated
schema-v9 database (8,000 seeded cycles / 192,000 measurements / 24,000 blocks)
with all six post-v9 additive indexes removed, then runs the production
`MonitorRuntime._start_background_additive_indexes()` path while a synthetic
acquisition writer commits new cycles through `acquire_cycle()` and a deferred
`Store`. Measured on this workstation in an isolated `/tmp` run:

- Background build elapsed: **0.148 s**; all **6** indexes created.
- Deterministic overlap test observed concurrent acquisition writes with **0**
  errors and maximum cycle latency **0.181 s** (SQLite busy timeout preserved).
- Seeded evidence hash unchanged; `PRAGMA integrity_check=ok`,
  `PRAGMA foreign_key_check` empty, schema version stayed 9.
- A second deferred open/build is an idempotent no-op; a stop-between-indexes
  test confirms partial progress is preserved and remaining indexes resume.

## 4. Focused validation run

All validation used isolated temporary databases, synthetic transports/fixtures
and fake loopback clients only; no production data/service/device/hardware was
accessed and no full release suite was run.

- New Phase 8.2D suites (`tests/test_phase8_2d_storage.py`,
  `tests/test_phase8_2d_events.py`, `tests/test_phase8_2d_pcu_audit.py`,
  `tests/test_phase8_2d_deferred_indexes.py`): **40 passed** in the final
  focused run.
- Existing affected storage/retention/backup/read-only/System Log/CLI/lifecycle
  suites (`test_retention.py`, `test_storage.py`, `test_storage_overview.py`,
  `test_v092_backup_recovery.py`, `test_recovery_tooling.py`,
  `test_ram_first_storage.py`, `test_cli.py`, `test_system_log.py`,
  `test_phase8_2c_events.py`, `test_phase8_2c_acquisition.py`,
  `test_lifecycle.py`): **passed**.
- PCU/EMS safety, audit projection, read-only consumer/EMS/CHINT/Activity/
  migration and viewer/resource suites (`test_ems_phase8_2a.py`,
  `test_pcu_phase8_2a.py`, `test_pcu_commissioning.py`,
  `test_pcu_dual_acquisition.py`, `test_pcu_dual_startup_gating.py`,
  `test_pcu_telemetry.py`, `test_ems_runtime.py`, `test_activity_log.py`,
  `test_chint_store.py`, `test_chint_web.py`, `test_chint_comparison.py`,
  `test_control_recent_events.py`, `test_v092_database_migration.py`,
  `test_v092_measurement_integrity.py`, `test_web.py`,
  `test_phase8_2c_resources.py`): **passed**.
- `test_storage_browser.py`: **passed**. Python compile of all changed/new files,
  `git diff --check`, and `scripts/test.sh docs` (166 files, 923 links): clean.

## 5. Independent review disposition

An independent adversarial read-only review of the complete uncommitted
WP-07/WP-08 diff was performed before commit. Findings and disposition:

- **Sidecar guard with `-shm` present but `-wal` absent could let SQLite
  recreate `-wal`** — fixed: a live WAL `mode=ro` open now requires BOTH
  sidecars present; shm-only or wal-only states are refused explicitly, and
  only complete absence of both sidecars can use the clean-closed main-file
  fallback. Added synthetic shm-only non-mutation coverage.
- **System Log marked audit sources available with no error when audit read
  failed/was refused** — fixed: audit loading returns an explicit error status;
  `audit_chains` and `gateway_command_audit` report unavailable with the error
  and history gap instead of available/event_count 0.
- **`recovery.py` read live WAL metadata with `immutable=1`** — fixed: clean
  closed/flat DBs keep side-effect-free immutable metadata, live WAL DBs with
  both sidecars are read through the guarded read-only WAL connection so
  committed WAL frames are included, and incomplete sidecars report unavailable.
- **EventLog accepted forged/non-hash rows as chain head and could prune stale
  tail cache rows after rotation** — fixed: row parsing now validates contract,
  sequence type, 64-hex hash/prev_hash and recomputed SHA-256 digest; tail load
  rejects out-of-order/duplicate lower-sequence rows and preserves the highest
  valid head; scan reads enforce strictly increasing sequences; cache pruning
  scans retained segments for the first valid sequence and clears stale cache
  if none remain. Added forged-hash regression coverage.
- **Viewer unavailable status lost on several query methods / SummaryStore
  generic-error status said available** — fixed: unavailable metadata/evidence
  extras added to remaining dict-shaped query paths; SummaryStore generic
  SQLite failure now sets `available=false` and an explicit reason.
- **Fresh-store incremental auto-vacuum was inert** — fixed: `Store` exposes
  bounded `incremental_reclaim(max_pages=64)`; retention runs call it after the
  passive checkpoint (legacy `auto_vacuum=NONE` stores skip), preserving
  existing direct-cleanup test semantics while fresh stores reclaim bounded
  pages. Added fresh/legacy reclaim tests.
- **Remote on-demand cap edge cases / no-progress pages** — fixed: exact-event
  cap performs a one-row confirmation probe before declaring truncation; page
  cap compares against the oldest initial-page sequence; duplicate/no-progress
  full pages are explicitly truncated; invalid full initial page is explicit
  rather than "complete with zero rows". Added cap/overlap tests.
- **Commissioning audit failures were not surfaced** — fixed:
  `SelectorRestorationJournal` exposes `audit_error`/`audit_failure_count`/
  `audit_status()` and coordinator run/recovery results include
  `selector_audit`; System Log PCU note no longer claims completeness without
  stating authoritative journal verification and retained-window projection
  limits.
- **Compaction temp-storage filesystem and live-WAL `-shm` claim** — fixed:
  compaction now preflights SQLite temporary storage capacity
  (`SQLITE_TMPDIR`/`TMPDIR`/temp dir) for working space plus reserve before
  creating files and reports `temp_storage_check`; validation wording no longer
  claims live-source `-shm` lock metadata is byte-immutable (source main/WAL
  evidence is not modified; read-only SHM read/lock state may update).
- **SystemLogRecorder pending increment race and no reopen after append
  failure** — fixed: queue insertion/pending accounting is atomic under the
  lock, overflow drop count only counts event/update items, failed
  append/update connections are closed and marked degraded with bounded reopen
  attempted before dropping subsequent events.
- **Lifecycle schema guard fail-open on unavailable sidecars** — fixed:
  `ReadOnlySqliteUnavailable` now fails closed with an explicit lifecycle error;
  existing non-database placeholder behavior is preserved.
- **Selector audit boolean coercion** — fixed: non-boolean non-null values for
  fixed-schema boolean audit fields are rejected instead of coerced.
- **Deferred-index contention assertion weakened by timing** — fixed: the test
  now sets an active-build window and requires a real acquisition commit while
  index creation is active; seeded-evidence hash read is side-effect free.

Residual review observations deliberately left as documented limitations rather
than widening scope: direct gateway-only selector-rule invocation outside the
local-acquisition dual/commissioning clients remains a gateway text-log path
(no gateway config/schema/permission changes were made; any gateway-layer
chained audit requires separate physical-control authorization); remote
reception metadata stays RAM-only with explicit labels; and the multi-page
remote cap remains bounded with explicit truncation.

## 6. Remaining limitations and deployment gates

- **Not deployed / not production verified.** Production databases,
  configurations, services, gateway, serial ports and physical selector paths
  were not touched. WP-07/WP-08 findings are at most offline/synthetic verified.
- **STG-01/STG-07 production footprint:** no production backup, checkpoint,
  VACUUM, compaction, retention change or space reclamation was performed. The
  existing large evidence stores still require an external/alternate destination
  with capacity, a verified backup and operator-approved offline maintenance
  (`compact`) before any physical footprint reduction. No production write-rate
  soak exists; the measured 29.91% reduction is synthetic and legacy stores keep
  their existing `auto_vacuum` (and therefore skip automatic incremental
  reclaim) until an operator-approved rebuilt copy is used. Compaction requires
  adequate free space on both the destination filesystem and SQLite temporary
  storage (`SQLITE_TMPDIR`/`TMPDIR`).
- **STG-06 semantics:** a cleanly closed WAL-header main file with no sidecars
  is read-only accessible without side effects via the bounded immutable
  main-file fallback; any live/inconsistent WAL state missing `-shm` is refused.
  Production permissions/deployment of the guard remain separate work.
- **STG-04/backup:** the new selector audit journals are durable local evidence
  but are not yet in a production complete backup/restore manifest; WP-09 must
  include them. Existing production `[pcu_dual]` remains disabled and no
  physical re-trial is authorized by this record. The historical trial writes
  remain external journald/text evidence only; no backfill was fabricated.
  Gateway-layer direct selector-rule invocation outside the local-acquisition
  dual/commissioning clients is still only in gateway logs; wiring gateway-side
  chained audit requires separate physical-control authorization/config change.
  System Log selector-audit projection is bounded by the local EventLog retention
  window and does not replace independent verification of the authoritative
  Omarchy selector-audit journals.
- **STG-05:** remote reception/projection metadata remains RAM-only between
  Viewer restarts; multi-page recovery is bounded (12 pages / 10,000 events
  on-demand) and reports truncation/gaps explicitly rather than guaranteeing
  unbounded replay. Remote endpoint/Viewer deployment remains separate.
- **Full release regression** was not run; focused affected-suite validation is
  the applicable risk-based level for this offline work package.
