# History summary metadata, raw-block reconstruction and performance verification

Status: **implemented and synthetically tested on `feature/history-plot-worker`
(branch work on top of `85763f4`); production deployment of `b598fa3` was
attempted on 2027-01-01 and rolled back after operational acceptance found a
concurrent writer/status metadata race causing intermittent full-table summary
scans and high read activity.** The current running Viewer/owners are the
pre-attempt revisions; see
[deployment revisions](../deployment-revisions.md#2027-01-01-b598fa3-deployment-attempt-and-rollback)
for measured production acceptance, rollback evidence and the required
follow-up regression fix. The synthetic benchmark below did not exercise
concurrent status polling with writer/prune transactions and therefore missed
that race.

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

1. **Summary status metadata is O(1) on the request path.**
   `SummaryStore` initializes counts/bounds/oldest-newest once, maintains them
   transactionally on minute/rollup inserts, updates, prune and bounds, and
   verifies an in-connection change counter so manual/direct SQL edits still
   trigger an accurate one-time refresh. `/v1/status` and History no longer
   scan the summary table; missing WAL/SHM sidecars still fail closed without
   side effects. `Runtime.status()` now captures cheap values under the
   acquisition lock and performs ring/summary/session/file inspection outside
   it. `RamHistory.status()` no longer allocates/copies all sample timestamps.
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
| Summary `query` unchanged | 60 min 1 ch 1.92 ms / 0.43 MB read; 8 ch 15.04 ms / 2.3 MB read (current schema). | Request cost is now the actual query, not metadata scans. |
| Synthetic acquisition/storage, 300 cycles (same harness before/after) | Cycle wall avg 6.17 → 4.69 ms (noise; CPU 1458 → 1510 ms = **+0.17 ms/cycle, +3.5%** synthetic); RSS delta +13,772 → +14,564 KiB (**+0.76 MiB per 300 cycles**, ~2.3 MiB per 900-cycle 15-min ring); state writes **unchanged** (1,354,340 wchar), summary counts **unchanged**, state bytes **unchanged**. History synthetic 60 min 4 ch 3.6 → 1.1 ms; 15 min raw phase 4.9 → 3.3 ms. | No disk/summary schema growth; small bounded RAM/provenance metadata cost only. |
| Existing 15-minute raw history (900 synthetic cycles = 1,800 AC+PV observations) | Direct owner raw page: 1,800 observations, **1.60 MB JSON / 4.41 ms**; direct decode 900 samples: **12.3 ms / 0.80 MB JSON**; derived PV/PF series 900 samples: **150.6 ms**; incremental raw tail after cursor: **0 obs / 4.35 ms**. | Exact 15-minute missing-channel reconstruction is fast on the Viewer, uses existing raw blocks and no new Modbus/disk work; initial payloads are bounded/paginated and live polls are incremental. |
| 60-minute raw-block buffer investigation (1,024 vs 3,600 retained cycles, synthetic) | 3,600-cycle retention: +11.2 MiB synthetic RSS vs 1,024-cycle (47.6 → 58.8 MiB delta), 60-min raw full page **5,000 observations / 4.44 MB JSON / 23.9 ms** with `has_more: true` (7,200 total observations ~6.4 MB); 15-min raw scan slowed 5.7 → 20.6 ms because the ring scan widened; incremental tail after the first page 2,200 obs / 14.2 ms. A compact `array('H')`/metadata prototype reduces retained AC/PV/state record deep size from **37.3 MB to 3.45 MB (~10.8×)**. | Keeping full raw lists/objects for 60 min is **NO-GO as a default** (RSS + wider scan + multi-MB initial payload). A compact opt-in raw-block buffer is **conditionally feasible** (~estimated +2–4 MiB and bounded incremental pulls) if exact 60-minute missing-channel plots become required; not enabled in this change to preserve the measured lightweight-host envelope. |
| Simultaneous acquisition + Viewer query workload (synthetic parent/child, 300 cycles) | No load: cycle avg **4.96 ms**, p95 7.64 ms, CPU 1,620 ms. Continuous 15-min raw fetch + Viewer reconstruction load (32 queries in 1.59 s, 60-s window ~109 KB JSON, query p50 46.9 ms, reconstruct p50 0.7 ms): cycle avg **5.30 ms (+7%)**, p95 9.24 ms, max 11.75 ms, CPU 1,749 ms (**+0.43 ms/cycle**). | Even a saturating synthetic query rate (well above the browser's ≤4 s polling) did not block acquisition or create errors; the 1 Hz host cycle has ~750–800 ms duration and ample slack. |

## Deployment recommendation

**GO — deploy during a normal maintenance window after successful focused
validation**, with post-deploy read-only verification on omaMac/Toshi:
confirm `/v1/status` and History no longer show the ~200–500 ms read-I/O spike,
confirm snapshot freshness and acquisition cycle timing remain at baseline,
confirm missing AC voltage/current and calculated channels reconstruct exact
15-minute samples with explicit provenance/window flags, and confirm a
60-minute request clearly marks raw retention truncation rather than silently
showing a stale 15-minute window.

**NO-GO as default — enabling permanent 60-minute full raw-block retention or
any continuous full-resolution SQLite recording.** Re-evaluate the compact
opt-in 60-minute buffer only if exact 60-minute missing-channel plots are
required, using bounded pagination, the Viewer raw-observation cache and
incremental `after` requests; the prototype shows ~10.8× record-size reduction
but requires production implementation/benchmark verification on the older
hosts before enabling.

No production deployment, service restart, hardware/Modbus command, summary
schema change, permanent additional recording or EMS change was performed by
this task.
