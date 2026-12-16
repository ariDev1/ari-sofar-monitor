# v0.9.2 benchmark artifacts

Small machine-readable results only; generated datasets and private benchmark
artifacts are intentionally not committed. No production database or device was
used.

- `baseline-*.json` — v0.9.1 (`bc5c263`) baseline query benchmarks on archived
  baseline source (schema v8) against isolated synthetic datasets.
- `candidate-*.json` — v0.9.2 candidate query benchmarks (schema v9) on the
  identical migrated dataset files, same hardware/conditions.
- `candidate-migration.json` — v8→v9 migration time and storage growth for
  10k RAM/SSD, 100k SSD and 1M reduced RAM datasets.
- `stability-{baseline,candidate}-{tmpfs,ssd}.json` — isolated acquisition
  write/concurrency/failure/stop benchmarks, including SQL statement/commit
  trace and cycle persistence latency.
- `payload-candidate-10k.json` — full vs compact live/calculated payload size
  and serialization timing.
- `export-{baseline,candidate}-{decoded,raw}.json` — isolated HTTP export
  responsiveness with concurrent API/WebSocket activity.
- `coldstart-{baseline,candidate}-100k.json` — process-start/new-connection
  first query versus warm repeats on 100k SSD (OS page cache warm; not an OS
  cold-cache claim).

Reproduce with `tools/benchmarks/` scripts and methodology in
`docs/v0.9.2-benchmark-methodology.md`. Results describe this workstation,
isolated synthetic data and warm-cache repeats; see documented limitations.
