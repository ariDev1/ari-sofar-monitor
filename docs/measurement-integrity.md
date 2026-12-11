# Measurement integrity

The requirements in `AGENTS.md` are mandatory. Raw unsigned register words are stored exactly as returned, including unchanged consecutive values. Signed interpretation occurs only in a versioned decoded layer using two's-complement rules specified by the catalogue. No sign inversion or replacement of missing values occurs.

Communication success means a Modbus response was received with the requested word count; it does not prove the physical quantity or semantic mapping is accurate. Missing/failed blocks are represented as communication outcomes with no fabricated measurement rows. A successful response can still have unverified physical semantics.

Display output is informational. Calculated quantities are never written over acquired or decoded evidence. Catalogue semantic and sign status are visible alongside decoded readings.
