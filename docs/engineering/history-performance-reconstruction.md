# History summary metadata, raw-block reconstruction and performance verification

Status: **the compact 60-minute full-resolution History implementation is
implemented, focused-tested and synthetically benchmarked, not yet deployed or
operationally verified**. Production remains on the verified Viewer-only
`06b3c03` deployment below; no owner/controller/gateway/Viewer deployment or
restart was performed for the compact 60-minute change. The preceding
2027-01-01 audit corrective
revision `06b3c03` is deployed to the Workstation Viewer as deployment
`20270101T112030Z-06b3c03919c6-9d2194ae3ac3-a66de1`, preserving `4e9adfe` as
the Viewer rollback target; both local acquisition owners (4e9adfe),
controllers and gateways were left unmodified. The first production deployment
of `b598fa3` was rolled back on 2027-01-01 after operational acceptance found
a concurrent writer/status metadata race causing intermittent full-table
summary scans and high read activity. Corrective commits `62631c5`, `b338dc4`
and `4e9adfe` resolved that race and a related scheduled-prune full-table scan;
`4e9adfe` is deployed and verified on both local acquisition owners and
remains the Viewer rollback target. See
[deployment revisions](../deployment-revisions.md#2027-01-01-viewer-only-06b3c03-deployment)
for the Viewer-only deployment/acceptance record,
[deployment revisions](../deployment-revisions.md#2027-01-01-b598fa3-regression-correction-and-4e9adfe-deployment)
for the 4e9adfe sequence, and
[deployment revisions](../deployment-revisions.md#2027-01-01-b598fa3-deployment-attempt-and-rollback)
for the rejected attempt.
The original synthetic benchmark below did not exercise concurrent status
polling with writer/prune transactions and therefore missed the first race.

Authority: `local_acquisition/ram_first.py` (`SummaryStore`, `RamHistory`,
`RamFirstRuntime.raw_history`), `local_acquisition/api.py`,
`local_acquisition/client.py`, `local_acquisition/owner.py`,
`reconstruction.py`, `web/history_reconstruction.py`, `web/routes.py`,
`web/snapshot_views.py`, `web/frontend/js/history.js`, focused tests
`tests/test_history_reconstruction.py` and
`tests/test_history_reconstruction_browser.py`.

## Read-only host baseline (captured 2027-01-01 before this change)

| Metric | omaMac / ARI (`inverter_home`) | Toshi / Labor (`inverter_lab`) |
|---|---|---|
| Hardware / OS resources | 4 logical CPUs, i7-2620M; 16.7 GB RAM (13.6 GB available); 1 TB SSD 6% used | 4 logical CPUs, i5 M520; 8.2 GB RAM (6.4 GB available); 480 GB SSD 9% used |
| Owner process | RSS ~184 MB, HWM ~230 MB; observed ~75.8% one core under active Viewer/history polling | RSS ~170 MB, HWM ~176 MB; observed ~10% one core |
| Local state | 645 MB: summaries 506 MB (WAL +5 MB), legacy measurements 110 MB, events 23 MB; 656,752 summary rows | 502 MB: summaries 434 MB (WAL +5 MB), events 61 MB; 536,497 summary rows |
| Acquisition cycle | interval mean 0.996 s, p95 1.21 s; duration mean 0.746 s, p95 0.829 s; recent failures/timeouts 0 | interval mean 1.005 s, p95 1.055 s; duration mean 0.804 s, p95 0.840 s; recent failures/timeouts 0 |
| Snapshot API | 48.0 KB / 5.0 ms local; 5.97 KB gzip | 41.9 KB / 6.3 ms local; 4.47 KB gzip |
| History query baseline | 60 min 1 ch 85 KB / 274 ms; 8 ch 676 KB / 518 ms; 15 min raw phase 572 KB / 327 ms | 60 min 1 ch 85 KB / 319 ms; 8 ch 675 KB / 390 ms; 15 min raw phase 571 KB / 369 ms |
| Snapshot storage/network | RAM ring 29,840 samples / 10,424 raw block rows; live writes ~8–77 KB/s sampled | RAM ring 30,322 samples / 11,129 raw block rows; live writes ~8–23 KB/s sampled |

The dominant history/status cost was not acquisition itself: `SummaryStore.status()`
executed `COUNT(*) WHERE resolution=?` (three times) and `MIN/MAX` over the full
~0.5–0.65 M-row summary table on every `Runtime.history()` call and every
`/v1/status`, reading ~155 MB in the synthetic 454 MB DB benchmark and taking
~211 ms before the actual ~2–15 ms summary query.

## Implemented changes

1. **Summary status metadata is O(1) and concurrency-safe on the request path.**
   `SummaryStore` initializes counts/bounds/oldest-newest once, publishes them
   under a short metadata lock, and marks writer/prune transactions in flight
   so an in-progress commit is never mistaken for an external SQL modification.
   It applies incremental deltas, bounds and the in-connection change counter
   only after successful commit, rolls back/cleans writer state on SQLite and
   unexpected non-SQLite failures, and verifies the change counter so
   manual/direct SQL edits still trigger an accurate one-time refresh.
   `/v1/status` and History return the cached committed snapshot without
   touching SQLite during writer/prune transactions; missing WAL/SHM sidecars
   still fail closed without side effects. Scheduled pruning now filters by
   `device_id/resolution/bucket_start` through the existing `summary_bucket`
   index (no schema change), avoiding its previous three full-table scans.
   `Runtime.status()` captures cheap values under the acquisition lock and
   performs ring/summary/session/file inspection outside it.
   `RamHistory.status()` no longer allocates/copies all sample timestamps.
2. **Bounded retained raw-block history is queryable directly.**
   `RamHistory` stores AC/PV/state raw observations with exact block
   timestamps, outcome/freshness/error, raw words or explicit null, catalogue
   and acquisition provenance. `GET /v1/history/blocks`
   (`ari_sofar_local_acquisition_raw_history_v1`) paginates those observations
   directly from the raw-block chronology with incremental `after` by
   `raw_block_id` (never enumerating the shorter decoded-sample ring) and
   exposes exact window/retention facts. No decoded rows, SQLite schema or
   permanent recording were added on acquisition hosts.
3. **Viewer on-demand reconstruction uses existing decoder/calculation code.**
   `reconstruction.py` decodes requested fields from retained raw AC/PV/state
   blocks with `decode_words` and derives calculated channels with the
   existing `derived()` implementation, preserving exact timestamps,
   provenance, catalogue/decoder identity, capacity-mask capability status,
   explicit failed/missing observations and stale-state withholding. The
   Viewer `history/series`, `history` and single-channel `local-history` paths
   return `resolution: exact_raw_reconstructed` and
   `history_source: omarchy_raw_reconstruction` for the previously unavailable
   AC voltage/phase-current/phase-reactive/PF fields and for calculated
   inverter/PCC/PV channels on `shared_snapshot` devices. Unsupported mask
   fields remain explicit diagnostic evidence and are excluded from qualified
   calculations.
4. **Incremental requests, bounded cache, correct pagination and errors.**
   A bounded per-device/block LRU (`history_reconstruction.py`: max 8 entries,
   max 1,024 observations per entry) caches only retained raw observations,
   uses proven continuous coverage and incremental tails, and clears on owner
   history-session change. Shared-snapshot `history/series` now implements the
   existing newest-page/`before`/incremental-`after` contract rather than
   repeatedly returning the stale first page. Invalid owner requests return
   400 `invalid_history_request` instead of being misclassified as
   `channel_not_recorded`; genuinely absent channels remain explicit
   `history_unavailable`; communication failures remain 503.
5. **Exact vs summary display is explicit.** `#chart-scale` and sample
   inspectors distinguish exact raw/reconstructed samples from
   minute/hour/day summary means (`mean/min/max/coverage`, "not raw samples"),
   and reconstructed/summary samples render their provenance and aggregate
   fields without querying legacy Viewer rows. The validated dense plotting
   worker is unchanged.

## Synthetic benchmarks and measured deltas (workstation, isolated temp state)

All synthetic runs used temporary SQLite/state under `/tmp/opencode`, fake
clockwise acquisition and synthetic transport; no production database or
hardware was accessed.

| Check | Result | Interpretation |
|---|---|---|
| Summary `status()` on 705,600-row / ~454 MB summary DB | Before: p50 **210.6 ms**, 154.9 MB read, plus 3 COUNT/MIN/MAX scans. After: **0.06 ms** cache hit with **0 SQL statements** on repeated calls; deliberate manual-SQL change triggers one bounded refresh then returns to cache. | Removes ~210 ms/request and the large read-I/O/CPU burst from every History/status request. |
| Concurrent writer/pruner + status polling (705,600-row / 268,976,208-byte summary DB; 4 pollers + writer + pruner) | 45 writer batches (3,150 rows), 3 prunes (8,400 removed), 5,389 status polls over 3.37 s: p50 **0.244 ms**, p95 **0.645 ms**, max **7.275 ms**; **0 full-table metadata scans**; final metadata counts/bounds matched authoritative SQL; no errors. Prune I/O after bucket-index predicate: **663,677 bytes / 0.001 s** vs **435,212,413 bytes / 0.271 s** before. | Reproduces and closes the missed race: concurrent status polling during writes/commits/prunes never scans metadata, and scheduled prune no longer reads the full table. |
| Summary `query` unchanged | 60 min 1 ch 1.92 ms / 0.43 MB read; 8 ch 15.04 ms / 2.3 MB read (current schema). | Request cost is now the actual query, not metadata scans. |
| Synthetic acquisition/storage, 300 cycles (same harness before/after) | Cycle wall avg 6.17 → 4.69 ms (noise; CPU 1458 → 1510 ms = **+0.17 ms/cycle, +3.5%** synthetic); RSS delta +13,772 → +14,564 KiB (**+0.76 MiB per 300 cycles**, ~2.3 MiB per 900-cycle 15-min ring); state writes **unchanged** (1,354,340 wchar), summary counts **unchanged**, state bytes **unchanged**. History synthetic 60 min 4 ch 3.6 → 1.1 ms; 15 min raw phase 4.9 → 3.3 ms. | No disk/summary schema growth; small bounded RAM/provenance metadata cost only. |
| Existing 15-minute raw history (900 synthetic cycles = 1,800 AC+PV observations) | Direct owner raw page: 1,800 observations, **1.60 MB JSON / 4.41 ms**; direct decode 900 samples: **12.3 ms / 0.80 MB JSON**; derived PV/PF series 900 samples: **150.6 ms**; incremental raw tail after cursor: **0 obs / 4.35 ms**. | Exact 15-minute missing-channel reconstruction is fast on the Viewer, uses existing raw blocks and no new Modbus/disk work; initial payloads are bounded/paginated and live polls are incremental. |
| 60-minute raw-block buffer investigation (1,024 vs 3,600 retained cycles, synthetic) | 3,600-cycle retention: +11.2 MiB synthetic RSS vs 1,024-cycle (47.6 → 58.8 MiB delta), 60-min raw full page **5,000 observations / 4.44 MB JSON / 23.9 ms** with `has_more: true` (7,200 total observations ~6.4 MB); 15-min raw scan slowed 5.7 → 20.6 ms because the ring scan widened; incremental tail after the first page 2,200 obs / 14.2 ms. A compact `array('H')`/metadata prototype reduces retained AC/PV/state record deep size from **37.3 MB to 3.45 MB (~10.8×)**. | Keeping full raw lists/objects for 60 min is **NO-GO as a default** (RSS + wider scan + multi-MB initial payload). A compact opt-in raw-block buffer is **conditionally feasible** (~estimated +2–4 MiB and bounded incremental pulls) if exact 60-minute missing-channel plots become required; not enabled in this change to preserve the measured lightweight-host envelope. |
| Simultaneous acquisition + Viewer query workload (synthetic parent/child, 300 cycles) | No load: cycle avg **4.96 ms**, p95 7.64 ms, CPU 1,620 ms. Continuous 15-min raw fetch + Viewer reconstruction load (32 queries in 1.59 s, 60-s window ~109 KB JSON, query p50 46.9 ms, reconstruct p50 0.7 ms): cycle avg **5.30 ms (+7%)**, p95 9.24 ms, max 11.75 ms, CPU 1,749 ms (**+0.43 ms/cycle**). | Even a saturating synthetic query rate (well above the browser's ≤4 s polling) did not block acquisition or create errors; the 1 Hz host cycle has ~750–800 ms duration and ample slack. |

## Concurrency regression correction and production verification (2027-01-01)

The deterministic regression is
`tests/test_summary_metadata_concurrency.py`: it pauses real insert, commit and
prune transactions while concurrent status polling runs, traces SQL to assert
zero full-table metadata `COUNT(*)`/`MIN/MAX` scans on ordinary polling, and
covers successful commit/prune metadata, SQLite and unexpected non-SQLite
failure cleanup, rollback, and one-time manual-SQL refresh. Focused validation
passed (`25 passed` across the new and existing summary/history/storage tests),
along with compile, `git diff --check` and the concurrent benchmark above.

Controlled `4e9adfe` deployment acceptance:

- **Toshi local acquisition owner** first (`10:29:33` UTC restart, PID `94224`):
  136 s observation (`10:29:42–10:31:58`) with 134 status polls p50 `7.31 ms`/
  p95 `14.51 ms`/max `28.14 ms`, 34 history polls p50 `13.98 ms`/p95
  `15.66 ms`/max `17.79 ms`; no errors, `success`/`complete_success` only,
  fresh snapshots (max age `1.06 s`), accurate counts/bounds
  (`measurement_rows=541023` exact sum), two scheduled prunes completed
  (`10:30:36`/`10:31:36`) with no read burst; `rchar` delta `47,215,332` bytes
  over 136 s.
- **Omarchy/ARI local acquisition owner** then (`10:34:08` UTC restart, PID
  `2993230`): 136 s observation with 134 status polls p50 `6.46 ms`/p95
  `33.87 ms`/max `60.03 ms`, 34 history polls p50 `9.09 ms`/p95 `12.46 ms`/
  max `49.4 ms`; no owner/summary/recording errors; fresh
  `success`/`complete_success`; metadata counts `648836+10929+525 = 660290`
  accurate across normal minute writes and scheduled prunes (`10:35:09` and
  `10:36:09`, including 60 old minute rows removed with counts decreased
  correctly). Owner read volume was dominated by normal open-browser/Viewer
  history-series polling; isolated probes read a bounded ~131 KiB per
  `/v1/status` call (p50 `3.51 ms`) and ~549 KiB per `/v1/history` call
  (p50 `6.79 ms`), with no full-table metadata scan. A post-Viewer 71 s sample
  confirmed status p95 `12.2 ms`/max `69.34 ms`, history p95 `17.27 ms`/max
  `25.28 ms`, one scheduled prune, no errors and fresh acquisition.
- **Viewer** updated to `4e9adfe` deployment
  `20270101T103744Z-4e9adfe3e0f1-c40c1d5ce18d-7deb56` at `10:37:44` UTC
  (previous `4e4606b` preserved); `/api/v1/application`, lifecycle status,
  both device interfaces, fresh cycles and empty active sessions/unresolved
  restorations verified. Exact direct/calculated reconstruction, Labor
  withheld calculations with `unsupported_source_evidence` reasons, 60-minute
  `window.retention_truncated=true` disclosure and summary-vs-exact distinction
  passed read-only checks.
- **EMS/gateway invariants** were preserved: ARI remained
  `active_regulation` with `write_count_boot=15`, restoration required
  true/verified false, same ownership/lease and profile `3/0/100/400`; Toshi
  remained `monitoring`/restored and stopped with `write_count_boot=14`,
  restoration false/verified true and Self-use `0/0/0` unchanged; gateway
  command-write counters remained `21/21/0` (ARI) and `6/6/0` (Toshi) with no
  ownership rejections, controller/gateway PIDs unchanged, and config/desired/
  authorization/original-snapshot hashes unchanged (only expected owner unit
  path and live controller execution timestamps changed).

## 2027-01-01 audit corrective follow-up (deployed Viewer-only and verified)

Status: **deployed Viewer-only and operationally verified** as `06b3c03`
deployment `20270101T112030Z-06b3c03919c6-9d2194ae3ac3-a66de1` at
`11:20:30` UTC; `4e9adfe` remains the preserved Viewer rollback target. Changes
are confined to the Viewer/frontend and Viewer HTTP reconstruction paths; no
owner, acquisition, Modbus, storage, schema or production configuration change
was made, and no remote owner/controller/gateway was restarted or modified.
Read-only live acceptance confirmed History rendering, incremental `after`
requests, sample provenance, exact/calculated reconstruction, retention
disclosure and fresh acquisition on both ARI and Labor; details are recorded
in [deployment revisions](../deployment-revisions.md#2027-01-01-viewer-only-06b3c03-deployment).

### Corrected audit findings

1. **Missing measurements are discontinuities, never zero.** `trend.js` now
   preserves null/undefined/non-finite entries as barriers for rolling mean/
   median, step/line/monotone paths and counter increments. The SVG and
   OffscreenCanvas worker paths pass missing values as non-finite barriers,
   exclude them from Y-axis scaling, skip false markers and expose explicit
   inspectable `.history-missing-measurement` failure markers while retaining
   the original sample/null/outcome/error evidence. Inspection displays `—`
   rather than `null`/zero. Genuine measured zeros remain ordinary finite
   samples and contribute to scaling and trends.
2. **History session recovery.** Failed requests now preserve the previous
   `history_session`, resolution, history source and reconstruction metadata
   alongside the previous samples. When a later response changes session,
   resolution or source, the obsolete cursor is invalidated and the full
   selected window reloads. Initial, incremental and failed-request paths
   exclude samples outside the selected time window.
3. **Proven raw-cache coverage.** `history_reconstruction.py` extends cached
   coverage only for a proven continuous cursor (`after` within the cached
   coverage tail or continuation from cached newest). An incremental cursor
   beyond cached newest invalidates coverage instead of stitching across an
   unknown gap; cache trimming never invents a coverage start, and
   `cache_complete_window`/`cache_hit` are only claimed when proven. The
   bounded LRU limits (8 entries, 1,024 observations) are unchanged.
4. **Bounded owner History transfers.** Ordinary shared-snapshot
   `/history/series` incremental `after` requests now pass the bounded
   `limit`/`after` cursor directly to the owner endpoint. Initial and `before`
   pages retain bounded full-window retrieval because the owner has no backward
   cursor; response metadata, exact timestamps and measurement provenance are
   preserved. Reconstructed-channel paths are unchanged.

### Focused verification and measurements

Added/updated focused regressions:

- `tests/test_frontend_modules.py`: missing-vs-zero trend/path/counter module
  assertions (including the `[100, null, 100]` reproducer and genuine zero).
- `tests/test_history_corrective_audit_browser.py`: SVG/worker missing-value
  rendering, scaling, trace/trend interruption, marker inspection and evidence
  retention, plus session-preservation/cursor-invalidation/resolution-change/
  window-filtering browser regression.
- `tests/test_history_reconstruction.py`: raw-cache cursor-gap coverage proof
  (IDs 1–11 cached, incremental after ID 20, then complete IDs 1–30) and
  shared-snapshot incremental owner pagination/metadata regression.
- `tests/test_history_reconstruction_browser.py`: fixture timestamps moved
  inside the selected window so the existing exact-vs-summary test validates
  the enforced window contract.

Measured synthetic before/after results (isolated temp state, no production
services or database accessed):

- **Incremental owner transfer volume (900 historical rows + 3 new rows):**
  before `1` owner request, `900` rows / `503,490` bytes (`limit=5000`,
  `after=None`); after `1` owner request, `3` rows / `2,387` bytes
  (`limit=3`, `after=897`) — **~99.5% fewer owner bytes (211× smaller)** while
  the Viewer response remained identical (`3` samples, `2,696` bytes).
- **Main-thread rendering and resources (4 series; median of 5 warm runs,
  Chromium):**
  - Dense OffscreenCanvas, 3,600 points/series, normal: main-thread
    `renderPlot` ~`11.2–14.4 ms` before/after (noise), frame ready
    `64.0→64.0 ms`, DOM `14→14` nodes, JS heap `5.27→5.21 MB`.
  - Dense OffscreenCanvas, missing+trend: main-thread ~`11.0–12.8 ms`
    (repeat run range overlaps; noise), frame ready `80.7→80.7 ms`, DOM
    `15→18` nodes (4 explicit missing markers), JS heap `5.27→5.31 MB`.
  - SVG, 100 points/series, normal: `17.5→16.7 ms` median (repeat
    `14.9→15.6 ms`), DOM `620→620`, heap `2.12→2.17 MB`.
  - SVG, missing+trend: `15.5→16.3 ms` median, DOM `621→618`
    (400→396 sample points + 4 missing markers), heap `2.12→2.15 MB`.
  Main-thread time and resource envelope remain effectively unchanged; the
  dense worker and bounded architecture are preserved.
- Focused tests after the corrections: `135 passed, 7 skipped` across the new
  and existing History/reconstruction/frontend/shared-acquisition/storage/
  measurement-integrity files; additional targeted control/performance and
  focus-mode History checks passed; compile, JS `--check`, and
  `scripts/test.sh docs` passed.
- **Deployment outcome:** **GO was approved and the Viewer-only deployment of
  `06b3c03` was completed and operationally verified** on 2027-01-01,
  preserving the `4e9adfe` Viewer deployment as the verified rollback target
  and making no owner/controller/gateway restart or configuration change.
  Live acceptance details are in
  [deployment revisions](../deployment-revisions.md#2027-01-01-viewer-only-06b3c03-deployment).

## Deployment recommendation and outcome

The original pre-deployment recommendation was **GO — deploy during a normal
maintenance window after successful focused validation**, with post-deploy
read-only verification on omaMac/Toshi: confirm `/v1/status` and History no
longer show the ~200–500 ms read-I/O spike, confirm snapshot freshness and
acquisition cycle timing remain at baseline, confirm missing AC
voltage/current and calculated channels reconstruct exact 15-minute samples
with explicit provenance/window flags, and confirm a 60-minute request clearly
marks raw retention truncation rather than silently showing a stale 15-minute
window. That outcome was subsequently achieved and operationally verified with
`4e9adfe`; see the concurrency correction and production verification section
above and the deployment record in
[deployment revisions](../deployment-revisions.md).

**NO-GO as default — enabling permanent 60-minute full raw-block retention or
any continuous full-resolution SQLite recording.** Re-evaluate the compact
opt-in 60-minute buffer only if exact 60-minute missing-channel plots are
required, using bounded pagination, the Viewer raw-observation cache and
incremental `after` requests; the prototype shows ~10.8× record-size reduction
but requires production implementation/benchmark verification on the older
hosts before enabling.

## Compact 60-minute full-resolution History implementation (2027-01-01)

Status: **implemented, focused-tested, synthetically benchmarked, then
deployed to both local acquisition owners and the Workstation Viewer as
`5e4c7f1` on 2027-01-01 and operationally verified with natural 60-minute
acceptance** (see [deployment revisions](../deployment-revisions.md#2027-01-01-compact-60-minute-history-5e4c7f1-deployment-and-controller-recovery)).
The implementation adds no Modbus requests, acquisition-frequency change,
summary/SQLite schema or permanent full-resolution recording, and no
owner/controller/gateway/inverter/control/config/EMS change. The implementation
task itself did not restart or modify production services (then Viewer
`06b3c03`, owners `4e9adfe`, controllers and gateways); the later controlled
deployment is recorded below and in deployment revisions.

### Implemented changes

1. **Compact 60-minute raw observation store.** `local_acquisition/compact_raw.py`
   and `RamHistory` retain raw AC/PV/state observations for 60 minutes by an
   explicit time bound (`raw_history_seconds=3600`) and safety cycle bound
   (`max_raw_cycles=3660`), independently of the decoded samples'
   `history_seconds=900`. Raw 16-bit words are packed as bytes; provenance and
   extra fields are frozen/shared per cycle; observation metadata, exact
   timestamps, outcome/freshness/errors, catalogue identity and provenance are
   reconstructed lazily on API output. Non-special block raw words used by
   `include_raw` are compacted too. Returned dicts/lists/provenance are fresh
   independent copies; missing raw words remain explicit `null`, and both
   time and cycle eviction are enforced without changing summary retention or
   configuration.
2. **Complete AC/PCC/PV exact reconstruction.** `reconstruction.py` expands the
   direct raw-reconstructable set to all recorded AC and PV block fields
   (phase/total active/reactive/reported apparent/frequency/voltage/current/
   power/PF fields) plus existing calculated inverter/PCC/PV channels,
   reusing the existing decoder, mask annotation and `derived()` code with
   exactly the same timestamps, provenance, capability restrictions,
   null/missing evidence and withheld-calculation semantics. Direct PCC
   channels no longer fetch the operating-state timeline; only calculated PCC
   estimates do. Owner `/v1/history/blocks` reports 60-minute raw retention
   (`decoded_history_seconds=900` separately) and explicit retention windows.
3. **Bounded Viewer cache and incremental/concurrent retrieval.** The Viewer
   raw-observation LRU remains bounded (8 entries, max 4,096 observations per
   entry, 5,000-row pages, max 40 pages) and now holds a complete 60-minute 1 Hz
   block. A per-device/block asyncio lock coalesces simultaneous series
   requests (for example L1/L2/L3/Total) so the full retained window is
   downloaded once; subsequent requests use proven cache coverage; `after`
   cursors still transfer only new tail observations and session/reset/cursor
   gap rules are preserved. No decoded series/derived results are cached.
4. **History UI retrieval, mixed-resolution labels and owner inspection.**
   History initial series pages use the bounded 5,000-row limit so a
   3,600-sample 60-minute series loads in one request (still bounded
   pagination). `#chart-scale` and per-series legend tags/`data-resolution`
   attributes identify mixed exact-raw/reconstructed and minute-summary
   series per series rather than labeling the whole chart globally. Owner
   RAM samples (`source="local_acquisition"`) inspect as retained shared
   local-acquisition RAM evidence without querying legacy Viewer
   `/samples/`/`/cycles/` rows or falsely reporting “no longer retained”;
   genuine deleted legacy Viewer samples retain their existing explicit 404
   behavior and narrow raw-word hydration is preserved.

### Focused tests and synthetic benchmark measurements

Focused synthetic regressions added/updated in
`tests/test_history_reconstruction.py` (compact 60-minute store semantics and
independent time/cycle bounds, failed/null raw evidence, owner retention
metadata, 4-series 14,400-sample exact retrieval and coalescing, incremental
tail, bounded pagination/cache) and
`tests/test_history_corrective_audit_browser.py` (mixed per-series resolution
identification and owner RAM sample inspection with zero legacy requests).
The reproducible synthetic benchmark is
`tools/benchmarks/bench_history_compact_60.py`; all runs used isolated
temporary state and loopback/synthetic fixtures under `/tmp/opencode` with no
production database, service or hardware access.

| Check (synthetic, isolated child processes where RSS is measured) | 15-minute baseline / comparison | Compact 60-minute | Interpretation |
|---|---|---|---|
| Owner 3,600 acquisition cycles (same 1 Hz fake transport/clock) | Cycle avg **4.926 ms**, p50 4.421 ms, p95 7.367 ms, max 16.037 ms; CPU 21,123 ms; RSS +52,068 KiB; 1,024 raw cycles | Cycle avg **4.946 ms**, p50 4.435 ms, p95 7.302 ms, max 20.004 ms; CPU 21,130 ms; RSS +56,632 KiB; 3,600 raw cycles | Cycle timing/CPU unchanged within noise; RSS delta only **+4,564 KiB (~4.5 MiB)** for the extra 45 minutes of compact raw retention. |
| Retained raw-buffer object graph (deep size, shared objects counted once) | Compact 15-min store **1.94 MB** vs materialized legacy full-dict store **4.31 MB** (2.22×) | Compact 60-min store **6.68 MB** vs materialized legacy full-dict store **15.16 MB** (2.27×) | Compact storage avoids full Python dict/list/provenance duplication; decoded ring sample rows (29,341), summary rows (4,270) and state/disk writes are unchanged. |
| Raw block query latency/transfer (`/v1/history/blocks`) | 15-min full AC+PV: 1,802 obs, **1.60 MB**, 1 page, 25.7 ms first / 12.75 ms median repeat; 60-min request on old 1,024-cycle ring truncated to 2,048 obs | 15-min: 1,802 obs, 1.60 MB, 1 page, 25.7 ms first / 12.75 ms median; 60-min complete: **7,200 obs, 6.40 MB, 2 pages, 87.3 ms total / 27.8 ms median first page**, `retention_truncated=false` | Complete 60-minute raw transfer is bounded and paginated; 15-minute query cost changed slightly only from the wider compact scan. |
| Viewer 4-series exact 60-minute History (14,400 samples) | 15-min 4-series (3,604 samples) cached response **97.5 ms / 3.83 MB** | 60-min initial **542.4 ms / 15.25 MB**; one owner raw fetch (**3,600 rows / 2.62 MB**), cache 1 entry/3,600 obs (max 4,096); rolling 4-series incremental **14.7 ms / 12.6 KB total**, owner tail **1 row / 1.9 KB** | Avoids repeated full-window downloads: four concurrent series share one owner transfer; live rolling updates are small and fast. |
| Viewer OffscreenCanvas rendering, 4 series (Chromium, isolated static frontend) | 15-min 3,604 samples: initial sync 11.4 ms/ready 30.9 ms; 20 rolling updates median 5.9 ms/ready 21.2 ms; heap +134.7 KB, DOM growth +4; select 9.8 ms | 60-min 14,400 samples: initial sync **24.1 ms**/ready **77.0 ms**; 20 rolling updates median **11.5 ms**/ready **54.2 ms** (max 23.9/71.5); longtasks 0; heap +**155.7 KB** after updates, DOM growth **0**; 1 worker; select **26.3 ms**; zero legacy requests | Dense OffscreenCanvas worker and bounded DOM/resource accumulation preserved; 60-minute data increases JS heap by ~1.5 MB but does not leak across rolling updates or create DOM growth. |
| Simultaneous owner acquisition + continuous Viewer query/load (child query process, 300 cycles) | No load: avg **4.810 ms**, p95 6.853 ms, CPU 1,551.8 ms. 15-min rolling load (p50 44.9 ms/query): avg 5.282 ms (+9.8%), CPU 1,707.6 ms; initial 0.79 MB | Compact-60 rolling load (p50 **46.5 ms**/query, p95 48.5 ms, 34 queries, incremental tails): avg **5.612 ms** (+16.7%, +0.80 ms/cycle), p95 9.031 ms, CPU **1,817.1 ms** (+265 ms over no-load); initial 2.41 MB / 3,300 rows + 2.5 MB total including tails; no errors | Load impact is modest relative to the 1 Hz cycle cadence and measured omaMac/Toshi headroom (~750–800 ms cycle duration at 1 Hz); no acquisition failures or summary growth. |

### Deployment recommendation (2027-01-01)

**GO — for a controlled, explicitly operator-approved deployment** of the
compact 60-minute implementation within the measured omaMac/Toshi performance
envelope: synthetic 60-minute retention adds ~4.5 MiB owner RSS over the
15-minute baseline, leaves cycle timing/CPU/summary storage/disk writes
effectively unchanged, keeps Viewer initial transfer bounded/paginated and
rolling updates incremental, and needs no additional Modbus or permanent
recording work. **NO-GO for deployment without explicit operator approval**:
production remains on Viewer `06b3c03` / owners `4e9adfe`; no owner, controller,
gateway, Viewer or production service was restarted or modified by this
change. A future deployment must follow the approved maintenance procedure
with post-deploy read-only verification of cycle timing/RSS on both owners,
60-minute exact 4-series History, incremental tails, retention-boundary
disclosure and unchanged EMS/gateway/control counters; **NO-GO** for permanent
full-resolution SQLite recording or unbounded raw retention.

The initial feature implementation task made no production deployment,
service restart, hardware/Modbus command, summary schema change, permanent
additional recording or EMS change. The later controlled `4e9adfe` deployment
and read-only acceptance (including owner restarts and no physical commands)
are recorded above and in
[deployment revisions](../deployment-revisions.md#2027-01-01-b598fa3-regression-correction-and-4e9adfe-deployment).

### Deployed outcome (2027-01-01)

`5e4c7f1` was deployed in staged order to both local acquisition owners and
then the Workstation Viewer, preserving previous `4e9adfe` owner snapshots/venvs
and the `06b3c03` Viewer deployment for rollback. Natural 60-minute acceptance
confirmed complete retained-window exact raw reconstruction on both devices:
Labor-first cold UI load rendered all four active-power L1/L2/L3/Total series
(`3,584` samples each, 4 bounded GETs, `1.96 s`, zero errors/legacy requests)
and ARI followed (`3,588` each, `2.10 s`); the read-only API probe returned all
28 AC/PCC/PV/voltage channels with `exact_raw_reconstructed`,
`omarchy_raw_reconstruction`, `retention_truncated=false` and zero failures;
owner post-acceptance observation stayed fresh `success`/`complete_success`
with unchanged summary counts and unchanged EMS/gateway counters/PIDs (details
in [deployment revisions](../deployment-revisions.md#2027-01-01-compact-60-minute-history-5e4c7f1-deployment-and-controller-recovery)).
One transient ARI controller ownership-renewal fault triggered by the owner
restart was recovered by one approved Start EMS action; the controller
correction (`ce30a46`) is implemented/focused-tested/pushed but not deployed.
