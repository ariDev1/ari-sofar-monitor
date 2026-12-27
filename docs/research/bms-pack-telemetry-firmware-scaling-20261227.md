# BMS pack telemetry firmware scaling and Labor Viewer migration — 2026-12-27

Status: read-only investigation and synthetic validation. No controller
deployment, inverter write, selector change, serial/gateway access or `/mnt`
access was performed. Proprietary firmware binaries remain outside Git; only
hashes, offsets and observed public register words are recorded here.

## 1. Reported Labor display problem

The Viewer showed Labor (`inverter_lab`, `V112351` / protocol `01.08`) with
inverter battery temperature 23 °C while BMS cell-average temperature displayed
2.3 °C, BMS current displayed as 6 A (raw `0x9010 = 60`), BMS power candidate
displayed as 316 W at 52.6 V, and capacity shown as raw 983 (`0x900E`). Raw
snapshot examples around the observation:

* `2026-12-27T09:35:04Z` Labor `0x900E/8 = [983, 526, 60, 23, 99, 100, 0, 0]`
  while inverter battery was ~405 V / ~30–40 W / 23 °C and the selected PCU
  low-side current was ~0.3 A.
* `2026-12-27T09:15:39Z` Labor `[983, 526, 0, 23, 99, 100, 0, 0]` while
  inverter battery temperature was 23 °C and raw capacity was 983.
* Labor persisted diagnostics/history examples `[922, 525, 10, 23, 93, 100,
  0, 0]`, `[984, 526, 20, 23, 99, 100, 0, 0]` and summaries near 983–984.

The issue is not a changing physical battery state: the same raw words were
decoded with one documented scale for both inverter firmware builds.

## 2. Static firmware evidence (verified scaling)

Read-only Capstone Thumb-2 disassembly of the official `ESHV_ARM.bin` files
(file offsets below are offsets in the binary):

| Firmware | Response builder for `0x9000–0x901F` | `0x900E` capacity | `0x9010` signed current | `0x9011` temperature |
|---|---|---|---|---|
| `V120005` / `01.36` (ARI) | file `0x4f69c` | internal capacity `udiv #10` (`0x4f7ee`) | internal signed current `sdiv #10` (`0x4f80c`) | internal temperature `*5 *2 = *10` (`0x4f820`) |
| `V112351` / `01.08` (Labor) | file `0x4b7c0` | internal capacity copied unchanged (`0x4b908`) | internal current copied unchanged (`0x4b924`) | internal temperature copied unchanged (`0x4b932`) |

Both builders read the same BMS internal field offsets
(`base+0x41`, `base+0x27`, `base+0x29`, `base+0x2d`, `base+0x2f`,
`base+0x31`), but V120005 applies the documented V1.22 scaling operations
while V112351 copies the internal words directly. The manufacturer V1.22
register scales therefore describe the V120005 register interface:

| Register | Field | V120005 register scale | V112351 register scale | Status |
|---|---|---|---|---|
| `0x900E` | Realtime capacity | ×1 (documented baseline) | ×0.1 | Firmware scaling verified; physical unit remains unresolved (0.1 % vs 0.1 Ah) |
| `0x900F` | Total voltage | ×0.1 V | ×0.1 V | Same scale; low-side measurement boundary, not inverter high-voltage battery |
| `0x9010` | Total current (I16) | ×0.1 A | ×0.01 A | Firmware scale verified; sign convention and measurement point unresolved; no sign inversion applied |
| `0x9011` | Cell average temperature | ×0.1 °C | ×1 °C | Firmware scale verified |
| `0x9012` | SOC | ×1 % | ×1 % | Same scale |
| `0x9013` | SOH | ×1 % | ×1 % | Same scale |

This scaling is keyed to the **inverter firmware response builder**, not the BMS
version word `0x900B`. The installed BMS versions (`10033→V010033` ARI,
`10012→V010012` Labor) differ too, but that is a separate confounded axis and
does not remove the verified inverter-side scaling operation.

## 3. Raw evidence cross-check

* ARI raw temperature word `0x9011` values 70/80/90 decode at ×0.1 °C to
  7/8/9 °C and match the inverter battery temperature word `0x0607` in the
  same snapshots. Labor raw value 23 decodes at ×1 °C to 23 °C and matches the
  inverter battery temperature 23 °C in every stored Labor snapshot.
* Labor `0x9010 = 60` at ×0.01 A is 0.6 A, giving `52.6 V × 0.6 A = 31.6 W`
  against the simultaneously recorded inverter battery power 30 W (not 316 W).
  ARI `0x9010 = 6` at ×0.1 A is also 0.6 A; ARI raw word 1 at 100 W charging
  gives 0.1 A matching the selected PCU low-side current magnitude.
* Capacity raw words scale to the same order on both builds: ARI `0x900E`
  word 0 (e.g. 96–98) tracks SOC (97–99 %) ~1:1; Labor raw 983 ×0.1 = 98.3
  with SOC 99 %. The physical meaning remains numerically degenerate between
  0.1 % and 0.1 Ah for the ~100 Ah BTS 5K modules; it is never displayed as
  `%`, and raw words are preserved.
* Labor `0x900F = 526` ×0.1 V = 52.6 V equals the selected PCU low-side
  voltage 52.6 V; this is a low-voltage battery/PCU boundary, not the ~400 V
  inverter battery interface. No cross-boundary conversion is applied.

Existing decoders (`registers/sofar_g3_aux_122_candidate6.toml`,
`local_acquisition/recorder.py`, diagnostics decoder and Viewer catalogue
projection) applied the documented V120005 scales to both devices. The new
central `ari_sofar/bms_telemetry.py` applies the verified profile and records
the raw integer, raw words, firmware profile/scale/status and unresolved
qualifiers. Unknown firmware keeps the documented baseline explicitly marked
unverified.

## 4. Viewer and local-acquisition changes

* Diagnostics decoding (`diagnostics.py`) and local-acquisition recording
  (`recorder.py`, `ram_first.py`; optional explicit `firmware` /
  `protocol_version` config fields with documented deployment defaults) use
  the firmware-aware scales while retaining raw words and raw integer.
* Local acquisition summaries store a `bms_scaling_profile` marker so a future
  deployment of the updated local owner is not rescaled twice.
* Viewer `local-history` boundary re-decodes preserved raw words for legacy
  Toshi rows, or rescales legacy summary rows decoded with the documented
  baseline; already firmware-scaled samples are left unchanged. Raw words
  remain preserved in stored evidence and in `include_raw` responses.
* Viewer battery comparison (`measurements.js`) no longer uses the legacy
  Labor `diagnostics_bms` + Viewer SQLite path. Both ARI and Labor use the
  shared local-acquisition history and integrated energy infrastructure
  (`local-history` raw/energy channels, same-snapshot SOC difference and
  locally integrated battery Wh). The comparison explicitly documents the
  firmware scaling, preserves raw integer/words in titles, and keeps capacity
  unit and BMS current sign/measurement point unresolved.
* History labels and descriptors were updated for the verified firmware
  scaling while preserving `†` unverified-source qualification. Unknown or
  legacy samples are explicitly qualified rather than silently promoted.

## 5. Labor PCU attribution-withheld indication

The live PCU panel on Labor was verified (`selector_check.attribution =
"verified"`, serial `SQ200402K5C233091358`, module 1), but the Battery Energy
Balance extraction marked the selected module `identity_verified=false` and
`attribution_withheld=true` with reason `module_identity_not_verified`.

Root cause: `web/energy_balance.py` `extract_pcu_modules()` resolved the
selected-module serial/module identity only from the legacy
`pcu_investigation_last_verified` summary. Labor's permanent read-only
selected-identity path persists the verified identity in `selector_check`
(`identity_source = pcu_selected_identity_last_verified`), not in the legacy
investigation summary, so the live values were withheld despite verified
evidence.

Fix: the selected-module path now prefers the verified `selector_check`
identity (requiring verified identity, matching module id and non-empty
serial, and still requiring selector consistency); legacy historical summary
evidence remains only a fallback. Old selector checks without verified
identity evidence remain withheld as before. No selector write is performed;
module 2 remains not acquired in selected-module-only operation.

## 6. Remaining uncertainties

* `0x900E` physical unit remains unresolved: 0.1 % vs 0.1 Ah cannot be broken
  by available raw evidence for the ~100 Ah module configuration. Firmware
  scaling factor is verified; display keeps neutral raw/unresolved unit and
  preserves raw words.
* `0x9010` BMS current sign convention (charge/discharge polarity),
  measurement point/scope and any calibration/efficiency relationship to the
  inverter battery interface or selected PCU low-side current remain
  unresolved. Values are not sign-inverted; the V×I power is a display
  candidate only.
* `0x900F` low-side BMS/PCU voltage is a separate boundary from the ~400 V
  inverter battery interface; no conversion is derived.
* BMS SOC has a device-dependent offset from inverter SOC; neither source is
  validated as the absolute state of charge.
* BMS protection/alarm bit meanings beyond the firmware-identified
  low-temperature charging indication remain unresolved; the flag is not an
  autonomous permission.
* Current Labor installed BMS/PCU/BDU identities and per-module identities
  remain unavailable without forbidden selector writes; BMS firmware
  differences (`V010033` vs `V010012`) remain an operating-state/confounding
  axis separate from the verified inverter response-builder scaling.
