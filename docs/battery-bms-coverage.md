# Battery and BMS coverage (v0.3.9)

This page records what the local read-only evidence actually establishes about
the battery on each inverter, what is only documented, and what is not
accessible without a write. It is not an installation datasheet.

## Confirmed locally: a battery is present on both devices

The live battery block (`0x0604`, count 6, FC03) succeeded in every completed
cycle and returned varying, physically plausible words:

| Register | Definition | device_1 | device_2 |
|---|---|---|---|
| `0x0604` | battery voltage, U16 ×0.1 V | varies over roughly 382–432 V, hundreds of distinct values | varies over roughly 395–418 V |
| `0x0605` | battery current, I16 ×0.01 A | both signs observed, small magnitudes | both signs observed |
| `0x0606` | battery power, I16 ×10 W | charging only in the stored window | charging and discharging |
| `0x0607` | battery temperature, I16 1 °C | narrow band around ambient | narrow band around ambient |
| `0x0608` | SOC, U16 1 % | varied within a low band | held near a high band |
| `0x0609` | SOH, U16 1 % | constant 100 | constant 100 |

These are *inverter-reported* values with their own timestamps, not BMS cell
measurements. A present battery is inferred from varying voltage, current and
SOC — not from a documented presence bit, and not from an installed-capacity
claim. A constant SOH of 100 % over a short observation window is not evidence
about battery age or true health.

Both devices also returned daily battery charge/discharge energy counters
(`0x0694`/`0x0698`, U32 ×0.01 kWh) through the reviewed auxiliary allowlist,
and the battery-configuration mask at `0x1040` declares the documented
`0x104D`/`0x104E` depth-of-discharge and end-of-discharge settings readable;
those settings were read. They are discharge thresholds, **not** capacity.

## Coverage matrix

| Requested information | Classification | Authority and constraint |
|---|---|---|
| Battery presence | Locally observed (measurement inference) | Varying `0x0604–0x0608` on both devices. No BMS presence register read. |
| Manufacturer and model | Unavailable | No validated local definition. Marketing/app labels are external reference only. |
| Number of installed modules | Documented candidate only | `0x900D` pack layout (high byte parallel, low byte series) in the 2021 BMS area; not read; encoding unverified. |
| Nominal battery capacity (kWh or Ah) | Unavailable | Neither inspected document defines a rated-capacity register in a safe region. `0x900E` is a percent realtime capacity: it must not be multiplied into kWh. |
| Usable capacity | Unavailable | Same as above. Depth-of-discharge settings do not yield usable kWh without a validated nominal capacity. |
| Nominal battery voltage | Unavailable as a rated value | `0x0604` measures instantaneous DC voltage; it is not the pack nominal voltage. |
| BMS firmware | Documented candidate only | `0x900B` BMS version, format undocumented; not read. |
| Charge/discharge current limits | Unresolved | No validated register identified. Inverter-side setpoints and reported power are not BMS current limits. |
| Charge/discharge permission | Unresolved | No validated register identified. Energy-storage mode and timed-charge flags are inverter modes, not BMS permission. |
| Battery alarms and operating status | Documented candidate only | `0x9016`/`0x9017` BMS alarm words in the 2021 document; not read; bit meanings unverified for these firmware builds. |
| Cell voltage and cell temperature | Unavailable | Per-cell data is behind the BMS pack selector `0x9020`, which requires a **write**. Excluded by the read-only policy. |
| Cycle count | Unavailable | No local definition. A cycle count would be BMS/pack data, not derivable from SOC history. |

## BMS area 0x9000: documented, not authorized

`registers/sofar_bts_9000_research.toml` keeps seven research candidates with
their source rows and an explicit "not an allowlist" note: `0x9000` U64 mask,
`0x9007–0x900A` manufacturer words (ASCII, encoding unverified), `0x900B`
version, `0x900C` cell type, `0x900D` pack layout, `0x9016/0x9017` alarm words.

Constraints that remain in force:

* No physical `0x9000` read has been performed on either device.
* A supported mask bit would prove accessibility, not installed hardware.
* `0x9040` is a per-pack mask; selecting a pack needs a write to `0x9020`.
  This project does not write selectors, so per-pack cell data is out of scope.
* No cloud service, no firmware change, no reset-on-read or undocumented
  register access is introduced.

## Capacity must not be invented

The viewer keeps any locally configured battery capacity as an explicitly
labelled **local reference, not measured** value, and does not derive capacity
from voltage × assumed Ah, from SOC, from DoD settings, or from marketing data.
Nothing in this release changes that rule. If an equipment-reported capacity
register is later identified and locally validated, it must be stored as a
separate decoded quantity with its own raw evidence; the configured reference
must not be silently replaced.

## Next evidence steps (see the acquisition plan)

1. With explicit authorization, one bounded FC03 read of `0x9000` count 4 per
   device to establish whether the BMS mask is exposed at all.
2. Only for mask-supported words, staged reads of manufacturer, version, cell
   type, pack layout and alarm words, each preserved raw before decoding.
3. Compare any reported layout against the physically installed tower
   documentation supplied by the operator; keep the result private.
