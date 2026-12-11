# Measurement integrity

The requirements in `AGENTS.md` are mandatory. Raw unsigned register words are stored exactly as returned, including unchanged consecutive values. Signed interpretation occurs only in a versioned decoded layer using two's-complement rules specified by the catalogue. No sign inversion or replacement of missing values occurs.

Communication success means a Modbus response was received with the requested word count; it does not prove the physical quantity or semantic mapping is accurate. Missing/failed blocks are represented as communication outcomes with no fabricated measurement rows. A successful response can still have unverified physical semantics.

The raw block is committed before decoder execution. Decoding errors and decoded-row storage errors are recorded separately from communication outcome; request latency is measured around the transport request only. Bounded CSV/JSONL exports retain complete block words (including unmapped words and unsuccessful requests) and the available catalogue, decoder, timing and outcome provenance. Missing values are never filled with zero. Identical successful samples remain valid records; freshness is based on latest acquisition state and age, not value changes alone.

Display output is informational. Calculated quantities are never written over acquired or decoded evidence. Catalogue semantic and sign status are visible alongside decoded readings.

Energy integration is a separate derived layer. It uses actual timestamps, only interpolates adjacent samples within the explicit maximum interval, reports coverage and rejected gaps, and separates positive, negative and net energy. The linear interpolation/constant interval assumptions do not modify measured power. Power-factor calculations use P/S only for positive S and do not clamp results; values outside [-1, 1] are retained and flagged as mathematically unexpected.
