# Phase 8.3 Validation Record — Offline/Synthetic

Status: **offline/synthetic implementation and focused validation completed;
not deployed and not production verified**, 2026-12-26. No production
configuration/database/service/permission/backup/deployment/restart/hardware
communication, physical control, long-duration observation or full regression
was performed. Private evidence, databases, configurations and credentials are
not part of Git.

Branch: `feature/autonomous-ems-controller`
Base before Phase 8.3: `f5b61a0` (Phase 8.2E documentation/register commit)
Phase 8.3 implementation commit: `a10ff9b`
Follow-up independent-review fix commit: `edd3d41`

Related documents:

- [Reliability acceptance plan](reliability-acceptance-plan.md)
- [Remediation roadmap](remediation-roadmap.md) — WP-11 / DEP-11
- [Findings register](findings-register.md)
- [Consolidated production readiness assessment](production-readiness-assessment.md)
- [Phase 8.2E validation record](phase8-2e-validation.md)
- [Web API](../web-api.md)
- [Application lifecycle](../application-lifecycle.md)

## 1. WP-11 / DEP-11 — acceptance harness

Implemented `src/ari_sofar/acceptance.py` with CLI subcommands available both
as `python -m ari_sofar.acceptance ...` and `ari-sofar acceptance ...`
(`src/ari_sofar/cli.py`):

- **72-hour and seven-day read-only observation:** `observe --profile 72h` /
  `--profile 7d` (explicit custom/synthetic duration only for smoke/tests and
  marked `acceptance_eligible=false`). Pre-registers thresholds, planned
  duration, endpoint list, databases, annotations, recovery configuration and
  observer version in an immutable owner-only `pre-registration.json` with
  canonical threshold SHA-256. Resume refuses threshold/base/config drift after
  start. Samples are appended incrementally and fsync'd as private JSONL;
  `validate` recomputes the pass/fail summary without changing pre-registration.
- **Read-only boundary:** only fixed-path HTTP `GET` requests (redirects
  refused; no external GitHub/network endpoint), optional owner-only Basic
  token, no write method; SQLite inspected read-only through the shared sidecar
  guard (`query_only=ON`), writing no source/evidence files. Summary records
  methods, zero write requests and read-only boundary pass/fail.
- **Resource/storage monitoring:** `/proc` monitored process RSS/peak/threads/
  FDs/CPU ticks (the explicit `--pid` service process for production profiles,
  defaulting with recorded `pid_source=observer_self` only for explicit custom
  runs), filesystem available-space/reserve checks for configured watch/database
  paths, main/WAL/SHM sizes/growth and optional retention-state failure/
  backlog/staleness observation; evaluates post-warmup RSS growth, thread/FD
  growth, disk reserve, WAL bound and database growth. Production threshold
  defaults require an explicit target PID and recovery validation.
- **Measurement integrity and gap detection:** incremental cursor-based
  read-only analysis of cycles/blocks/measurements checking raw-before-decode
  persistence, raw-word slicing/provenance, request/response timestamps,
  catalogue/decoder identity, failed blocks claiming decode success, unexpected
  `not_attempted` successful blocks, storage errors, decode errors and
  overruns; cursor identity anchors detect SQLite rowid reuse/table retention
  resets without skipping evidence or producing stale false gaps. Detects
  untracked inter-cycle gaps and trailing acquisition silence from each
  device's last observed cycle to observation end, classifies gaps bounded by
  recorded communication failures, requires full-containment non-overlapping
  operator outage annotations, and fails unexplained gaps/errors. Also checks
  `/latest` projection provenance/raw presence and successful cycles without
  measurements, enabled-device/latest/endpoint coverage and acceptance-profile
  liveness (new cycles/measurements). Filesystem, database and configured
  retention metrics must be present in every sample (missing samples fail,
  not masked by an earlier good sample).
- **Recovery validation:** start/end read-only SQLite integrity/schema/FK
  checks via `backup.check_database` and optional WP-09 backup-manifest
  validation/rehearsal-backed profile evidence via `recovery.validate_backup_set`;
  production 72 h/7 d profiles require recovery inputs configured.
- **Machine-readable evidence:** `summary.json` and `samples.jsonl` in a `0700`
  run directory, files `0600`, containing thresholds/digest, observed/planned
  duration, endpoints/percentiles/errors/unexplained errors, version/running
  revision consistency, measurement/gap totals/classifications, resource and
  storage stats, recovery reports and explicit failure codes. No thresholds
  can be relaxed after start; malformed/truncated/mixed-threshold evidence and
  early/non-monotonic observations fail closed.

## 2. Isolated synthetic failure-injection coverage

New focused suite `tests/test_phase8_3_acceptance.py` uses temporary databases,
fake transports, loopback HTTP fixtures and a synthetic child process only:

- **Acceptance observation self-tests:** private evidence permissions,
  GET-only request log, pre-registration digest, summary validation, resource
  sampling, measurement/projection checks, recovery start/end validation,
  unexplained HTTP 5xx failure, collector-exception/tampered-threshold
  fail-closed summaries, unexplained gap failure vs full-containment explicit
  external-outage classification, trailing acquisition-silence failure,
  mid-run filesystem/database/retention metric disappearance failure, immutable
  thresholds/configuration on resume with idempotent completed-run resume,
  shared run-directory rejection, overlapping annotation rejection, cursor
  identity anchors across rowid reuse/retention, acceptance-profile liveness
  and 7-day manifest requirement, accelerated virtual-clock 72 h and 7 d
  observation profiles (cycles inserted throughout), CLI `validate`/`recovery`.
- **Communication loss:** synthetic transport failure records failed blocks and
  explicit failure cycle with no fabricated measurements/decode success; a
  subsequent healthy cycle writes raw-before-decode measurements; analyzer
  classifies recorded communication failure vs unexplained gap; recovery
  validation passes.
- **Graceful restart:** close/reopen SQLite store and continue acquisition;
  committed cycles/measurements preserved, unique cycle IDs, integrity/FK
  checks and measurement analyzer pass.
- **Power-loss simulation:** synthetic child process commits a cycle, enters an
  uncommitted transaction (marker file), is killed with `SIGKILL`;
  recovered store contains only committed evidence, uncommitted cycle absent,
  quick_check/FK/provenance checks pass.
- **Disk-full condition:** SQLite `PRAGMA max_page_count` fills the synthetic
  DB to force `SQLITE_FULL`; acquisition records explicit block storage
  errors and never records measurements for failed blocks; freeing synthetic
  capacity permits healthy recovery. This injection exposed and fixed a
  `storage.py` nested-savepoint error-handling bug where SQLite auto-rollback
  could mask the original disk-full error as `no such savepoint`; rollback
  handling now preserves the original error and resets transaction depth.
- **Concurrent clients:** 12 independent loopback client sessions issue
  concurrent read-only API GETs across version/application/devices/storage/
  compatibility/latest/raw/history endpoints; zero errors/5xx, valid raw
  provenance, no write endpoints and recovery validation pass.

## 3. Viewer header running revision

The Viewer header eyebrow now displays the version followed by the actual
seven-character running deployment revision when a managed deployment manifest
exists (example `v0.11.0 · f5b61a0`), with the full 40-character commit hash on
hover (`title`), preserving the compact one-line identity layout. It reads
`running_revision` from `/api/v1/application` (immutable deployment snapshot
manifest or explicit `ARI_SOFAR_DEPLOYMENT_MANIFEST` only), never working-tree
HEAD/local repository revision, makes no GitHub/external request, and displays
only the version with no invented revision/title for unmanaged processes.
`docs/web-api.md` and `docs/application-lifecycle.md` updated. Browser
coverage in `tests/test_browser.py` verifies managed text/title differing from
repository HEAD, compact layout metrics and zero external requests; unmanaged
fallback remains covered.

## 4. Focused validation run

All validation used isolated temporary databases, repositories, synthetic
transports/fake loopback services and temp files only; no production
data/service/device/hardware was accessed and no full release suite was run.

- `scripts/test.sh focused tests/test_phase8_3_acceptance.py -q`: **19 passed**
  (final suite after independent-review fixes, trailing/monitoring regressions
  and follow-up review fixes).
- Final combined focused run after all review fixes
  (`tests/test_phase8_3_acceptance.py`, `tests/test_storage.py`,
  `tests/test_phase8_2d_storage.py`, `tests/test_acquisition_control.py`,
  `tests/test_v092_backup_recovery.py`, `tests/test_pcu_phase8_2a.py`):
  **86 passed**; plus focused `tests/test_browser.py` version/header checks
  **2 passed**.
- Viewer browser/header checks: focused `tests/test_browser.py`
  version/header tests (**2 passed**), focused geometry checks (**10 passed**)
  and `tests/test_frontend_modules.py` (**30 passed**); no external GitHub
  request.
- Python compile of changed files and `git diff --check`: clean.
- `scripts/test.sh docs`: clean (169 files, 954 relative links).
- `scripts/test.sh component` (run during implementation before the final
  review-fix edits; affected suites revalidated with the focused run above)
  selected 65 affected files (control-safety regression set + affected
  frontend/API/storage suites): **671 passed, 4 skipped, 1 failed**; the single
  failure is a pre-existing baseline issue in
  `tests/test_electrical_visualization_browser.py::test_themes_layouts_and_responsive_widths_preserve_geometry`
  (`[data-panel-summary]:visible` count 10 vs 9), reproduced identically in a
  clean detached worktree at base `f5b61a0`; it is unrelated to these changes
  and recorded as an outstanding browser geometry/test-expectation issue.

## 5. Independent review disposition

An independent adversarial read-only review of the implementation and tests
was performed. All blocking/high-priority findings were fixed and covered by
focused regression tests:

- **Cursor reuse/empty-table skip and stale false gaps** — replaced max-rowid
  checks with identity anchors at the cursor row, clearing per-device anchors on
  reset; regression test covers same-rowid reuse and cursor-ahead retention.
- **Collector exception fail-open** — `http.client.HTTPException` handled as a
  failed request and sample/collector errors counted as unexplained failures;
  regression test injects a collector crash and verifies failing summary.
- **Zero-coverage/overrun acceptance** — added enabled-device/latest/endpoint/
  measurement-database coverage checks, acceptance-profile new cycle/
  measurement liveness, overrun threshold/failure, and 7-day backup-manifest
  requirement; regression test covers liveness/7d enforcement.
- **Tampered/missing threshold crash** — invalid threshold documents now return
  a fail-closed summary failure instead of KeyError/traceback; regression test
  removes a threshold key and checks CLI exit 2 with JSON summary.
- **Shared run-directory permissions/symlink** — existing run directories must
  be owner-only `0700`, symlinks refused; regression test verifies rejection.
- **Partial-overlap annotations** — annotations must fully cover a gap and must
  not overlap; test annotation range updated and overlap rejection tested.
- **Recovery/profile eligibility** — `require_recovery_validation` threshold is
  enforced, profile durations validated, 7-day requires backup manifest under
  threshold, and direct profile misuse fails.
- **Resume drift/healing** — resume rejects changed base/profile/duration/
  interval/databases/watch paths/endpoints/PID/backup/retention/recovery/
  annotations configuration and materializes a missing start-recovery report.
- **Resource monitoring** — post-warmup samples used for RSS/thread/FD,
  incomplete process metrics fail, explicit available bytes (no zero fallback),
  configured watch-path/database metrics required, retention missing/staleness
  checks, and explicit target-PID requirement supported.
- **Latest/stage-2 rollback integrity** — `/latest` provenance checks include
  `catalogue_id`/raw list/empty-success cycles; SQLite auto-rollback now marks
  prior stage-2 blocks explicitly failed and analyzer flags unexpected
  `not_attempted` successes; regression test injects auto-rollback.
- **Test quality** — removed vacuous request/loopback assertions and added
  database byte-integrity verification under concurrent read-only clients.
- **Viewer header** — independently verified compliant; added a string-type
  guard for `/api/v1/version` version values.

A focused follow-up verification by the same independent reviewer confirmed
the fixes above and identified two remaining fail-open issues, both fixed in
follow-up commit `edd3d41` with regression tests:

- **Trailing acquisition silence** — liveness previously checked only total
  new cycles; a device could acquire once and then stall for the rest of a
  72 h/7 d run. Evaluation now compares each device's last observed cycle to
  observation end and fails unexplained trailing gaps (classification/
  annotation aware); accelerated profiles insert cycles throughout and a
  dedicated trailing-silence regression test exists.
- **Mid-run monitoring metric disappearance** — filesystem/database metrics
  and configured retention state previously passed if present in any one
  sample. Evaluation now requires required metrics in every sample and fails
  missing sample counts; a regression test makes filesystem metrics and
  retention state disappear after the first sample.

Follow-up review also noted non-blocking bookkeeping edge cases (stage-2
multiple auto-rollback prior-marking was narrowed to the lost transaction
batch; resume evidence is expected to remain inside an owner-only run
directory). No production/live acceptance is claimed.

## 5a. Residual/pre-existing observations

- The component-selected browser geometry test failure above is pre-existing at
  `f5b61a0` and outside WP-11/header scope; it was not hidden or weakened.
- No live 72-hour/seven-day observation, production backup/restore rehearsal,
  production deployment, permission remediation, service restart or physical
  hardware validation was performed.

## 6. Remaining production prerequisites

See the consolidated
[production readiness assessment](production-readiness-assessment.md): exact
deployment prerequisites/blockers include B1 containment/operator approval,
B2 capacity/complete backup/verify/restore rehearsal, B3 config/unit/tunnel/
linger/permissions/launcher reconciliation, B4 dependency lock artifact hashes
and transactional environment verification, B5 isolated staging drills, B6
authorized production maintenance, B7 live 72-hour and seven-day acceptance,
and B8 separately gated physical/scientific follow-ups. **Verdict: NO-GO for
production deployment today; conditional GO for isolated staging/prerequisite
preparation.**
