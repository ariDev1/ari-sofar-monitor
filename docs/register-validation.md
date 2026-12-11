# Register validation

The structured catalogue is `registers/sofar_hyd_g3.toml`, initial catalogue version 0.1.0. It contains total/phase AC definitions, PV interface, battery 1 and two energy-counter candidates.

The laboratory has successfully read all three primary blocks; this confirms access, not all individual semantics. AC/PV/battery definitions are provisionally mapped from the supplied G3 documentation candidates. Signed power sign convention remains experimentally unvalidated and is preserved as decoded, without community sign inversion. Power-factor registers are explicitly candidates: observed zero values alongside nonzero active power/current leave functionality and encoding unresolved. Energy counter addresses 0x0684 and 0x0686 are multi-register provisional candidates (U32 high-word-first); semantics and scales are not confirmed.

State register 0x0404 value 2 was reported in supplied evidence as on-grid for the applicable G3 map. It is read for connectivity diagnostics but not presented as a validated physical measurement. PV interface power is not labeled solar production.

Reference investigations requested: official SOFAR HYD 5–20KTL-3PH and G3 protocol revisions; `pysolarmanv5` and `ha-solarman` community definitions. Manufacturer-authoritative sources must be distinguished from community mappings. No external reference has been independently retrieved/verified in this implementation.
