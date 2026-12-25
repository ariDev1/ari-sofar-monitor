# RAM-first storage benchmark

Synthetic offline before/after measurement produced by
`tools/benchmarks/bench_ram_first.py` on 2026-12-25 after the RAM-first
implementation. Each mode runs in an isolated child process with temporary
state. No production database/config, serial port, gateway, inverter or network
endpoint is opened.

120 ARI cycles at a simulated 1 s cadence; 100 Viewer history/latest queries.
The synthetic transport has no real RS485 wait, so latency numbers isolate
storage/CPU overhead rather than bus time. Absolute ms/RSS can vary slightly
with host load; write bytes, row counts and bounded state sizes are
deterministic.

| Path | Acquisition avg / p95 / max (ms) | CPU (ms, 120 cycles) | RSS (KiB) | Write syscalls (bytes) | State / DB bytes | Viewer query avg / p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|
| Omarchy legacy continuous SQLite | 4.47 / 6.99 / 8.13 | 537 | 36,228 | 37,351,853 | 6,720,095 | 5.49 / 8.07 |
| Omarchy RAM-first summaries | 3.53 / 5.59 / 8.14 | 436 | 38,784 | 185,472 | 234,133 | 1.75 / 2.60 |
| Workstation legacy ARI mirror | 4.63 / 6.52 / 7.61 | 553 | 39,788 | 168,178,112 | 8,845,888 (120 cycles, 960 blocks, 6,360 measurements) | 3.00 / 4.40 |
| Workstation RAM-first (no ARI history mirror) | 0.92 / 1.41 / 1.47 | 110 | 37,036 | 0 | 176,976 (schema only; 0 cycles/blocks/measurements) | 1.30 / 2.26 |

Observations:

- Omarchy normal-operation writes dropped from ~37.4 MB to ~0.19 MB for the
  120-cycle sample (~99.5% fewer write bytes), local state/DB footprint fell
  from ~6.7 MB to ~0.23 MB, and local history query latency improved from
  ~5.5 ms to ~1.1–1.8 ms average.
- Workstation ARI mirror removal eliminated 6,360 measurement rows, 960 block
  rows, 120 cycle rows and ~168 MB of write traffic over the same short sample;
  acquisition latency fell from ~4.6 ms to ~0.9 ms, CPU dropped from ~553 ms to
  ~110 ms, and snapshot-projected latest view was ~1.3 ms.
- RSS remained comparable (the bounded RAM ring adds a few MiB during the
  sample; no extra service or database cache). The legacy state grows
  continuously with retained history, while the RAM-first state is bounded by
  the 15-minute ring plus compact summaries.
