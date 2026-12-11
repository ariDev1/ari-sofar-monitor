# Hardware evidence

The public fixture `tests/fixtures/sofar_lab_test.jsonl` is a sanitized copy of one captured lab cycle dated 2026-12-11. It records three successful blocks, with response latencies ~296.77 ms (AC), 179.85 ms (PV), and 178.88 ms (battery). Raw blocks contain 42, 6, and 6 words respectively. The logger serial was removed without changing electrical register values. The unmodified original is held locally in the ignored `.private-evidence/` folder as authoritative hardware evidence. The fixture is a point-in-time capture, not evidence for a 60-cycle run or every decoded semantic.

Supplied project evidence states that the home device completed 60 one-second cycles with 180 successful requests, 3,240 raw words, no communication errors, typical total duration 230–250 ms, and max 847 ms. These are user-provided historical results, not tests executed by this implementation.

No live hardware result should be claimed unless a controlled read/acquisition is run from a configured reachable local network. The home network may not be reachable from the lab. Exact lab inverter model, serial, firmware, rated power and experiment configuration remain unverified.

## v0.1.0 implementation validation

On 2026-12-11, from the configured laboratory workstation:

- `devices test --device inverter_lab` made a read-only function 03 request to 0x0404 and returned `[2]`.
- `acquire --device inverter_lab --once --raw` completed successfully for all three verified blocks. This initial smoke cycle preceded removal of operating-state polling from scheduled acquisition.
- The final corrected `acquire --device inverter_lab --cycles 60` displayed 60 cycles and had zero block communication failures. It used three serialized requests per cycle (180 expected block requests). One cycle was marked overrun. Across the final 60-cycle interval, the database contains 60 successful AC blocks (42 words each), 60 successful PV blocks (6 words each), and 60 successful battery blocks (6 words each): 3,240 raw words. A captured latest cycle included signed raw word 65530 and decoded inverter L3 active power −60 W; this sign was preserved, not reinterpreted.
- The earlier live 60-cycle run was before the 3-request correction; it also had 60 cycles and no communication errors, but polled an extra state register each cycle and is not the final protocol count.
- SQLite CSV export completed. The operational local database is ignored by git. Exported values and raw words are evidence, not proof that each catalogue mapping is physically accurate.

These are actual controlled live results, distinct from offline tests and prior user-supplied historical performance.

## v0.1.1 controlled read-only acquisition — 2026-12-11

After the final offline suite passed and the schema-v2 operational database was migrated to schema v3, a controlled `inverter_lab` cycle was acquired using only function code 03. The cycle started at 2026-12-11 12:28:06 UTC. All three scheduled blocks succeeded (42 AC words, 6 PV words, 6 battery words); all 42 catalogue-mapped decoded rows were stored with block references. Raw persistence, decoding and decoded-row storage outcomes were all successful; there was no cycle overrun. Request latencies were approximately 175.7 ms (AC), 102.4 ms (PV), and 98.6 ms (battery). Decoder version was `ari-sofar-decoder/0.1.1`; assigned catalogue was `sofar_hyd_g3` version `0.1.0`, with compatibility status `compatible_unverified_wildcard` (not device-specific firmware validation). This is evidence of successful communication and local persistence for this cycle only, not validation of physical measurement accuracy, firmware equivalence, or register semantics. Scheduled acquisition does not poll operating-state register 0x0404.

## Additional 60-cycle baseline — 2026-12-11

An additional read-only laboratory run was captured from 2026-12-11 11:06:56.986139 UTC through 11:07:57.569992 UTC. All 60 cycles returned successful AC, PV, and battery blocks (180 successful requests; 3,240 raw words); there were no communication errors and one cycle was marked overrun. The slowest individual response was the AC block at 2,082.3 ms. This confirms that nominal one-second scheduling does not guarantee every response completes within one second.

The database contains 2,520 decoded measurements for the 60 cycles (42 mapped measurements per cycle). Across the run, observed inverter active-power ranges were: total −40 to +150 W, L1 −10 to +40 W, L2 +10 to +50 W, and L3 −50 to +60 W. Reactive-power registers remained zero in these observations. These ranges describe returned values only; they do not establish sign convention or physical accuracy.

Local exports are in the ignored `exports/` directory:

- `inverter_lab_baseline_60cycles_raw_blocks.csv` — 180 blocks with per-block timestamps, latency, outcome, and original raw word arrays.
- `inverter_lab_baseline_60cycles_decoded.csv` — decoded values with source words, cycle/device IDs, decoder version, catalogue version, and semantic status.

The exact lab inverter model/serial/firmware and a synchronized independent Emonio P3 comparison are still outstanding. They cannot be inferred from this acquisition. Obtain the inverter identity from its nameplate or local device information and capture the independent meter at the matching measurement location before changing catalogue validation statuses.
