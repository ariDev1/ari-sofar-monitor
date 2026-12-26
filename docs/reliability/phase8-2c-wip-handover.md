# Phase 8.2C WIP Handover — ARI Workstation to Labor Workstation

Status: **historical WIP checkpoint, superseded by the [Phase 8.2C validation
record](phase8-2c-validation.md); offline/synthetic development only; not
deployed, not production verified**, 2026-12-26. This document preserves the
original ARI-to-Labor Phase 8.2C WIP state for provenance; later Labor fixes,
benchmarks, independent review disposition and validation results are recorded
in the validation record. Private evidence, databases, configurations and
credentials are **not** part of this commit and must not be transferred through
Git.

Branch: `feature/autonomous-ems-controller`

Base commit before this WIP: `f9a5b15` (Phase 8.2B published baseline)

WIP commit: this commit (see `git log -1`; parent `f9a5b15`)

Related documents:

- [Production readiness audit](production-readiness-audit.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md) — ACQ/NET/RES rows are intentionally
  **not** advanced to Offline verified in this WIP checkpoint.
- [Phase 8.2B validation record](phase8-2b-validation.md)

## 1. Completed workstreams (WIP, synthetic only)

### WP-05 acquisition/concurrency and snapshot efficiency

- **ACQ-01** `transport/shared_snapshot.py`, `acquisition.py`: cache timestamp
  recorded after fetch completion; condition-based single-flight refresh;
  bounded negative cache/backoff; last successful snapshot/provenance retained
  for diagnostics; snapshot timeout/unavailable classified as transport-lost so
  a failed cycle performs at most one snapshot request and stops instead of
  retrying every block.
- **ACQ-02** `local_acquisition/owner.py`: immutable completed snapshot
  publication under a short state-swap lock; `snapshot()`/`status()` compose
  non-aliasing copies without holding the acquisition lock during the serial
  cycle; dynamic freshness/mask/provenance semantics preserved.
- **ACQ-03** `local_acquisition/api.py`, `client.py`, `config.py`: HTTP/1.1
  keep-alive with Content-Length, connection close handling, socket timeout,
  bounded worker semaphore/backlog and explicit JSON `503 server_overloaded`;
  `SnapshotClient` bounded persistent connection pool with reconnect and
  gzip/deflate/ETag/304 support; default local API/client contract preserved.
- **ACQ-04** `owner.py`, `pcu_commissioning.py`: owner arbitrates a single
  cycle driver; commissioning claims the driver slot only when the normal
  loop is not driving; no concurrent `run_cycle()` calls from the
  commissioning HTTP handler; Phase 8.2A authorization/restoration/no-retry
  gates unchanged.
- **Regression fix** `acquisition.py`: shared-snapshot reads no longer take the
  local exclusive serial process/thread channel lock (Omarchy owner serializes
  physical reads/on-demand proxy); serial/gateway/remote RTU locks remain
  unchanged. The two Phase 8.2B channel-lock regression tests pass with default
  `/tmp` and isolated `TMPDIR`.

### NET-01 snapshot payload/compression

- Fresh successful blocks no longer duplicate raw words/provenance in
  `last_success`; failed/stale blocks keep labelled raw last-success evidence.
- Canonical provenance is shared/cached per sequence/session while each block
  still round-trips valid provenance and Phase 8.2B viewer catalogue/config/
  gateway validation.
- gzip/deflate negotiation, stable ETag/If-None-Match 304 caching, uncompressed
  backward compatibility and transparent Viewer client decoding.

### NET-02 Viewer shared snapshot cache and route efficiency

- `web/snapshot_views.py`: lazy thread-safe bounded per-device snapshot cache
  (64 entries), TTL clamped 0.5–1.0 s from device poll interval, single-flight
  fetch with timestamp after completion, bounded negative backoff, persistent
  SnapshotClient reuse, bounded per-snapshot latest projection cache/offload.
- `web/routes.py`, `web/application.py`: `/latest`, `/diagnostics`, `/devices`
  diagnostics and `/battery-energy-balance` reuse the shared cached
  snapshot/projection and offload projection work; balance combines energy+SOC
  history into one bounded query on the common path with raw-ring fallback;
  local-history incremental `after`/`cursor` support; runtime shutdown closes
  cached clients.

### NET-03 event cursors/tail reads and hidden-panel lifecycle

- `ems_controller/events.py`, `control/system_log.py`: bounded in-memory
  EventLog tail cache updated on append/load/rotation; near-tail `after_sequence`
  reads O(limit) without opening historical segments; Viewer per-source
  monotonic cursors request bounded deltas (`after_sequence`) with bounded
  recovery pages and explicit sequence-gap reporting; force/on-demand full
  queries remain compatible.
- `web/ems_controller.py`: events payload supports `after_sequence`,
  `before_sequence`, `order`, bounded limits, preserving status-token auth and
  response fields.
- `web/frontend/js/system-log.js`: WebSocket/live stream suspended when panel
  closed/hidden or hidden by focus mode, reconnects/catches up on open;
  collapsed-but-open remains live.

### NET-04 frontend history/balance and focus-mode fix

- `web/frontend/js/history.js`: persistent history steady-state refresh uses
  incremental `after` cursors, visible series only, omits `include_raw` during
  polling, dedupes by sample key and hydrates raw words on demand for inspected
  RAM samples; gap/order/partial semantics preserved.
- `web/frontend/js/measurements.js`: Battery Energy Balance cached/coalesced by
  device/window/snapshot key, skips polling while hidden/collapsed, throttles
  fresh/stale refreshes; unavailable reasons preserved.
- `web/frontend/js/workspace.js`: focus-mode scroll restoration now tracks the
  last stable scroll position, disables scroll anchoring across layout swaps,
  and restores across animation frames while preserving keyboard focus. The
  outstanding Phase 8.2B `test_focus_mode_browser.py` scroll regression now
  passes (`32 passed, 1 skipped` in full focus-mode file at workstream run).

### NET-05 tunnel, RES-01/02/03 resources

- **NET-05** `docs/ari-sofar-snapshot-tunnel.service.example`,
  `lifecycle.py`: `ServerAliveInterval=10`, `ServerAliveCountMax=2`,
  `TCPKeepAlive=yes`, `ConnectTimeout=10`, `RestartSec=5`; upper bound
  `10×2 + 10 + 5 = 35 s` (<45 s); loopback bind, StrictHostKeyChecking=yes,
  ExitOnForwardFailure=yes, BatchMode=yes preserved.
- **RES-02** `transport/modbus_rtu.py`: lazy persistent daemon I/O and close
  workers per transport session replace per-read/write/flush/close thread
  creation; hard monotonic deadlines, cancellation, quarantine, 20 ms gap,
  CRC/late-byte/no-retry semantics preserved. `gateway/server.py`: successful
  `gateway_request_done` logs moved from INFO to DEBUG; failure/warning/audit
  logs retained.
- **RES-03** `owner.py`, `ownership.py`: per-cycle ownership validation cache
  with mutation-generation invalidation and explicit fresh validation before
  PCU target-write dispatch; lease renewal/fsync only near TTL margin while
  reading/checking conflicts each cycle; PCU durable selector journal fsync
  semantics unchanged.
- **Restored snapshot publication** improved at the same time as ACQ-02; no
  change to Phase 8.2A/8.2B safety or measurement validations.
- **RES-01** bounded Viewer caches/projection copies and synthetic repeated
  request profiling; long-duration RSS/soak target (<200 MB / 24 h) remains
  unproven.

### Benchmark/measurement tooling

- `tools/bench_phase8_2c.py` (new): synthetic offline benchmark with
  `--source-root`, JSON output and summary, covering snapshot payload/gzip,
  shared-snapshot cache/failure amplification, snapshot latency, System Log
  cursor/delta read, persistent history refresh, repeated-request Viewer RSS,
  Modbus thread starts, gateway log levels and simulated slow-fsync ownership.
  Baseline and WIP JSON results remain outside Git under `/tmp/opencode/` and
  are not required to continue development.

## 2. Representative before/after benchmark results

All numbers are synthetic offline measurements from the committed benchmark
tool; baseline is `f9a5b15` and WIP is this commit. Baseline/current JSON files
used during development are `/tmp/opencode/bench_phase8_2c_baseline_f9a5b15.json`
and `/tmp/opencode/bench_phase8_2c_wip_final.json` (not tracked, not required).

| Area | Baseline `f9a5b15` | WIP result |
|---|---:|---:|
| Snapshot uncompressed (28 blocks, 25 success) | 59,146 B | **38,410 B (-35.1%)** |
| Snapshot gzip (level 6) | 4,333 B | **3,778 B** |
| `last_success` duplicate bytes | 21,260 B (35.94%) | **0 B** |
| Active `pcu_dual` synthetic snapshot | n/a | 44,164 B uncompressed / **5,502 B gzip** (≤6 KB target) |
| Shared-snapshot slow-fetch (0.8 s > 0.5 s TTL) fetches for 10 reads | 10 | **1** |
| Failed cycle fetches for 10 reads | 10 | **1** |
| Snapshot latency during simulated cycle p95 / max | 189.192 ms | **0.218 ms** (median 0.160 ms, direct p95 0.544 ms) |
| System Log steady-state second poll payload | 629,056 B | **223 B** |
| System Log large EventLog delta read median | 17.395 ms | **0.134 ms** |
| System Log large EventLog read median / max | 16.251 / 19.730 ms | **4.419 / 4.612 ms** |
| Persistent history full/incremental fixture payload | 72,551 / 1,046 B | 72,565 / 1,046 B |
| History payload reduction ratio (benchmark fixture) | 69.36× | 69.37× |
| Viewer 90-repeat RSS growth / plateau delta | 6,896 / 876 kB | 6,892 / 884 kB (separate workstream reported +268 KB RSS / 74,422 B tracemalloc over 200 repeats with stable 5 threads/19 FDs and 1.461 snapshot fetches/s under N=5 clients; no 24 h soak) |
| Modbus RTU thread starts per transaction (50 tx) | 7.02 (351 total) | **0.02 (1 total)** |
| Gateway `gateway_request_done` INFO / requests | 10/10 | **0/10** (10 DEBUG) |
| Ownership checks per cycle (simulated 200 ms fsync) | 41 | **1** (cycle 207.96 → 204.70 ms; one fsync remains) |

Workstream-focused synthetic validation already run during implementation
(individual runs, not one final integrated component suite): acquisition 168
passed; event/frontend 94 passed/2 skipped plus focus-mode 32 passed/1 skipped
and related Viewer tests; Viewer cache 126 passed; resources/gateway/lifecycle
127 passed; intermittent/full existing suites were not rerun continuously.

## 3. Outstanding tests and unresolved regression

1. **Unresolved cross-workstream regression (must fix first at Labor):**
   `tests/test_pcu_dual_commissioning_validation.py::test_accelerated_900s_production_paths_authenticated_http_viewer_browser`
   failed in an extra regression run: the new Viewer snapshot cache
   (`web/snapshot_views.py`/`web/routes.py`) served a snapshot at simulated
   sequence **640** while the owner had advanced to **642** (two cycles behind)
   during the accelerated 900 s authenticated HTTP Viewer path. This was
   reported by the acquisition workstream, which did not edit Viewer cache
   files. Diagnose cache freshness/single-flight/TTL vs owner publication and
   the simulated-cycle test assumptions; fix without weakening Phase 8.2B
   provenance/stale semantics or Phase 8.2A safety. Re-run the failing test and
   affected browser/commissioning suites after the fix.
2. **Integration validation outstanding:** no final combined component/release
   suite or independent adversarial review was run after all four workstreams
   were combined. The WIP commit intentionally leaves findings register ACQ/NET/
   RES rows un-advanced until that validation and fixes complete.
3. **Uncompressed snapshot target:** current synthetic uncompressed snapshot is
   ~38.4 KB (down from 59.1 KB), above the audit's ~20 KB stretch target;
   gzip target ≤6 KB is met (3.78 KB; active PCU 5.50 KB). Further reduction
   requires revisiting per-block provenance contract size while preserving
   Phase 8.2B MI-05 validation/round-trip semantics.
4. **RES-01 / RES-03 not closed:** synthetic repeated-request RSS stays flat at
   ~66 MB in the benchmark fixture (no growth proof of a leak; 24 h/<200 MB
   target pending); simulated ownership slow-fsync still incurs one 200 ms
   fsync in the benchmark cycle and PCU selector journal durability was
   deliberately left unchanged.
5. **Deployment/live acceptance pending:** NET-03 remote cursor/tail endpoints
   and local API keep-alive/gzip require approved Omarchy/Viewer/controller
   deployment/restart later; NET-05 tunnel unit change requires authorized
   unit installation during maintenance; no production deployment/restart,
   database/config change, private evidence transfer or physical command was
   performed; Git handover contains only reviewed-source-style code/tests/docs.
6. **Other documented limitations from workstreams:** remote event projection
   remains RAM-only (reception timestamps reset on Viewer restart); delta
   catch-up is bounded per poll (`500 × 12`) with subsequent polls continuing
   backlog; summary-resolution history raw words remain unavailable as before;
   full release regression not run.

## 4. Continue development at Labor

1. `git fetch origin` / checkout `feature/autonomous-ems-controller` and verify
   `git status` clean and `HEAD == origin/feature/autonomous-ems-controller`.
2. Reproduce and fix the 640 vs 642 Viewer snapshot-cache regression above.
3. Re-run focused Phase 8.2C tests, affected-component regression against
   `f9a5b15` plus mandatory Phase 8.2A/8.2B safety/measurement suites; inspect
   `tools/bench_phase8_2c.py` output if benchmark evidence is needed.
4. Update Phase 8.2C contracts/validation and findings register only after
   fixes and validation; run independent review and optional full release only
   under operator approval.
5. Do not add private evidence, databases, configs, credentials, `/tmp`
   benchmark artifacts or production state to Git.
