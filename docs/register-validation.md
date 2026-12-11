# Register validation

The structured catalogue is `registers/sofar_hyd_g3.toml`, initial catalogue version 0.1.0. It contains total/phase AC definitions, PV interface, battery 1 and two energy-counter candidates.

Successful reads of the three primary blocks confirm communication access only. They do not prove any individual register's physical accuracy or semantics. AC/PV/battery definitions remain provisional mappings from supplied G3 documentation candidates. Signed power sign convention remains experimentally unvalidated and is preserved as decoded, without inversion. Power-factor registers are explicitly candidates: observed zero values alongside nonzero active power/current leave functionality and encoding unresolved. Energy counter addresses 0x0684 and 0x0686 are multi-register provisional candidates (U32 high-word-first); semantics and scales are not confirmed.

Catalogue loading now rejects unsupported types, incompatible counts, out-of-range/overlapping addresses, non-positive or non-finite scales, unsupported word/byte orders, duplicate IDs and all function codes except 03. The decoder implements big-endian bytes and explicit high-/low-first U32 word order. Configuration cannot use a negative scale as a sign-inversion mechanism. These structural checks do not validate device semantics.

Each device selects a catalogue by its configured catalogue ID and gets its own compatibility result. The currently supplied catalogue declares wildcard model/firmware compatibility because exact hardware identities are incomplete; this is intentionally permissive for development, not evidence that the home and laboratory units share firmware or measurement semantics. Keep all semantic and sign statuses provisional until independent validation is available.

State register 0x0404 value 2 was reported in supplied evidence as on-grid for the applicable G3 map. It is read for connectivity diagnostics but not presented as a validated physical measurement. PV interface power is not labeled solar production.

Reference investigations requested: official SOFAR HYD 5–20KTL-3PH and G3 protocol revisions; `pysolarmanv5` and `ha-solarman` community definitions. Manufacturer-authoritative sources must be distinguished from community mappings. No external reference has been independently retrieved/verified in this implementation.
