# Firmware and protocol applicability

The SOFAR application observations supplied by the user show two distinct inverter firmware and protocol generations. Private inverter serials and site wiring details belong in ignored local reference metadata, **not** this document, tracked fixtures, or example configuration. The application observations are **not locally acquired Modbus values**.

| Device | User-reported model | User-reported DSP/ARM | User-reported protocol | Register compatibility |
|---|---|---|---|---|
| `inverter_home` | HYD 10KTL-3PH | V120005 | 1.36 | Unknown for V1.22 definitions |
| `inverter_lab` | HYD 8KTL-3PH | V112351 | 1.08 | Unknown for V1.22 definitions |

v0.6.4 prepares fault, energy, internal, BMS, system and PCC-context
definitions from the V1.22 workbook. The fault map (`sofar-g3-v1.22-faults/1`)
is a 480-bit documented candidate; its applicability to the installed 1.08 and
1.36 builds is **not** established. `MeterCommFault` was added to the V1.22
workbook in February 2021, but that does not prove either build emits the same
fault number. The diagnostic plans are opt-in and disabled by default; bounded physical
acceptance is recorded in the
[v0.6.4 physical acceptance record](diagnostics-physical-evidence.md).
See [diagnostics acquisition](diagnostics-acquisition.md).

The manufacturer-looking 2021 G3 protocol and V1.22 workbook are **documented candidates**, not firmware release notes. The [manufacturer download center](https://downloads.sofarsolar.eu/) has product/firmware materials, but no verified mapping from these protocol documents to both physical firmware builds or the Austrian safety profile has been established. Auxiliary candidate1/2/3/4 snapshots retain *unknown firmware applicability* despite successful local reads; the BMS reads in candidate4 are read-verified for both builds; `0x900E–0x9013` firmware-specific scaling is verified from the V120005/V112351 ARM response builders (capacity/current/temperature differ), while capacity physical unit, current sign and other encodings remain unresolved. Bounded FC03 reads of 0x0044 and the master/slave and communication-chip version blocks matched the user's previously reported protocol/DSP strings on both devices; the communication-chip value also matched those strings but is **not proof** of an ARM firmware identity. The historical live electrical catalogue `sofar_hyd_g3/0.1.0` is unchanged. Reject cross-revision physical-semantic comparison when interpretation or units diverge. Documented mask accessibility alone does not establish physical correctness.

An application error when attempting to enable Unbalanced Support at home does **not** prove the current stored state, reveal the rejecting component, or prove firmware causation. Disabled Parallel Control is already satisfied as a reported prerequisite. No repeated operation, writes, firmware change, or physical setting change is proposed.

## Per-device capability matrix (v0.3.9)

Classification used below, per register and per device:

| Term | Meaning |
|---|---|
| Documented | Present in an inspected protocol document; no local device answer claimed |
| Read-verified | The device physically answered FC03 with original words at that address |
| Semantically validated | The interpretation was independently checked against a physical reference |
| Unsupported | The device's own capability mask declares the address unsupported |
| Unavailable | No validated, applicable definition exists |
| Unresolved | Evidence exists but interpretation, applicability or mask meaning is open |

No register in this matrix is semantically validated: there is no independent
electrical reference for sign, scale or measurement point yet. "Read-verified"
does not imply correctness.

| Region / register | device_1 (V120005, 1.36) | device_2 (V112351, 1.08) |
|---|---|---|
| `0x0044` protocol BCD | Read-verified `01.36` | Read-verified `01.08` |
| `0x0445` serial, `0x044D` hardware, `0x044F/0453/0457` versions | Read-verified; all three version fields returned the same string; distinct identities unresolved | Same; same-string observation unresolved |
| `0x0480–0x0483` AC mask | Read-verified, one static value per device | Read-verified, one static value per device |
| `0x0484` frequency, `0x0485/0488` total P, `0x048D-0x048F` L1, `0x0498-0x049A` L2, `0x04A3-0x04A5` L3 voltage/current/active power, `0x04AE/04AF` reported external/load P | Mask-supported, varying words | Mask declares the per-phase active-power addresses unsupported, yet they return varying words consistent with the total (unresolved) |
| `0x0485/0486/0489` totals and Q | `0x0486` supported; 4 distinct mask-era values (−10…20 var); `0x0489` unsupported and zero | All declared unsupported; `0x0486` nonzero in 10 of 16,353 mask-era samples (unresolved) |
| Per-phase Q, PF candidates, reported S | Declared unsupported, word `0x0000` only | Declared unsupported, word `0x0000` only |
| `0x04BD` reported PF | Declared unsupported, constant `−1.000` | Declared unsupported, constant `−0.999` |
| `0x0584–0x0589` PV | Read-verified | Read-verified |
| `0x0604–0x0609` battery U/I/P/T/SOC/SOH | Read-verified, varying | Read-verified, varying |
| `0x0600` battery block mask, `0x060A` cycle count | Mask and count read-verified; mask supports `0x0600–0x0611`, count `0` | Mask read-verified; supports `0x0600–0x060A`, count `64` |
| `0x0640` battery totals mask, `0x0667–0x0669` | Read-verified; totals mask identical to device_2 | Read-verified; `0x0668`/`0x0669` agree with live battery SOC/SOH |
| `0x9000` BMS mask, `0x9007` module, `0x900B–0x900D`, `0x9016–0x9017` | Read-verified: `BTS 5K`, layout `0x0201`, bit 28 set persistently | Read-verified: `BTS 5K`, layout `0x0201`, alarms zero |
| `0x9022` online groups | Read-verified `0x0003`; mask bit clear (reviewed exception) | Read-verified `0x0003`; same mask contradiction |
| `0x9040` pack mask, `0x9044` served pack, `0x9072–0x9074` | Read-verified; one pack, ARI Ah consistent | Read-verified; one pack, remaining > full (unresolved) |
| `0x1048–0x1052` battery configuration | Read-verified; 200 Ah / 450 V profile contradicts installation | Read-verified; same profile, different max currents |
| `0x0696`/`0x069A` lifetime counters | Read-verified 3.0 / 0.6 kWh | Read-verified 1326.2 / 360.8 kWh |
| `0x1060` PCC sample mode / `0x1062` CT ratio | Read-verified: mode 1 (power meter), ratio 40; mask bit for `0x1060` clear (reviewed exception) | Raw `[0]`: `V112351` leaves the `0x1060` response word unpopulated; raw zero does not establish meter disabled/unselected. Ratio 40. CHINT DTSU666 installed on both. |
| `0x04B0–0x04BC` grid/CT words | Mask-unsupported; `0x0000` in every stored sample | Mask-unsupported; `0x0000` in every stored sample |
| `0x06C0` internal mask, `0x06CC` DC bus | Mask read; DC bus read-verified | Mask read-verified; `0x06ED` is mask-declared unsupported (no request) |
| `0x0680` energy mask, `0x068C–0x0698` daily counters | Read-verified | Read-verified |
| `0x06ED` rated power | Unsupported by mask, not requested | Mask not acquired, not requested |
| `0x1040` battery-config mask | Read-verified | Read-verified; same value as device_1 |
| `0x104D/104E` battery DoD/EoD | Read-verified | Read-verified |
| `0x1060` PCC sample source | Unsupported by mask, not requested | Unsupported by mask, not requested |
| `0x1100–0x1110` remote control and energy mode | Read-verified | Read-verified |
| BMS pack block `0x9040+` | Read-verified: served pack only, no selector write | Read-verified: served pack only; remaining > full (unresolved) |

The two devices share identical general, system-information, energy-statistics,
internal (device_1 measured), remote-control and battery-configuration masks.
The AC masks differ only in four bits (`0x0486` total Q and the three per-phase
inverter active-power addresses). That is the only observed firmware-linked
capability difference in the AC region; it must not be generalized into a
protocol-version rule without more devices.

The same three version fields (communication chip, master, slave) returning an
identical string on a device is a known anomaly. It does not establish that the
fields are independent firmware identities of the corresponding processors.

No cross-revision semantic comparison is claimed. Equal addresses on 1.08 and
1.36 are documented with equal meaning, but only the local words and mask are
evidence.

For the 2026-12-19 complete read-only firmware/identity inventory, downloaded
official V112351/V120005 package inspection and preliminary migration assessment,
see [ARI/Labor firmware inventory and V112351 migration assessment](research/ari-firmware-inventory-and-v112351-migration-assessment.md).
That assessment records a NO-GO for the actual downgrade pending manufacturer
confirmation of exact ARI hardware/Austria safety package, battery/BMS/PCU/BDU
compatibility, downgrade/rollback procedure and 01.08 logger/meter support.
For the independent read-only review of `0x1060`, stale `0x1029`, BMS firmware
and protocol/safety-profile semantics using historical LCD/app photographs,
older archives and retained measurements, see [ARI/Labor firmware semantics
independent review](research/ari-labor-firmware-semantics-independent-review.md).
