# Hardware evidence

The public fixture `tests/fixtures/sofar_lab_test.jsonl` is a sanitized copy of one captured lab cycle dated 2026-12-11. It records three successful blocks, with response latencies ~296.77 ms (AC), 179.85 ms (PV), and 178.88 ms (battery). Raw blocks contain 42, 6, and 6 words respectively. The logger serial was removed without changing electrical register values. The unmodified original is held locally in the ignored `.private-evidence/` folder as authoritative hardware evidence. The fixture is a point-in-time capture, not evidence for a 60-cycle run or every decoded semantic.

Supplied project evidence states that the home device completed 60 one-second cycles with 180 successful requests, 3,240 raw words, no communication errors, typical total duration 230–250 ms, and max 847 ms. These are user-provided historical results, not tests executed by this implementation.

No live hardware result should be claimed unless a controlled read/acquisition is run from a configured reachable local network. Both device networks are currently accessible from both workstations; only one workstation may own acquisition at a time. Exact lab inverter model, serial, firmware, rated power and experiment configuration remain unverified.

## v0.2.0 graphical-service acceptance — 2026-12-11

After **66/66 offline tests** passed at the time of the hardware run (59 v0.1.2 regression tests and 7 new API/browser tests), the operational schema-v4 database was backed up using SQLite's backup API. Subsequent ownership/API/configuration tests brought the final offline suite to **72/72**. The **copy** migrated to schema v5: cycles 123→123, blocks 369→369, measurements 5,166→5,166, provenance issues 0, `integrity_check=ok`, foreign-key violations 0. Only history indexes were added. Subsequently, the operational DB was migrated safely at application startup.

`python tools/hardware_acceptance.py --config config.toml --cycles 60` ran the **actual aiohttp service and both independent workers**, with one shared operational SQLite database, using only existing read-only function-03 acquisition. The acceptance script recorded each run using new cycle row IDs, not earlier stored cycles:

| Device | Cycles / successful | Successful / failed requests | Raw words | Decoded rows | Negative decoded rows | Overruns | Request latency min–max |
|---|---:|---:|---:|---:|---:|---:|---:|
| `inverter_home` | 60 / 60 | 180 / 0 | 3,240 | 2,520 | 274 | 1 | 55.87–934.34 ms |
| `inverter_lab` | 60 / 60 | 180 / 0 | 3,240 | 2,520 | 125 | 1 | 85.99–2,023.92 ms |

Both devices had 0 provenance word mismatches, missing timestamps, decoder errors and storage errors. Operational SQLite integrity was `ok`, with 0 foreign-key violations. A separate normal `ari-sofar serve` run connected two simultaneous Chromium browser tabs to the local WebSocket service: both reported `CONNECTED` and `RUNNING`. Switching the first tab between home and laboratory updated its device-specific phase panels, raw evidence and diagnostics without stopping the other worker. Each selected device showed 42 latest decoded measurements from a **completed** cycle, and its displayed signed total agreed with its independently queried persisted total. Screenshots from this live run are stored privately at `/tmp/opencode/sofar-live-final-inverter_home-1366x768.png`, `/tmp/opencode/sofar-live-final-inverter_lab-1366x768.png` and `/tmp/opencode/sofar-live-final-home-1920x1080.png` and are **not committed** to the public repository.

This proves read-only communication, local persistence, independent workers and device-specific graphical retrieval for these sessions; it does **not** independently validate physical measurement accuracy, register semantic assignments, battery flow sign, laboratory model identity, or Emonio cross-instrument comparison. Request latencies above 1 second explain occasional overruns. Local locks cannot prevent another computer from simultaneously polling the same logger.

After the graphical service shut down, the existing CLI was also exercised with `acquire --all --once`. Each device stored one successful cycle with 54 original raw words and 42 decoded rows. This separate smoke test was **not** included in the 60-cycle service-run counts above.

## v0.1.0 implementation validation

On 2026-12-11, from the configured laboratory workstation:

- `devices test --device inverter_lab` made a read-only function 03 request to 0x0404 and returned `[2]`.
- `acquire --device inverter_lab --once --raw` completed successfully for all three verified blocks. This initial smoke cycle preceded removal of operating-state polling from scheduled acquisition.
- The final corrected `acquire --device inverter_lab --cycles 60` displayed 60 cycles and had zero block communication failures. It used three serialized requests per cycle (180 expected block requests). One cycle was marked overrun. Across the final 60-cycle interval, the database contains 60 successful AC blocks (42 words each), 60 successful PV blocks (6 words each), and 60 successful battery blocks (6 words each): 3,240 raw words. A captured latest cycle included signed raw word 65530 and decoded inverter L3 active power −60 W; this sign was preserved, not reinterpreted.
- The earlier live 60-cycle run was before the 3-request correction; it also had 60 cycles and no communication errors, but polled an extra state register each cycle and is not the final protocol count.
- SQLite CSV export completed. The operational local database is ignored by git. Exported values and raw words are evidence, not proof that each catalogue mapping is physically accurate.

These are actual controlled live results, distinct from offline tests and prior user-supplied historical performance.

## v0.1.1 controlled read-only acquisition — 2026-12-11

After the final offline suite passed and the schema-v2 operational database was migrated to schema v3, a controlled `inverter_lab` cycle was acquired using only function code 03. The cycle started at 2026-12-11 12:31:30 UTC. All three scheduled blocks succeeded (42 AC words, 6 PV words, 6 battery words); all 42 catalogue-mapped decoded rows were stored with block references. Raw persistence, decoding and decoded-row storage outcomes were all successful; there was no cycle overrun. Request latencies were approximately 172.1 ms (AC), 93.1 ms (PV), and 86.0 ms (battery). Decoder version was `ari-sofar-decoder/0.1.1`; assigned catalogue was `sofar_hyd_g3` version `0.1.0`, with compatibility status `compatible_unverified_wildcard` (not device-specific firmware validation). This is evidence of successful communication and local persistence for this cycle only, not validation of physical measurement accuracy, firmware equivalence, or register semantics. Scheduled acquisition does not poll operating-state register 0x0404.

## Additional 60-cycle baseline — 2026-12-11

An additional read-only laboratory run was captured from 2026-12-11 11:06:56.986139 UTC through 11:07:57.569992 UTC. All 60 cycles returned successful AC, PV, and battery blocks (180 successful requests; 3,240 raw words); there were no communication errors and one cycle was marked overrun. The slowest individual response was the AC block at 2,082.3 ms. This confirms that nominal one-second scheduling does not guarantee every response completes within one second.

The database contains 2,520 decoded measurements for the 60 cycles (42 mapped measurements per cycle). Across the run, observed inverter active-power ranges were: total −40 to +150 W, L1 −10 to +40 W, L2 +10 to +50 W, and L3 −50 to +60 W. Reactive-power registers remained zero in these observations. These ranges describe returned values only; they do not establish sign convention or physical accuracy.

Local exports are in the ignored `exports/` directory:

- `inverter_lab_baseline_60cycles_raw_blocks.csv` — 180 blocks with per-block timestamps, latency, outcome, and original raw word arrays.
- `inverter_lab_baseline_60cycles_decoded.csv` — decoded values with source words, cycle/device IDs, decoder version, catalogue version, and semantic status.

The exact lab inverter model/serial/firmware and a synchronized independent Emonio P3 comparison are still outstanding. They cannot be inferred from this acquisition. Obtain the inverter identity from its nameplate or local device information and capture the independent meter at the matching measurement location before changing catalogue validation statuses.
