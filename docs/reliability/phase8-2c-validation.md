# Phase 8.2C Validation Record — Offline/Synthetic

Status: **offline/synthetic implementation and validation completed at Labor
Workstation; not deployed and not production verified**, 2026-12-26. No
production configuration/database/service, real serial port, gateway, inverter
or logger was accessed, and no physical command was issued. Private evidence,
databases, configurations and credentials are not part of Git.

Branch: `feature/autonomous-ems-controller`

Base before Phase 8.2C: `f9a5b15` (Phase 8.2B published baseline)

Commits:

- `8d2ebbc` — WIP Phase 8.2C acquisition, network and resource checkpoint
  (historical handover preserved in
  [phase8-2c-wip-handover.md](phase8-2c-wip-handover.md)).
- `dafe055` — Labor validation fixes: bounded Viewer read executor, snapshot
  cache wall-clock freshness and cancellation serialization, PCU sparse
  summary bucket sealing, out-of-cycle PCU projection invalidation,
  commissioning interruption locking, persistent history cursor/source
  resets, ownership cache external-change/expiry observation, System Log
  projection cursor commit safety, and automatic dual-PCU UI qualification.
- `38cdba5` — seals a selected-PCU summary bucket immediately when selected
  continuity breaks (for example selector changes from PCU 1 to PCU 2), so
  the selected module's already-observed summary remains queryable without
  waiting for the generic max-gap timeout; regression from the component
  suite fixed.

Related documents:

- [Production readiness audit](production-readiness-audit.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md) — ACQ/NET rows and synthetic
  RES rows advanced only to their documented offline/synthetic states below.
- [Phase 8.2B validation record](phase8-2b-validation.md)
- [Energy accounting contract](energy-accounting-contract.md)
- [Measurement integrity contract](measurement-integrity-contract.md)
- [Web API](../web-api.md)

## 1. Fixes completed during Labor validation

### 1.1 Snapshot-cache 640 vs 642 freshness regression (NET-02 / ACQ-01)

`web/snapshot_views.py` previously keyed TTL only on real `time.monotonic()`.
Under the accelerated 900 s commissioning/Viewer simulation the owner clock
advanced several cycles inside one real TTL, so the Viewer could serve a
cached sequence 640 snapshot after the owner had published sequence 642, and
the Viewer projection could lag the owner. Cache freshness now requires both:

- monotonic elapsed time since fetch completion stays inside the bounded
  0.5–1.0 s TTL; and
- wall-clock elapsed time since fetch completion (recorded from the same
  owner-compatible wall clock) stays inside the TTL.

A backward wall-clock adjustment cannot extend cache life because the
monotonic bound still applies. Negative backoff remains bounded. The fetch
worker uses a per-entry sync lock so a cancelled HTTP task cannot allow two
workers to use the same persistent `SnapshotClient` concurrently.

The Viewer latest-projection cache key/token now also includes the
out-of-cycle PCU fields (`pcu_investigation`, `pcu_investigation_last_verified`,
`pcu_dual`, `pcu_dual_last_verified`), so an owner `republish_snapshot()` with
unchanged sequence/timestamps invalidates stale `/latest` projection data.

### 1.2 PCU exact summary intervals across minute boundaries (EN-01/EN-02)

`local_acquisition/ram_first.py` now defers PCU module summary rows until a
later PCU capture seals the bucket tail (or the bounded configured max-gap
expiry / explicit flush). A linear counter interval crossing a UTC minute
boundary is split exactly: the tail segment for bucket `B` is only emitted
after it is known, instead of being lost after the bucket was prematurely
finalized. Per-channel finalized tracking prevents a staggered second module
from re-emitting the first module's already-finalized row as `missing`.
Checkpoint schema v2 carries the pending observed/finalized metadata; no
counter or raw evidence is rewritten.

### 1.3 Commissioning single-driver safety and adjacent telemetry (ACQ-04)

`local_acquisition/owner.py` now performs max-cycle interruption/finish under
the same owner lock used across a complete `run_cycle()` (including
pre-dispatch, serial action and `apply_result`). A timeout/fallback can no
longer interrupt a transaction between a transmitted selector write and its
restoration accounting. While `run_forever` is the sole cycle driver,
commissioning observes published cycle snapshots for adjacent telemetry
without calling `run_cycle()` concurrently.

### 1.4 Persistent history cursor namespace reset and summary reconciliation
(NET-04)

`RamFirstRuntime.history` now returns `history_session`, `history_source`
(`raw_ram`/`summaries`) and `resolution`, and correctly labels raw-ring fallback
as `raw_ram`. The Viewer persistent-history client resets to a full window load
when the owner session or source/resolution changes instead of freezing on an
old numeric cursor. Summary-resolution polls still use incremental cursors and
periodically reconcile the full window to observe in-place summary updates.
Visible-series-only requests, `include_raw` omission and deduplication remain
unchanged.

### 1.5 Ownership cache external-change and expiry observation (RES-03)

`local_acquisition/owner.py` keeps the per-cycle validated ownership cache but
invalidates it when the lease file signature changes externally or when the
cached lease expiry passes, without reacquiring the file lock for every block.
In-process handover invalidation and explicit fresh validation before PCU
target-write dispatch remain. Renewal/fsync still happens only near the TTL
margin; one bounded lease fsync remains in the slow-fsync benchmark cycle.

### 1.6 Viewer resource bounds, thread stability and System Log safety
(RES-01 / RES-02 / NET-03)

`web/application.py` installs and pre-warms a fixed bounded read-only offload
executor (2–4 workers; bounded by device count) as the Viewer default executor
and a separate 2-worker monitor executor for blocking System Log remote
polling, both closed during runtime shutdown. Repeated Viewer requests no
longer lazily grow the interpreter default thread pool. The synthetic
200-request fixture reports stable `4 -> 4` threads, `19 -> 19` FDs and a flat
RSS/tracemalloc plateau.

`control/system_log.py` commits delta stream cursors only after projection
succeeds, commits state under the service lock, and records projection failures
without dropping the unprojected rows; the next poll retries from the unchanged
cursor.

### 1.7 Automatic dual-PCU UI qualification

`web/frontend/js/measurements.js` keeps the independent automatic dual-PCU
module telemetry live even when unrelated selected-module blocks are withheld
(for example missing selected-module `selector_check`). Selected-module
fallback/single-module paths remain explicitly withheld. Automatic data that is
present but not fresh does not clear the panel-level withheld attribution.

## 2. Independent review and disposition

An independent adversarial review of `f9a5b15..dafe055` was performed during
development (read-only; no hardware/production access). Findings and
disposition:

- **PCU commissioning max-cycle/in-flight action race** — fixed by locking
  interruption/finish against the owner cycle lock; adjacent telemetry now
  observed under `run_forever`; focused test added.
- **Staggered PCU module sealing duplicate/missing replacement** — fixed by
  per-channel finalized tracking and persisted checkpoint metadata; focused
  test added.
- **Persistent history cursor reset/source switch/in-place summary staleness** —
  fixed session/source/resolution reset and periodic summary reconciliation;
  focused browser/backend coverage added.
- **Viewer projection cache ignored out-of-cycle PCU republishes** — fixed by
  adding PCU signature fields to the projection cache key/token; test added.
- **Ownership cache hid external lease changes/expiry** — fixed with lease-file
  signature and expiry checks; test added.
- **Viewer read executor starvation/blocking shutdown concern** — separated
  monitor network polling onto its own bounded executor, expanded read workers
  to a pre-warmed bounded pool, and kept shutdown ordered; no long-duration
  soak claimed.
- **Cancellation during snapshot cache fetch / shared client concurrency** —
  serialized worker fetches with a per-entry sync lock and cleared in-flight
  state on cancellation.
- **System Log projection failure advanced cursor** — fixed by committing
  cursor only after projection succeeds; test added.
- **Automatic dual-PCU panel attribution over-relaxation** — fixed so only
  genuinely fresh automatic telemetry clears panel-level withholding; browser
  coverage added.
- **Residual limitation (not closed):** the persistent single Modbus RTU I/O
  worker can still be occupied by a timed-out blocking operation if the serial
  handle close does not unblock it; quarantine/disconnect/no-retry bounds are
  preserved and per-transaction thread churn was not reintroduced. Remote
  event initial baseline still does not replay events between the browser HTTP
  catch-up and first stream baseline; sequence-gap reporting and bounded
  catch-up remain explicit. Neither is a new Phase 8.2C regression.

## 3. Benchmarks (Labor synthetic run)

Committed tool: `tools/bench_phase8_2c.py` with `--source-root` and isolated
`--tmp-dir`; JSON outputs remain outside Git under `/tmp/opencode/`.

| Area | Baseline `f9a5b15` | Phase 8.2C `dafe055` |
|---|---:|---:|
| Snapshot uncompressed (28 blocks, 25 success) | 59,119 B | **38,404 B (-35.0%)** |
| Snapshot gzip (level 6) | 4,324 B | **3,769 B** |
| `last_success` duplicate bytes (25 entries) | 21,247 B (35.94%) | **0 B** |
| Shared-snapshot slow-fetch (0.8 s > 0.5 s TTL) fetches / 10 reads | 10 | **1** |
| Failed cycle fetches / 10 reads | 10 | **1** |
| Snapshot latency during simulated cycle p95 / max | 199.887 ms | **0.372 ms** (median 0.293 ms; direct p95 1.475 ms) |
| System Log steady-state second poll payload | 629,056 B | **223 B** |
| System Log large EventLog delta read median | 26.590 ms | **0.234 ms** |
| System Log large EventLog read median / max | 31.379 / 32.803 ms | **15.207 / 17.558 ms** |
| Persistent history full / incremental fixture payload | 72,535 / 1,046 B | **72,539 / 1,046 B** |
| History payload reduction ratio | 69.35× | **69.35×** |
| Viewer 90-repeat RSS growth / plateau delta | 6,808 / 848 kB | **6,604 / 864 kB** |
| Modbus RTU thread starts / transaction (50 tx) | 7.02 (351 total) | **0.02 (1 total)** |
| Gateway `gateway_request_done` INFO / requests | 10/10 | **0/10** (10 DEBUG) |
| Ownership checks / cycle (simulated 200 ms fsync) | 41 | **1** (cycle 214.173 → 223.022 ms; one fsync remains) |

The separate repeated-request Viewer fixture reports flat thread/FD counts
(`4 -> 4` threads, `19 -> 19` FDs; no 24 h soak).

## 4. Regression validation

All validation used isolated temporary databases, fake serial/loopback
fixtures and synthetic Viewer/browser routes only; no full release suite was
run (operator approval required by `AGENTS.md`).

- Focused Phase 8.2C/8.2B suites run during Labor validation (incremental
  batches after fixes; overlapping coverage intentionally reported as groups):
  - `tests/test_phase8_2c_acquisition.py`: **16 passed**
  - `tests/test_phase8_2b_energy.py`,
    `tests/test_numerical_reference_phase8_2b.py`,
    `tests/test_phase8_2b_measurement.py`,
    `tests/test_phase8_2c_viewer_cache.py`,
    `tests/test_phase8_2c_frontend_browser.py`,
    `tests/test_pcu_dual_commissioning_validation.py`: **81 passed**
  - post-review fix batch
    (`test_phase8_2b_energy.py`, `test_phase8_2c_viewer_cache.py`,
    `test_phase8_2c_frontend_browser.py`, `test_phase8_2c_events.py`,
    `test_ram_first_storage.py`, `test_pcu_dual_commissioning_validation.py`,
    `test_pcu_commissioning.py`, `test_phase8_2c_resources.py`): **72 passed**
  - earlier workstream batch (`test_phase8_2c_events.py`,
    `test_phase8_2c_resources.py`, `test_ems_phase8_2a.py`,
    `test_pcu_phase8_2a.py`, `test_pcu_dual_acquisition.py`,
    `test_pcu_dual_startup_gating.py`, `test_pcu_commissioning.py`,
    `test_shared_acquisition.py`, `test_ram_first_storage.py`,
    `test_energy_balance.py`, `test_v091_quality_reliability.py`): **172
    passed**
  - affected browser batch (`test_workspace_browser.py`,
    `test_system_log_browser.py`, `test_battery_energy_balance_browser.py`,
    `test_battery_history_browser.py`, `test_focus_mode_browser.py`):
    **passed** (1 skipped).
- Affected-component regression (`scripts/test.sh component --base f9a5b15`,
  70 selected test files): **966 passed, 6 skipped, 1 failed** in 967.53 s.
  The single failure was
  `tests/test_pcu_telemetry.py::test_pcu_integrated_energy_is_separated_by_module_identity`:
  single-selected-PCU summary rows waited for the generic max-gap timeout
  after selector continuity broke at the minute boundary. Commit `38cdba5`
  seals that bucket when continuity breaks; the failing test and the focused
  Phase 8.2B/8.2C/PCU/RAM/shared affected suites were rerun after the fix
  (**passed**). The complete 70-file component suite was not rerun a second
  time; targeted tests cover the changed `ram_first.py` dependency surface.
- Python compile and `git diff --check` passed; changed JS modules pass
  `node --input-type=module --check`.
- Documentation validation (`scripts/test.sh docs`): **passed — 165 files,
  912 links**; `git diff --check` passed.

## 5. Outstanding limitations and deployment gates

- **Not deployed / not production verified.** Omarchy owner/Viewer/controller
  deployment, production database/config changes, local API keep-alive/gzip/
  cursor rollout and restart remain separate approved operations.
- **NET-05 tunnel unit** change is in the example/lifecycle template only;
  installed user units were not touched (requires authorized maintenance).
- **NET-01 uncompressed stretch target:** synthetic uncompressed snapshot is
  ~38.4 KB, above the audit's ~20 KB stretch target; gzip ≤6 KB target is met
  (~3.8 KB fixture; active synthetic `pcu_dual` snapshot ~5.5 KB). Further
  reduction would revisit per-block provenance contract size while preserving
  Phase 8.2B MI-05 validation.
- **RES-01 / RES-03:** synthetic 200-repeat plateau and bounded thread/FD
  counts are flat; no 24 h/<200 MB production soak exists. One 200 ms lease
  fsync remains in the slow-fsync benchmark cycle and PCU durable selector
  journal fsync semantics were deliberately unchanged.
- **Remote event projection** remains RAM-only between Viewer restarts; delta
  catch-up is bounded per poll with explicit sequence gaps and backlog
  continuation. Summary-resolution history raw words remain unavailable as
  before; periodic summary reconciliation bounds in-place update staleness.
- **Full release regression** was not run; component validation is the
  applicable risk-based level for this branch. No production deployment or
  physical command is implied by this record.
