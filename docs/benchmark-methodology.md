# Benchmark methodology

**Baseline commit:** `bc5c263b3a91534f2742aed698495fd107c04d1c` (v0.9.1, schema v8)
**Release:** v0.9.2 — Database Performance and Architectural Hardening (schema v9, application version 0.9.2)
**Phase 2D baseline:** `728104c` (Phase 2A–2C complete; branch `research/external-energy-management`)
**Benchmark scripts:** `tools/benchmarks/bench_db.py`, `tools/benchmarks/stability_bench.py`, `tools/benchmarks/api_probe.py`, `tools/benchmarks/bench_export.py`, `tools/benchmarks/bench_payload.py`, `tools/benchmarks/bench_refresh.py`, `tools/benchmarks/bench_coldstart.py`, `tools/benchmarks/bench_phase2d.py`, `tools/benchmarks/bench_index_upgrade.py`
**Machine-readable results:** `benchmarks/v0.9.2/`, `benchmarks/phase2d/` and `benchmarks/phase2e/` (small JSON artifacts; no generated datasets are committed)

## Isolation and resource safety

All benchmark databases are synthetic and stored outside the repository. The
the private production database and production `config.toml` configured
locally are never opened, copied, migrated or queried. No
physical inverter, Modbus, RS485 or network device request is performed.

- **RAM-backed storage:** an isolated tmpfs directory (machine-local temporary path).
- **Physical SSD storage:** an isolated directory on the local NVMe root filesystem.
- **Results:** isolated temporary result files copied to `benchmarks/v0.9.2/` and `benchmarks/phase2d/`.
- Before generation, free disk and RAM were checked and bounded dataset sizes
  were selected; the million-cycle fixture uses reduced measurement density.
- No production service was started, stopped or restarted.

## Datasets

`tools/benchmarks/bench_db.py build` creates deterministic synthetic SQLite
evidence using the released schema at build time. Baseline v0.9.1 and the
v0.9.2 release are measured on the **same dataset file**, with the v0.9.2 copy
migrated in place from the identical stored rows; this guarantees identical evidence rows for
before/after comparison.

| Dataset | Requested cycles | Shape | Devices | Storage used for baseline/v0.9.2 |
|---|---:|---|---:|---|
| Small | 10,000 | full: AC + PV + battery blocks; 47+ measurement names/cycle | 2 | tmpfs and SSD copies |
| Medium | 100,000 | full | 2 | SSD |
| Large | 1,000,000 | **reduced** AC block density (7 names/cycle) plus sparse PV/battery/internal-mask blocks, state every fifth cycle and auxiliary snapshots | 2 | tmpfs |

Both shapes include two device identities, mixed catalogue identities (the
older 10% of history uses `sofar_hyd_g3@0.2.0`, the recent 90% including all
fixed-window benchmark ranges uses `sofar_hyd_g3_v05@0.5.0`), different
capability-mask words, periodic failed acquisition blocks, missing
measurements, deferred operating-state observations, deterministic historical
gaps that end near the benchmark reference time, counter-like auxiliary
snapshots and raw PV/battery/internal blocks. Baseline runs used an archived
v0.9.1 source tree (`git archive bc5c263`) with the same deterministic
generator script; v0.9.2 measurements used the identical dataset file after
the v8→v9 migration. The 1,000,000-cycle
dataset is explicitly reduced-density and RAM-backed (tmpfs) for resource safety, is compared
only against v0.9.2 measured on that identical reduced dataset, and has only
**three repeated observations**.

## Query benchmark

`bench_db.py bench` runs each operation through the released read-only
`EvidenceQueries` API (and `retention.storage_report` / `plan_retention`),
records p50/p95/max duration, repeated runs and result/serialization size,
extracts `EXPLAIN QUERY PLAN` output for the target SQL statements, and records
dataset/WAL sizes and process peak RSS. Iterations are 11 for 10k, 7 for 100k
and 3 for 1M; no artificial warm-up loop precedes the measured repeats because
the first run is retained as a cold/reopen observation in the iteration list.

### Observations and limitations

- A reopened SQLite connection is **not** proof of a cold operating-system page
  cache. "Cold-start/reopen" observations describe connection/cache warm-up of
  this process and OS caching; true cold-cache storage results require a clean
  OS page cache and are not claimed here.
- tmpfs write/fsync latency is optimistic compared with physical storage.
  Acquisition persistence and backup tests are also run on physical SSD paths;
  durability settings are never weakened for benchmarks.
- Results are engineering measurements on one local workstation, not a
  statistically controlled hardware benchmark.
- `calculated_*_compact` is available only in v0.9.2; the baseline artifact omits that
  entry and baseline uses the existing full derivation response.
- Production migration duration and storage requirements depend on the actual
  database, filesystem and workload; synthetic migration measurements are
  planning evidence only.
- Database query timings exclude JSON serialization for non-serialization
  operations; serialization timing and payload byte estimates are recorded
  separately where the benchmark supports them.


## Supplementary release measurements

- `bench_coldstart.py` records fresh-process/new-connection first queries versus warm repeats on 100k SSD v8 baseline copy vs identical v9 file (OS page cache warm; not an OS cold-cache claim).
- `bench_refresh.py` runs isolated synthetic server/browser clients with simulated 1 Hz notifications, counts HTTP requests by endpoint, checks 4 s throttling/incremental `after` query modes/pause-resume and records server query latency/concurrency (0 physical device requests).
- Migration WAL/temporary-storage polling and measurement-integrity before/after fixtures are recorded in `benchmarks/v0.9.2/migration-wal-100k.json`, `migration-wal-1m.json`, `measurement-integrity-evidence.json` and consolidated in `review-summary.json`.

## Phase 2D ARI+Labor benchmark

`tools/benchmarks/bench_phase2d.py` builds isolated deterministic two-device
ARI + Labor synthetic databases outside the repository and measures the Phase
2D optimization targets. It opens no production database/config, starts no
acquisition worker, and sends no physical or network device request (simulated
measurement-cycle WebSocket notifications are published in-process only).

| Shape | Window | Cycle spacing | Approximate cycles/device | Auxiliary/metadata shape | Persisted System Log events | Audit sessions |
|---|---|---:|---:|---|---:|---:|
| `6h` | 6 hours | 1 s | 21,600 | periodic metadata + diagnostics every 2–5 min | 3,000 | 12 |
| `24h` | 24 hours | 1 s | 86,400 | same shape | 12,000 | 48 |
| `extended` | 7 days | 5 s | 120,960 | same kinds across extended history | 30,000 | 160 |

Each shape contains the six core ARI/Labor measurement channels (four AC
active-power series, operating state and AC voltage), mixed catalogue
identities, device metadata snapshots, diagnostic plans, fault snapshots,
hash-chained control audit sessions and a retained System Log store. Both
devices are measured through one isolated `create_app(...,
start_workers=False)` service.

Measurements recorded in `benchmarks/phase2d/before-*.json` (commit `728104c`)
and `benchmarks/phase2d/after-*.json` (Phase 2D working tree):

- direct `EvidenceQueries` median/p95 timings and representative SQLite query
  plans for history, metadata and diagnostic lookups;
- GET API median/p95 latency, response bytes and status for `/devices`,
  latest/diagnostics/extended-diagnostics, history series, diagnostic history,
  Activity Log (page/filter/export), System Log (page/filter/export) and storage
  overview;
- browser HTTP requests/bytes per minute by endpoint, renderer task CPU
  fraction, JS heap and DOM nodes for live dashboard, Activity Log auto-refresh,
  System Log live/closed panel, and a simulated hidden background tab;
- browser Activity/System Log open latency and history forced/incremental
  refresh measurements.

### Limitations of the Phase 2D measurements

- The before/after artifacts use the same deterministic generator code and
  timing windows, but databases are rebuilt per run because the candidate adds
  measured additive SQLite indexes (no schema version bump). This increases the
  synthetic database footprint by roughly 12–15%; the human-readable summaries
  in `benchmarks/phase2d/README.md` report that tradeoff.
- Browser measurement windows are short (5–12 s). Because history refreshes on
  a 4 s cadence and diagnostics/registry refresh on 10–30 s cadences, a request
  count in any single window can include one extra or one fewer refresh; bytes
  and hidden-tab suppression are stable, while a trailing in-flight request can
  still appear at a visibility transition.
- Repeated Activity/System Log API probes benefit from in-process read-only
  derived-transition caches invalidated by the SQLite file signature and
  measurement append; the cold first call is represented in p95/max, not the
  median. Cache invalidation is covered by tests.
- History forced-render timings include a different number of plotted points
  between runs because browser time advances relative to the rebuilt end
  timestamp; compare them with the recorded point counts rather than as a
  like-for-like fixed-point render microbenchmark.
- Results are local engineering measurements, not controlled hardware
  statistics, and no OS page-cache cold-start claim is made.

Reproduction (run from the repository root; datasets are temporary and
outside Git):

```bash
.venv/bin/python tools/benchmarks/bench_phase2d.py --size 6h --output /tmp/opencode/after-6h.json
.venv/bin/python tools/benchmarks/bench_phase2d.py --size 24h --output /tmp/opencode/after-24h.json
.venv/bin/python tools/benchmarks/bench_phase2d.py --size extended --output /tmp/opencode/after-extended.json
```

### Phase 2E additive-index upgrade follow-up

`tools/benchmarks/bench_index_upgrade.py --cycles 60000 --output
benchmarks/phase2e/index-upgrade.json` creates a schema-v9 synthetic existing
database without the Phase 2D additive indexes, then measures first-open index
creation time, storage delta (main/WAL/SHM), repeated-open no-op time, evidence
row preservation, schema version and integrity/foreign-key checks. The
60,000-cycle synthetic fixture recorded ≈0.21 s index creation, +14.2 MB main
file plus transient WAL before checkpoint, <0.001 s no-op reopen, preserved
evidence and `integrity_check=ok`; see
[`benchmarks/phase2e/README.md`](../benchmarks/phase2e/README.md). Restart
interruption during `CREATE INDEX` and cache invalidation after new evidence or
retention are covered by focused synthetic tests (`test_v092_database_migration`,
`test_activity_log`, `test_system_log`).
