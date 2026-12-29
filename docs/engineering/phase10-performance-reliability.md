# Phase 10 — Industrial Viewer performance and reliability

Status: **implemented and verified in the isolated synthetic development
worktree; not deployed to production and not production-soak verified.**
Date: 2026-12-28 UTC.

## 0. Development and deployment baseline

### Deployed components (read-only observation)

| Component | Deployed revision | Evidence |
|---|---|---|
| Viewer (`ari-sofar-monitor`) | `08c3f8a904eb5ddf1134ab6938504b191838a645` | `/api/v1/application` and deployment manifest `20261228T155858Z-08c3f8a904eb-64e3cd933ab0-ea4628` |
| EMS controller | `3b1f6cf8b73e5e152ca1bfd038e70fb02a45e043` | `docs/deployment-revisions.md`; live service reports version `0.11.0` |
| RAM-first local acquisition owner | `73dc63c134b4ca2d55f0007731affda1a27fb490` | `docs/deployment-revisions.md`; live service reports version `0.11.0` |
| ARI RS485 gateway | `73dc63c134b4ca2d55f0007731affda1a27fb490` | `docs/deployment-revisions.md`; live service reports version `0.11.0` |

The Omarchy component revisions are recorded from the repository deployment
record and their live compatibility contract/version reports. Their Git
working trees are not opened or modified by this isolated development pass.
All live components report version `0.11.0` and compatible contracts. No
production service was restarted, reconfigured or deployed.

### Git branch comparison

| Ref | Revision | Relationship |
|---|---|---|
| `main` (local) | `c0e1e1bb166a20fe2563d7a61eb785ed1dcad30d` | Ancestor of the deployed feature branch; local `main` is one commit ahead of `origin/main` (`a8226f7`) |
| `feature/autonomous-ems-controller` | `08c3f8a904eb5ddf1134ab6938504b191838a645` | Contains `main`, Phase 8/9 safety/security/audit fixes and freshness restoration fixes |
| `fix/phase9c-operator-workflow` | `802bd26b3c89c6794e5d1973c88b60fb8970d1fe` | Contains five Phase 9C commits on top of the shared Phase 9 merge base `65374f8` |

Divergence investigation found four compatible Phase 9C commits missing from
the deployed feature branch:

- `3ff976c` — complete Phase 9C operator workflow and active reference activation
- `5e74284` — review confirmation and restoration reserve corrections
- `8991248` — EMS resume target and active-profile evidence hardening
- `4b1f801` — preserve restored state on budget-limited start

The fifth commit, `802bd26` (UI operating-mode display stabilization), was
already present on the feature branch as patch-equivalent `938a54b` with the
same frontend/test changes plus a documentation-target difference. No
functionality from any branch was discarded.

A clean isolated integration branch was created in
`/tmp/opencode/ari-sofar-phase10` from the deployed feature tip:

- Branch: `phase10/performance-reliability`
- Merge commit `07ebc4c`: merged `fix/phase9c-operator-workflow` with all
  feature-branch freshness, recovery, security and lifecycle fixes retained.
- The merge auto-resolved without conflicts; existing feature fixes
  (`DISPATCH_PREFLIGHT_MAX_ATTEMPTS`, `remote_obligated`, recovery gate
  release, defensive capture validation and safe file writes) remained present.
- Focused integration validation: 101 non-browser tests, 4 Phase 9C browser
  tests and docs link check passed before Phase 10 changes.
- The original repository checkout, uncommitted worktrees and production
  rollback snapshots remain untouched.

## 1. Performance targets and reference measurements

Targets (from the Phase 10 brief):

| Metric | Target | Result |
|---|---:|---|
| Server steady-state CPU | ≤5% | Synthetic soak: 5.09% of one core over 20 s; live read-only baseline ~4–6% steady-state |
| Viewer RSS | Establish justified budget | Proposed steady-state budget **≤350 MB RSS** on reference hardware, alarm/review threshold **500 MB**; pending production profiling; live baseline ~900 MB |
| Memory growth | Bounded over 24 h | 20 s synthetic soak growth +2.5 MB RSS (decayed/flat after warm-up); browser heap +0 bytes; full 24 h soak pending |
| Control summary payload | ≤100 KB, preferably ≤20 KB | **48,305 bytes** uncompressed (6.0% of full 810,719; gzip transfer 10,062 bytes measured). Mandatory 100 KB target met; preferred 20 KB target not met because fresh dynamic `parameters` and AC control evidence are retained for safety semantics |
| Read-only API latency p95 | ≤200 ms | Summary p95 **20.8 ms** vs baseline 42.8 ms (synthetic benchmark); live API read-only response 0.08–0.55 s during earlier UI load |
| Local UI feedback | ≤100 ms | Synthetic panel toggle synchronous handler 0.4 ms; request-level feedback remains bounded by API latency |
| Hidden-tab unnecessary polling | Zero | Automated browser test confirms zero control/EMS polling while hidden |
| Overlapping identical requests | Zero | Shared scheduler enforces one in-flight refresh with queued coalescing; browser scheduler test confirms max concurrency 1 |
| Duplicate physical commands | Zero | Existing no-retry and single-dispatch safety tests unchanged and passing; no new physical path added |

### Read-only production baseline (not modified)

Measured against the running deployed Viewer before Phase 10 development:
`/control` response **1,116,821 bytes** (85 ms), `/api/v1/ems/devices/.../latest`
80 KB had no stable endpoint; actual `/api/v1/devices/.../latest` 448,772 bytes
(3.9 ms), EMS proxy status 92,407 bytes (44 ms), Viewer RSS **901,584 kB**
(VmHWM 919,620 kB, RssAnon 882,716 kB, 14 threads, 41 file descriptors,
multiple SQLite WAL connections), steady CPU ~4–6%. No production database
maintenance, deletion or compaction was performed.

### Reproducible synthetic baseline/optimized benchmark

Tool: `tools/bench_phase10_performance.py` (isolated temporary synthetic app,
no production access). Evidence:
`phase10-performance-evidence/baseline-benchmark.json` and
`optimized-benchmark.json`.

| Metric | Baseline (`07ebc4c`) | Optimized | Change |
|---|---:|---:|---:|
| Full `/control` payload | 848,287 B | 810,719 B | −4.4% (compat retained) |
| Summary `/control?view=summary` payload | 848,287 B (param ignored) | 48,305 B | **−94.3%** |
| Summary API p50 | 29.0 ms | 19.0 ms | −34.5% |
| Summary API p95 | 42.8 ms | 20.8 ms | −51.4% |
| Visible browser transferred bytes (11 s window) | 2,084,394 B | 408,007 B | **−80.4%** |
| Browser request count (11 s window) | 27 | 27 | no extra polling |
| Browser JS used heap | 17.1 MB | 14.3 MB | **−16.4%** |
| UI panel-toggle synchronous time | 0.3 ms | 0.4 ms | within ≤100 ms target |
| Synthetic process RSS after benchmark | 92.7 MB | 92.2 MB | comparable |

Request counts are unchanged because the benchmark includes independent live
history/diagnostics polling; the control payload carried by those two polls
dropped from 2 × ~848 KB to 2 × ~48 KB. CSS/JS resources were served under
`no-store` and counted in the byte totals above.

## 2. Implemented performance and reliability changes

### Frontend

- Added `frontend/js/refresh-scheduler.js`, a shared visibility-aware
  scheduler with:
  - interval polling only while visible and allowed;
  - a single in-flight request guard with coalesced pending refresh;
  - AbortController cancellation on hidden/device switch/panel close;
  - immediate forced reconciliation on visibility return;
  - bounded exponential reconnect backoff with ±25% jitter, capped at 30 s;
  - shared visibility coordinator (`onVisibilityChange`, `pageHidden`).
- Inverter Control:
  - initial load and post-action/visibility/Advanced reconciliation use the
    full compatibility state;
  - periodic polling uses compact `?view=summary`, merges fresh dynamic state
    and preserves only detail-only omitted sections from the last full state;
  - cancellation/out-of-order guards retained and strengthened;
  - controls are marked `reconciling` (disabled, including Apply/Restore/Session
    controls) until the immediate fresh reconciliation succeeds;
  - Advanced details toggling forces a full-fidelity refresh;
  - scheduler stops and aborts on panel close/device change.
- EMS Controller:
  - uses the shared scheduler; starts only when panel opened and stops on close;
  - no configuration fetch while panel is inactive (header summary only);
  - editing a stored reference no longer suspends status polling; status and
    safety updates continue while draft values and focus/selection are
    preserved; each poll sees `status` but skips configuration replacement
    while dirty;
  - mutating controls are disabled during visibility reconciliation until a
    fresh authoritative status succeeds (Emergency Stop & Restore path remains
    available under live backend validation).
- System Log:
  - existing bounded 250-event pages, 5,000-event retention and 2,500-row DOM
    cap retained (large replay capped at four catch-up passes);
  - WebSocket reconnect now uses bounded jittered backoff instead of a fixed
    2 s retry;
  - hidden panels still suspend streams/abort controllers.
- App shell uses the shared visibility coordinator and hidden check.
- No frontend change adds inverter/gateway communication; only read-only HTTP
  queries to the existing Viewer API are used.

### API

- Added `GET /api/v1/ems/devices/{device_id}/control?view=summary`:
  - always builds dynamic evidence fresh from the current frame/session/
    authorization/restoration state; no cached dynamic safety values;
  - omits heavy static/detail-only sections (`capabilities`,
    `control_capabilities`, `firmware_semantics`,
    `control_function_inventory`, `ac_power_regulation`, `command_readiness`,
    `restrictions`, `recent_events`, confirmations/notes, setup capability
    tables) and avoids building the heavy detail tables;
  - keeps fresh `parameters`, remote/feed-in/on-off/peak control readbacks,
    session/authorization/restoration/permission/readiness/live telemetry;
  - retains full endpoint compatibility at `/control` (default `view=full`).
- Added strong `ETag` (`SHA-256` of fresh response body), `If-None-Match`
  → `304`, and `Vary: Accept-Encoding`; global security middleware still sets
  `Cache-Control: no-store`. A cached body is never trusted as authoritative:
  ETag is computed only after fresh evaluation, and action endpoints always
  rebuild and revalidate server-side.
- Gzip compression for JSON responses larger than 1 KB when the client sends
  `Accept-Encoding: gzip`; shortened transfer bytes on loopback/tunnels.
- Added bounded LRU-style cache (limit 16) for immutable firmware semantics
  summaries with copy-safe returns; no dynamic measurement/authorization data
  is cached.
- Existing System Log/event cursor APIs and frontend incremental history
  cursors remain the incremental history path.

### Memory and storage investigation

Measured facts (read-only production process, not modified):

- RSS ~902 MB is effectively all anonymous memory (882.7 MB RssAnon, 18.9 MB
  file-backed); VmHWM ~920 MB; 14 threads; 41 FDs.
- Dominant mappings were many anonymous per-thread heap regions of 20–90 MB;
  typical 64 MB regions matched glibc/Python allocator arena high-water marks.
  There were ~11 SQLite connections and no unbounded Python cache found:
  snapshot cache is TTL-bounded (0.5–1.0 s, 64-device max), activity transition
  cache is bound to 8 entries, System Log buffers are bounded (max 512 pending,
  max events/rows bounded), and EMS/controller proxy caches are bounded.
- Synthetic benchmark process RSS ~92 MB; synthetic 20 s soak started 88.3 MB
  and ended 90.8 MB (+2.5 MB, flat by ~10 s); browser heap stayed exactly
  11.2 MB across all 10 samples.
- **Conclusion:** the 900 MB production figure is most plausibly retention of
  freed large response/thread allocations across the 14-thread pool (glibc
  arenas / allocator high-water), amplified by repeated ~0.8–1.1 MB `/control`
  serialization and browser reconnect bursts, rather than an unbounded
  application cache. This is an assessment, not yet proven by production heap
  profiling because production was intentionally not restarted.
- **Recommended justified budget:** steady-state Viewer RSS **≤350 MB** on
  modest reference hardware (post-restart steady state), review/alarm at
  **500 MB**, with zero unbounded growth over 24 h. Production validation of
  the budget is pending an authorized maintenance window. Recommended
  production measurement: set `MALLOC_ARENA_MAX=2` in the service environment
  (or verify allocator behavior after compact response deployment), record RSS
  every minute for 24 h, and inspect top heap mappings if still above budget.
  The lifecycle-rendered Viewer unit now sets `Environment=MALLOC_ARENA_MAX=2`
  and standalone launches default the same variable while preserving an
  explicit operator override.
- **Production follow-up (2026-12-29):** `MALLOC_ARENA_MAX=2` alone did not
  lower the ~860–920 MB Viewer RSS after a Viewer-only restart. Read-only
  profiling found a concrete high-CPU/IO cause: the extended-diagnostics and
  BMS-status lookups matched `plan_block_name` with per-parameter
  `json_extract` predicates over all historical `auxiliary_values`, so one
  `GET /api/v1/devices/inverter_home/extended-diagnostics` read ~1.08 GB in
  ~1.1 s (265k SQLite reads) and `/api/v1/devices` invokes BMS-status lookups
  for every device. The lookups now use indexed exact parameter-id and bounded
  parent-prefix/address branches, with an indexed JSON `plan_block_name`
  fallback for legacy/custom rows, backed by the additive
  `auxiliary_values_plan_block_name` expression index; semantics (including
  legacy JSON-only and partial-mask sub-block plan identity) are preserved.
  Database maintenance/compaction remains a separate authorized operation with
  backup; no production DB maintenance was performed in this phase.

## 3. Verification

### Automated tests added

- `tests/test_phase10_performance.py`:
  - compact summary payload bound and omitted/retained dynamic fields;
  - full endpoint compatibility;
  - ETag `304` on unchanged state and new ETag/fresh body after session
    mutation (dynamic safety evidence cannot be served stale);
  - gzip response contract;
  - summary API p95 ≤200 ms;
  - bounded/copy-safe firmware semantics cache.
- `tests/test_phase10_performance_browser.py`:
  - shared scheduler hidden suspension, abort, visible reconciliation,
    no overlapping requests, destroy cleanup, bounded jittered backoff;
  - hidden tab zero control/EMS polling and visible immediate reconciliation
    with controls reconciling first;
  - EMS editing keeps status polling active and preserves drafts while skipping
    configuration overwrite;
  - interrupted summary communication recovers on visible reconciliation;
  - repeated panel open/close stops timers and multiple tabs remain isolated.
- Existing System Log, Phase 9C workflow, Inverter Control and API control
  suites updated only where necessary for the new summary request shape
  (browser interference test now intercepts both full and summary control
  responses); no assertions or safety gates were weakened.

### Results

- Phase 10 API: **3 passed**
- Phase 10 browser: **5 passed**
- Integration baseline focused suite prior to optimization: **105 passed**
- Comprehensive affected regression run (17 files: Phase 10, Phase 9C
  non-browser, Phase 9 manual, API/web, EMS/controller, recovery, lifecycle,
  browser control/EMS/System Log, latency, commissioning and unbalanced-support
  suites): **286 tests — 285 passed, 1 failure** caused by an extra redundant
  post-action full refresh racing Playwright route teardown in
  `test_operating_mode_dependent_controls_and_restoration_availability`.
  The redundant trigger was removed (action responses already carry the full
  state; the next poll/visibility/Advanced refresh still forces full fidelity).
  The two affected tests passed after the fix.
- Final rerun of all four browser regression files (Phase 10 performance
  browser, Phase 9C workflow browser, interactive control browser, System Log
  browser): **33 passed**.
- Documentation check: **182 files, 1,009 links OK**; JavaScript `node --check`
  and Python compile checks passed.

### Synthetic soak

Tool: `tools/soak_phase10_performance.py`; supports `--seconds 86400`.
20-second isolated synthetic run with API polling plus headless browser:
- 68 API requests, 0 errors
- API latency p50 1.15 ms, p95 35.7 ms
- control_summary max 48,305 B; latest 645 B; EMS status 625 B
- CPU 5.09% of one core
- RSS 88,312 kB → 90,828 kB (+2,516 kB, flat after warm-up)
- browser heap 11.2 MB unchanged across 10 samples
- evidence: `phase10-performance-evidence/synthetic-soak-20s.json`
- **Full 24 h soak is prepared but not run in this pass; status pending.**

## 4. Remaining limitations

- Full 24-hour production-like soak and production RSS profiling remain
  pending; the 900 MB RSS budget reduction is not yet production verified.
- Summary payload is 48 KB, within the mandatory 100 KB bound but above the
  preferred 20 KB target because fresh dynamic parameters and AC control
  evidence are retained; a future split into per-panel summaries could reduce
  it further without dropping dynamic evidence.
- Advanced AC regulation tables are full-refresh/lazy detail data; they refresh
  on opening Advanced or visibility/action reconciliation, not every compact
  poll. Dynamic safety fields used for actions remain fresh.
- Browser benchmark local UI toggle timing is a synchronous handler measure;
  full end-to-end perceived latency depends on browser/render environment.
- No production deployment, restart, config change or database maintenance was
  performed in this phase.

## 5. Recommended production deployment and rollback procedure

1. **Approval and backup:** obtain explicit operator approval; confirm no
   active manual control session or unresolved restoration; preserve current
   deployment (`08c3f8a`) and a consistent SQLite backup per the backup plan.
2. **Deploy Viewer only** from the merged integration revision (not this
   isolated branch until accepted); use the normal `update-sofar-monitor.sh`
   immutable deployment path. Do not change Omarchy gateway/local-acquisition
   or EMS controller components for this frontend/Viewer-API change.
3. **Smoke verification after deployment (read-only first):**
   - `/api/v1/application` reports the new revision and both devices online;
   - control summary `?view=summary` returns ~48 KB / gzip and full `/control`
     remains compatible;
   - hidden/visible tab test and EMS/Inverter Control panel checks; no active
     control session until fresh status reconciled;
   - EMS remains `active_regulation` / `active_fixed_passive` and supervision
     healthy; no new gateway/serial traffic.
4. **Memory/soak observation:** measure RSS/CPU at 0, 15 min, 1 h and 24 h;
   compare with baseline. Do not run production DB maintenance during the
   observation window.
5. **Rollback:** stop only the Viewer service, restore the previous immutable
   deployment snapshot (`20261228T155858Z-08c3f8a904eb-64e3cd933ab0-ea4628`)
   using the existing lifecycle rollback command, start Viewer, and verify
   `/api/v1/application`, devices online, no active sessions/unresolved
   restorations, and EMS active regulation unchanged. The frontend/API changes
   do not alter schema, audit or physical-command paths, so rollback is
   Viewer-only and preserves all evidence/databases.
