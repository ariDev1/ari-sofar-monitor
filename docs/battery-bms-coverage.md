# Battery and BMS coverage (v0.4.0)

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
| BMS version | `0x900B` | raw `10033` | raw `10012` | read-verified; encoding unresolved |
| Cell type | `0x900C` | raw `0` | raw `0` | read-verified; code table unresolved |
| Pack layout | `0x900D` | `0x0201` (2 groups × 1 pack) | `0x0201` | read-verified; byte meaning documented |
| BMS alarm words | `0x9016` ×2 | `0x10000000` (bit 28) | `0x00000000` | read-verified; bit meanings unverified |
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

device_1 returned one nonzero alarm word (`0x10000000`, bit 28) while device_2
returned zero. The vendor bit meanings are not published in the inspected
sources, so bit 28 is **not** interpreted as a fault and zero is **not**
interpreted as alarm-free. The SOC difference (20 % vs 88 %) is a plausible but
unproven context, not an explanation.

### Pack layout and module count

`0x900D = 0x0201` is read as two parallel groups with one pack each under the
documented high-byte/low-byte convention. That is a documented interpretation
of the register, not an independent confirmation that two physical modules are
installed. It is supported by the ARI installation reference: two BTS 5K
modules × 5.12 kWh = 10.24 kWh, the known installed capacity.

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
currently served pack; they were not read in this run because that block is
multiplexed and requires separate review.

## Coverage matrix

| Requested information | Classification | Authority and constraint |
|---|---|---|
| Battery presence | Locally observed | Varying `0x0604–0x0608` on both devices |
| Manufacturer / module model | Read-verified | `0x9007` = `BTS 5K` on both; ASCII semantics provisional |
| Number of installed modules | Documented interpretation | `0x900D` = 2 groups × 1 pack; cross-checked by capacity reference |
| Nominal battery capacity | Calculated documented candidate | 2 × 5.12 kWh; see above |
| Usable capacity | Unavailable | No validated register; nominal energy is not usable energy |
| Nominal voltage | Unavailable as a rated value | Measured `0x0604` is instantaneous, not nominal |
| BMS firmware / hardware version | Read-verified raw; unresolved encoding | `0x900B` values differ; no version format established |
| Chemistry | Documented candidate | Datasheet says LiFePO4 for BTS 5K; device cell-type code `0` unresolved |
| Charge/discharge current limits | Unavailable | No validated register identified |
| Charge/discharge permission | Unavailable | No validated register identified |
| Battery alarms / operating status | Read-verified raw; unresolved bits | `0x9016` words; never mapped to alarm-free |
| Cell voltage / temperature | Unavailable | Requires the `0x9020` pack selector write, excluded by policy |
| Cycle count | Read-verified; provisional semantics | `0x060A` = 0 / 64; whether 0 means new or unsupported is unresolved |
| Remaining / full-charge Ah | Documented candidate, not read | `0x9072`/`0x9073` in the multiplexed pack block |
| Battery serial numbers | Unavailable | Pack block behind the selector write |

## Safety and follow-up

* No BMS selector (`0x9020`), pack write, setting or firmware action was used.
* The BMS mask, module string and layout are stored with their original words,
  request/response timestamps, latency, catalogue/decoder identity and
  `documented_unverified` status.
* Next reviewed steps: mask `0x9040`, then read-only `0x9044` (served pack id),
  `0x9072/0x9073` (Ah of that pack) and `0x9074` (cycle count of that pack).
  These identify one served pack, not all packs, unless the operator authorizes
  selector writes (currently excluded).
