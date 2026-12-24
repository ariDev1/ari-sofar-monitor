# Phase 2D ARI + Labor benchmark artifacts

Synthetic, offline before/after records for the Phase 2D performance and
resource work. The harness is `tools/benchmarks/bench_phase2d.py` and the
methodology, shapes, isolation and limitations are documented in
[`docs/benchmark-methodology.md`](../../docs/benchmark-methodology.md).

- `before-6h.json`, `before-24h.json`, `before-extended.json` — commit `728104c`
  (Phase 2A–2C complete, before Phase 2D changes).
- `after-6h.json`, `after-24h.json`, `after-extended.json` — Phase 2D result.

Every run builds its deterministic synthetic database in a temporary directory
outside the repository; no production database/config, service, serial port,
gateway or inverter is opened or restarted. The dataset is therefore not
committed.

## Measured summary (median unless noted)

| Metric | 6 h before → after | 24 h before → after | Extended before → after |
|---|---:|---:|---:|
| `/api/v1/devices` | 71.52 → 10.45 ms (-85.4%) | 210.53 → 31.39 ms (-85.1%) | 857.76 → 98.11 ms (-88.6%) |
| `/diagnostics` | 16.01 → 1.71 ms (-89.3%) | 49.79 → 2.14 ms (-95.7%) | 72.68 → 1.63 ms (-97.8%) |
| `/extended-diagnostics` | 32.51 → 7.08 ms (-78.2%) | 98.60 → 13.33 ms (-86.5%) | 492.67 → 52.10 ms (-89.4%) |
| History series (1800 s window) | 45.02 → 38.05 ms (-15.5%) | 48.47 → 45.12 ms (-6.9%) | 12.35 → 12.40 ms (-0.5%) |
| Activity page 1 | 143.14 → 23.68 ms (-83.5%) | 572.35 → 83.01 ms (-85.5%) | 857.29 → 129.69 ms (-84.9%) |
| Activity observed-state filter | 137.72 → 23.30 ms (-83.1%) | 576.83 → 76.67 ms (-86.7%) | 836.19 → 138.17 ms (-83.5%) |
| Activity JSONL export | 138.55 → 21.32 ms (-84.6%) | 582.13 → 72.77 ms (-87.5%) | 803.98 → 108.77 ms (-86.5%) |
| System Log page (200) | 316.22 → 94.82 ms (-70.0%) | 1233.18 → 284.55 ms (-76.9%) | 1922.71 → 354.98 ms (-81.5%) |
| System Log WARNING filter | 309.98 → 21.98 ms (-92.9%) | 1202.07 → 78.21 ms (-93.5%) | 1900.02 → 217.50 ms (-88.6%) |
| System Log device/1 h JSONL | 139.15 → 19.02 ms (-86.3%) | 519.18 → 25.94 ms (-95.0%) | 822.26 → 13.35 ms (-98.4%) |
| Activity Log browser open | 792.1 → 121.0 ms | 1811.9 → 189.5 ms | 3308.8 → 236.4 ms |
| Hidden-tab browser requests/bytes per minute | 60.0 → 34.3 req; 3.18 MB → 7 KB | 68.6 → 0 req; 8.36 MB → 0 | 85.7 → 8.6 req; 9.76 MB → 0.46 MB |
| Hidden-tab renderer CPU fraction | 0.0190 → 0.0065 | 0.0259 → 0.0003 | 0.0265 → 0.0033 |
| Whole browser session requests / bytes | 133 / 4.99 MB → 113 / 4.48 MB | 135 / 6.12 MB → 112 / 5.25 MB | 139 / 7.55 MB → 108 / 4.84 MB |

Direct SQLite query medians for the extended shape:

| Query | Before → after |
|---|---:|
| `latest_metadata` | 135.28 → 1.28 ms (-99.1%) |
| `diagnostics` | 84.64 → 0.78 ms (-99.1%) |
| `extended_diagnostics` | 469.36 → 51.50 ms (-89.0%) |
| `auxiliary_snapshots` | 4.37 → 0.55 ms (-87.5%) |
| `battery_capacity_evidence` | 62.07 → 27.42 ms (-55.8%) |
| `series_1800s` | 10.45 → 9.30 ms (-11.0%) |

## What changed

- **M-1 / M-5:** Activity Log observed-state/fault queries are date-bounded,
  newest-first bounded with explicit `history_truncated`, export is bounded
  and rejects truncation, and the Settings comparison `Internal` filter works.
  System Log filtering/cursors/counting are applied in SQL, derived scans are
  date-bounded and newest-first, truncation is explicit, and export refuses a
  truncated/incomplete result. Chronological Activity/System Log transition
  derivation is cached by SQLite file signature with evidence/append
  invalidation.
- **M-2 / M-8:** Dashboard startup/live/panel refresh avoids duplicate
  diagnostics, caches the device registry briefly, caches rarely changing
  history control markers, defers/skips background-tab HTTP and rendering,
  aborts an in-flight dashboard refresh when hidden, and stops System Log DOM
  rendering while its panel is closed/collapsed (summary state still updates;
  rows render on open/expand).
- **M-3:** History series/calculated-series cursors use chronological
  `(response_received_at, id)` positions with `after` returning the earliest
  tail page; the frontend incremental loop catches up bounded pages instead of
  dropping new samples when `has_more` is set.
- **M-6:** Temporal and size System Log retention deletes rows in bounded
  committed batches (capped batch and batch count), preserving retention policy
  and never touching immutable audit/measurement stores.
- **M-9:** Metadata, diagnostic-plan, cycle-latest and observed-state lookups
  use additive v9 indexes and indexed per-key queries; control audit hash-chain
  writes serialize `last-hash + insert` with `BEGIN IMMEDIATE` across store
  connections/processes.

## Observed tradeoffs and caveats

- The additive v9 indexes increase the synthetic database footprint by about
  12–15% (6 h: 178 → 205 MB; 24 h: 722 → 828 MB; extended: 1063 → 1227 MB).
  No stored rows are rewritten and schema version remains v9.
- Cold first Activity/System Log requests still pay transition-derivation cost
  (represented in p95; e.g. extended Activity p95 868 → 570 ms, System Log p95
  1959 → 1172 ms), while repeated/refresh requests benefit from cache hits.
- API medians are warm in-process observations; sub-millisecond query
  differences (e.g. `latest_internal` 0.51 → 0.65 ms, storage overview
  extended 11.1 → 11.4 ms) are noise-level.
- Browser 5–12 s windows include 4 s history and 10–30 s diagnostics/registry
  cadences, so request counts can vary by one refresh interval. The 24 h/12 h
  Activity auto-refresh windows in `after-*.json` also include one trailing
  System Log reload request because the faster Activity render completes while
  that request is still finishing; excluding it, Activity auto-refresh bytes
  decrease (24 h 4.72 → ~4.12 MB/min; extended 8.43 → ~4.39 MB/min).
- Hidden-tab runs can include one in-flight request started just before the
  visibility override; no new periodic/WebSocket-driven requests or rendering
  are started while hidden.
- Forced history render times include different plotted point counts between
  runs (browser clock vs rebuilt dataset end); see the raw artifacts for exact
  point/SVG counts.
