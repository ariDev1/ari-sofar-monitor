# Battery and BMS coverage (v0.4.2)

Two independent HYD inverters were read with a bounded, reviewed, FC03-only
sequence: the BMS area `0x9000`, the BMS pack layout, the battery block masks,
the battery cycle count and the battery totals. One request followed each
completed electrical cycle. No selector or write was issued, and the pack-detail
block tied to the `0x9020` selector remains out of scope.

## Physically read on both devices

| Item | Register | device_1 (V120005, 1.36) | device_2 (V112351, 1.08) | Status |
|---|---|---|---|---|
| BMS capability mask | `0x9000` ×4 | `0x000000010FFFFFFF` | `0x000000010FFFFFFF` | read-verified; identical |
| Module/manufacturer string | `0x9007` ×4 (ASCII) | `BTS 5K` | `BTS 5K` | read-verified; trailing NUL padding stripped, encoding unverified |
| BMS version | `0x900B` | raw `10033` | raw `10012` | read-verified; inferred mapping `10033→V010033`, `10012→V010012` (archive-corroborated, not official encoding) |
| Cell type | `0x900C` | raw `0` | raw `0` | read-verified; code table unresolved |
| Pack layout | `0x900D` | `0x0201` (2 groups × 1 pack) | `0x0201` | read-verified; byte meaning documented |
| BMS alarm words | `0x9016` ×2 | `0x10000000` (bit 28 / word-0 bit 12) | `0x00000000` | read-verified; bit 12/28 = firmware-specific low-temperature charging indication; other bits unresolved |
| Battery block mask | `0x0600` ×4 | `0x000000000003FFFF` | `0x00000000000007FF` | read-verified; differs between devices |
| Charge cycle count | `0x060A` | raw `0` | raw `64` | read-verified; interpretation provisional |
| Battery totals mask | `0x0640` ×4 | `0x0000038000000FFF` | `0x0000038000000FFF` | read-verified; identical |
| Total SOC / SOH | `0x0668` / `0x0669` | `20 %` / `100 %` | `88 %` / `100 %` | read-verified; agrees with the live `0x0608`/`0x0609` values |
| Battery total power | `0x0667` | raw `0` | raw `0` | read-verified; scale/unit unresolved |
| Battery string count | `0x066A` | not requested | not requested | mask-declared unsupported on both |

The BMS mask declares `0x9000–0x901B` and `0x9020` supported on both devices.
It does **not** establish the battery model: the module string does. A zero
claim is never made for an unread or unsupported register.

### Alarms and status

device_1 returned one nonzero alarm word (`0x10000000`, word-0 bit 12 / mask
`0x1000`; combined U32 bit 28) while device_2 returned zero. Completed
firmware research identifies this bit as the **Battery low-temperature charging
indication** (operator wording exactly: `Battery low-temperature charging
indication`). The remaining alarm bit meanings are not published in the
inspected sources, so the flag is **not** a confirmed fault, zero is **not**
alarm-free, and the indication is **not** classified as harmless or as an
autonomous charging permission.

Firmware-derived default hysteresis for this indication is:

* BMS `V010033` (raw `0x900B = 10033`): activation `≤ 5.0 °C`, release `> 10.9 °C`.
* BMS `V010012` (raw `0x900B = 10012`): activation `≤ 5.0 °C`, release `> 5.9 °C`.

These thresholds are **firmware defaults only**; the actual runtime BMS
configuration has not been read and is not asserted. Raw `0x900B` and `0x9016`
words remain preserved, and the mapping `10033→V010033` / `10012→V010012` is an
inferred archive-version naming mapping, not an official protocol encoding
table. The flag records a low-temperature charging indication; observed
charging while set means it is not established as an unconditional charge
prohibition, and its exact interaction with dynamic current limits and
charging permission remains unverified.

Across nine completed discovery snapshots spanning about 1.5 hours, device_1
kept bit 28 continuously set and device_2 kept both words at zero. device_1 was
at 20 % SOC and 5 °C in every snapshot; device_2 was at 87–88 % SOC and 23 °C.
The bit therefore did not change with the small SOC drift on device_2 (it was
never set there) and no ARI SOC variation was observed. The second word
`0x9017` was zero on both devices throughout.

### Pack layout and module count

`0x900D = 0x0201` is read as two parallel groups with one pack each under the
documented high-byte/low-byte convention. That is a documented interpretation
of the register, not an independent confirmation that two physical modules are
installed. It is supported by the ARI installation reference: two BTS 5K
modules × 5.12 kWh = 10.24 kWh, the known installed capacity.

## Firmware-specific BMS real-time scaling (2026-12-27)

Static disassembly of the official inverter ARM response builders (`ESHV_ARM.bin`
file offsets `0x4f69c` V120005 and `0x4b7c0` V112351) shows that the BMS
real-time block `0x900E–0x9013` is scaled differently by the two inverter
firmware builds even though both read the same BMS internal fields:

| Register | V120005 / ARI scale | V112351 / Labor scale | Qualification |
|---|---|---|---|
| `0x900E` Realtime capacity | ×1 | ×0.1 | Physical unit unresolved (0.1 % vs 0.1 Ah); raw word preserved, never `%` |
| `0x900F` Total voltage | ×0.1 V | ×0.1 V | Low-side BMS/PCU boundary, not ~400 V inverter battery interface |
| `0x9010` Total current | ×0.1 A | ×0.01 A | Signed; charge/discharge sign and measurement point unresolved; no inversion |
| `0x9011` Cell average temperature | ×0.1 °C | ×1 °C | Verified by raw evidence (Labor raw 23 → 23 °C matching inverter 23 °C; ARI raw 70 → 7.0 °C) |
| `0x9012` SOC | ×1 % | ×1 % | Offset vs inverter SOC remains |
| `0x9013` SOH | ×1 % | ×1 % | Same scale |

The V120005 builder divides the internal capacity and signed current by 10 and
multiplies internal temperature by 10; V112351 copies those fields unchanged.
Existing documented V1.22 scales match V120005. Raw words are preserved; the
Viewer and local acquisition apply the verified firmware profile and explicitly
label the unresolved capacity unit, current sign/measurement point and
low-side scope. Summary history carries per-row scaling provenance; legacy
pre-scaling rows are rescaled once, already-scaled rows are never rescaled
again, and mixed/global-marker-only historical rows are explicitly flagged
ambiguous without guessing from magnitude. See
[BMS pack telemetry firmware scaling](research/bms-pack-telemetry-firmware-scaling-20261227.md).

## Nominal battery capacity

Both devices report the module type `BTS 5K` and a two-module layout. The
manufacturer datasheet gives **5.12 kWh nominal energy per BTS 5K module**
(LiFePO4). The application therefore offers a **calculated candidate**:

`2 modules × 5.12 kWh = 10.24 kWh nominal energy`

* Label: `calculated_from_module_profile`, `documented_candidate`.
* Sources: equipment-reported `0x9007` string and `0x900D` layout; SOFAR BTS 5K
  module datasheet (5.12 kWh per module).
* It is **not** a device-reported nominal-capacity register.
* It is **not** usable energy, remaining energy or a SOC-derived value.
* It is **not** substituted for the optional configured reference; both are
  shown separately, and the configured value is labelled as a local reference.
* No instantaneous voltage or SOC value is used anywhere in the derivation.

The agreement with the ARI installation reference (10.24 kWh) is supporting
evidence, not proof. For device_2 this is the first capacity figure; it remains
a documented-candidate calculation until the module profile or a direct
capacity register is independently validated.

No direct nominal-kWh register was found in the 2021 protocol, the V1.22
workbook or the inspected open-source implementations. The only capacity-like
registers in the BTS pack block are remaining and full-charge **Ah** for the
currently served pack.

### v0.4.1 battery-configuration reads (not used for capacity)

The V1.22 battery-configuration block was read on both devices and is
mask-supported: maximum charge/discharge current, charging voltage,
undervoltage protection, minimum discharge voltage, configured capacity Ah,
rated voltage, configuration cell type and off-grid recovery buffer.

| Register | device_1 | device_2 | Interpretation |
|---|---|---|---|
| `0x104B` max charge current | 35.0 A | 14.0 A | inverter-held configuration |
| `0x104C` max discharge current | 35.0 A | 14.0 A | inverter-held configuration |
| `0x1048` charging voltage | 0.0 V | 0.0 V | unset |
| `0x1049` undervoltage protection | 0.0 V | 0.0 V | unset |
| `0x104A` minimum discharge voltage | 42.0 V | 42.0 V | low-voltage profile, not the ~400 V tower |
| `0x104F` configured capacity | 200 Ah | 200 Ah | contradicts the installed modules |
| `0x1050` rated voltage | 450.0 V | 450.0 V | contradicts the ~400 V measured DC link |
| `0x1051` configuration cell type | 0 | 0 | unresolved code |
| `0x1052` off-grid recovery buffer | 5 % | 5 % | configuration |

The pair `0x104F × 0x1050` would imply 90 kWh, which contradicts the installed
2 × BTS 5K modules, the 10.24 kWh reference and the measured DC voltage.
These registers therefore describe an inverter-held configuration profile, not
the installed BTS capacity. **They are not used to calculate nominal energy**;
the application keeps the module-profile candidate and displays the
configuration values as unresolved configuration evidence, not as a limit or
capacity claim. No BMS dynamic current/power limits were found in the pack
block.

### v0.4.1 online groups and served pack

| Item | Register | device_1 | device_2 | Status |
|---|---|---|---|---|
| Online groups | `0x9022` | `3` (groups 1, 2) | `3` (groups 1, 2) | read-verified; bitmap, not module count |
| Pack block mask | `0x9040` ×4 | `0x03FFFFFFFFFFFFFF` | same | read-verified |
| Served pack before/after | `0x9044` | `0x0000` / `0x0000` | `0x0000` / `0x0000` | unchanged during the sequence |
| Pack remaining charge | `0x9072` | 51.5 Ah | 253.3 Ah | ARI consistent; Labor unresolved |
| Pack full-charge capacity | `0x9073` | 103.8 Ah | 107.9 Ah | documented scale; not nominal kWh |
| Pack cycle count | `0x9074` | 0 | 64 | matches `0x060A` on both |

`0x9022` answered although the acquired BMS mask (`0x000000010FFFFFFF`)
declares its bit clear; it is treated as a reviewed read-only exception and the
bitmap is stored with that contradiction. Groups 1 and 2 online matches the
`0x0201` layout (2 groups × 1 pack).

The served pack identifier `0x0000` was identical before and after the pack
values on both devices. ARI's remaining ≤ full-charge capacity. Labor reports
remaining (253.3 Ah) greater than full-charge capacity (107.9 Ah), which is
physically inconsistent for the documented scales; its pack values are therefore
retained as **unidentified/unresolved** observations and are not attributed to
a pack. The pack-level cycle count equals `0x060A` on both devices (0 and 64),
which supports the cycle-count interpretation without proving it.

`0x9044 = 0x0000` is also compatible with "not reported"; the application
therefore labels the pack identity as provisional. No selector (`0x9020`) was
written, so only the currently served pack is visible and complete module
coverage is **not** claimed.

## Battery power direction (v0.4.2)

The 2021 SOFAR protocol documents `0x0605 Current_Bat1` and `0x0606 Power_Bat1`
as **charge positive, discharge negative**. Stored observations agree:

* ARI: every stored battery power sample is non-negative; SOC rose 15→21 %,
  lifetime charge 3.0→3.2 kWh, lifetime discharge stayed 0.6 kWh.
* Labor: net integrated battery power is positive; SOC moved 87→88 % and back,
  lifetime charge 1326.2→1326.3 kWh, discharge stayed 360.8 kWh. Brief negative
  samples therefore correspond to discharge, but the counters did not cross a
  0.1 kWh step in the observed window.

The viewer now states the documented sign convention and shows a compact
Charging / Discharging / Idle direction derived only from the latest signed
battery power. Stored current and power words are not inverted. The direction
is documented and observationally consistent, not independently meter-validated.

## Coverage matrix

| Requested information | Classification | Authority and constraint |
|---|---|---|
| Battery presence | Locally observed | Varying `0x0604–0x0608` on both devices |
| Manufacturer / module model | Read-verified | `0x9007` = `BTS 5K` on both; ASCII semantics provisional |
| Number of installed modules | Documented interpretation | `0x900D` = 2 groups × 1 pack; cross-checked by capacity reference |
| Nominal battery capacity | Calculated documented candidate | 2 × 5.12 kWh; see above |
| Usable capacity | Unavailable | No validated register; nominal energy is not usable energy |
| Nominal voltage | Unavailable as a rated value | Measured `0x0604` is instantaneous, not nominal |
| BMS firmware / hardware version | Read-verified raw with inferred profile mapping | `0x900B` `10033→V010033` / `10012→V010012` is archive-corroborated, not official encoding; other codes unresolved |
| Chemistry | Documented candidate | Datasheet says LiFePO4 for BTS 5K; device cell-type code `0` unresolved |
| Charge/discharge current limits | Dynamic readback + inverter-held configuration kept separate | Dynamic `0x0644/0x0645` (A) and equivalent `V_battery × I_limit` presentation are candidates; dynamic BMS authority remains unverified. `0x104B`/`0x104C` are configured values |
| Charge/discharge permission | Supervised and permanent charging eligibility use the documented firmware/manual-control policy | No standalone permission register is assumed: eligibility requires clear BMS protection words, no unknown alarm bits, identified BMS firmware for a set low-temperature indication, available cell/battery temperature above the 0 °C low-temperature charging protection boundary, and fresh positive dynamic/configured current limits covering the proposed current. The 0x9016 bit 12/28 indication (firmware-default 5.0 °C activation / 10.9 °C hysteresis release) is not by itself a confirmed charging prohibition. The 0x900B firmware version is read in the local-acquisition snapshot plan. |
| Battery alarms / operating status | Read-verified raw with firmware-specific bit 12 mapping | `0x9016`/`0x9017`; word-0 bit 12 / combined bit 28 = Battery low-temperature charging indication; other bits unresolved; never mapped to alarm-free |
| Cell voltage / temperature | Unavailable | Requires the `0x9020` selector write, excluded by policy |
| Cycle count | Read-verified; provisional semantics | `0x060A` and `0x9074` agree (0 / 64); 0 may mean new or unsupported |
| Remaining / full-charge Ah | Read for the served pack | ARI consistent; Labor remaining > full → values unresolved |
| Online groups | Read-verified bitmap | `0x9022` = 3 → groups 1, 2; mask bit declared clear |
| Battery serial numbers | Unavailable | Pack block behind the selector write |

## Safety and follow-up

* No BMS selector (`0x9020`), pack write, setting or firmware action was used.
* The BMS mask, module string and layout are stored with their original words,
  request/response timestamps, latency, catalogue/decoder identity and
  `documented_unverified` status.
* The v0.4.1 sequence read `0x9040`, `0x9044` before/after, `0x9072/0x9073` and
  `0x9074`, plus the battery-configuration block and lifetime counters. These
  identify one served pack, not all packs.
* Remaining: per-pack cell data and other packs require the `0x9020` selector
  write, which is excluded. No claim of complete module coverage is made.
* The configuration profile (200 Ah / 450 V) must not be used for nominal
  energy until its meaning is resolved; the module-profile candidate remains
  the supported capacity calculation.
