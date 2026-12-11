# Architecture

Python 3.12 package layers are device registry (`devices`), catalogue and pure decoder, read-only transport, independent acquisition loops, SQLite evidence store, calculations and CLI. Transport exposes only holding-register reads and disconnect; RTU can implement the same contract later.

The three tested blocks are read serially per cycle (AC 0x0484/42, PV 0x0584/6, battery 0x0604/6), followed by operating state 0x0404/1. This is not an atomic snapshot. Each block keeps request/response timing, latency and independent communication outcome. The acquisition loop uses monotonic deadlines, records partial cycles, and applies bounded exponential reconnect backoff.

Raw block values are JSON arrays of original unsigned 16-bit words. Decoded records reference cycle/device, raw address/words, catalogue and decoder versions. Calculations are isolated from measured records. SQLite enables WAL and uses append-only inserts through the application; there is no evidence deletion or reprocessing UI in this milestone.

The TOML registry is authoritative. `config.example.toml` deliberately omits real IPs; copy to ignored `config.toml` and enter local settings. Separate network availability is handled per worker.
