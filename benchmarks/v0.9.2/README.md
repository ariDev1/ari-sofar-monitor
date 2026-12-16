# v0.9.2 benchmark artifacts

Small machine-readable results only; generated datasets and private benchmark
artifacts are intentionally not committed. No production database or device was
used.

- `baseline-*.json` — v0.9.1 (`bc5c263`) baseline query benchmarks on archived
  baseline source (schema v8) against isolated synthetic datasets.
- `candidate-*.json` — v0.9.2 release query benchmarks (schema v9; artifact
  filenames retained from acceptance) on the identical migrated dataset files,
  same hardware/conditions.
- `candidate-migration.json` — v0.9.2 release v8→v9 migration time and storage
  growth for 10k RAM/SSD, 100k SSD and 1M reduced RAM datasets (filename
  retained from acceptance).
- `stability-{baseline,candidate}-{tmpfs,ssd}.json` — isolated acquisition
  write/concurrency/failure/stop benchmarks, including SQL statement/commit
  trace and cycle persistence latency.
- `payload-candidate-10k.json` — v0.9.2 full vs compact live/calculated
  payload size and serialization timing (filename retained from acceptance).
- `export-{baseline,candidate}-{decoded,raw}.json` — isolated HTTP export
  responsiveness with concurrent API/WebSocket activity.
- `coldstart-{baseline,candidate}-100k.json` — process-start/new-connection
  first query versus warm repeats on 100k SSD (OS page cache warm; not an OS
  cold-cache claim).
- `migration-wal-{100k,1m}.json` — migration peak WAL/temp/main growth and
  post-migration integrity/FK checks.
- `refresh-{1,2}client(s).json` — 4 s history refresh request counts,
  incremental query modes, pause/resume and server query load with one/two
  browser clients.
- `measurement-integrity-evidence.json` — before/after fixtures for F-MI-02,
  F-MI-05, F-MI-06 and F-MI-03 display-only evidence.
- `review-summary.json` — consolidated machine-readable acceptance review
  summary across all artifacts.

Reproduce with `tools/benchmarks/` scripts and methodology in
`docs/v0.9.2-benchmark-methodology.md`. Results describe this workstation,
isolated synthetic data and warm-cache repeats; see documented limitations.
