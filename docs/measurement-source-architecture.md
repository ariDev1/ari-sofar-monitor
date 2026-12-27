# Electrical measurement-source architecture (v0.4.2)

This page records which component supplies each locally visible quantity. It is
based on the SOFAR 2021 protocol, the V1.22 three-phase workbook, the stored
local evidence and the reviewed open-source mappings. It does not claim that a
register name alone establishes the physical measurement point.

## Sources by quantity

| Quantity | Registers | Source / location | Status |
|---|---|---|---|
| Inverter phase voltage | `0x048D/0498/04A3` | Inverter internal AC measurement | Read-verified, varying |
| Inverter phase current | `0x048E/0499/04A4` | Inverter output current measurement | Read-verified, varying |
| Inverter phase active power | `0x048F/049A/04A5` | Inverter output (signed) | Read-verified; Labor mask contradiction |
| Inverter total active power | `0x0485` | Inverter output total | Read-verified |
| Inverter total reactive power | `0x0486` | Inverter output total | Read-verified on ARI only; sign convention provisional |
| Inverter per-phase Q / PF | `0x0490/0491`, `0x049B/049C`, `0x04A6/04A7` | Documented inverter output | Zero words, mask-unsupported |
| PCC total active power | `0x0488` | Inverter PCC register; source depends on `0x1060` | Read-verified, varying |
| PCC phase current | `0x0492/049D/04A8` | Inverter PCC register; meter/CT or inverter estimate | Read-verified |
| PCC phase active power | `0x0493/049E/04A9` | Inverter PCC register; source depends on `0x1060` | Read-verified |
| PCC total/phase Q and PF | `0x0489/0494/049F/04AA`, `0x0495/04A0/04AB` | Documented PCC meter/CT values | Zero words, mask-unsupported |
| Grid phase-to-neutral voltage | `0x04B0/04B5` | Documented grid/CT block | Mask-unsupported, **zero in every stored sample** |
| CT phase current | `0x04B3/04B8` | Documented CT current | Mask-unsupported, zero |
| Grid line voltage | `0x04BA/04BB/04BC` | Documented line voltages | Mask-unsupported, zero |
| Reported total PF | `0x04BD` | V1.22 `Power_Factor`; 2021 PDF leaves it empty | Constant `−1.000`/`−0.999`, mask-unsupported; unresolved |
| Battery voltage/current/power/SOC/SOH/temperature | `0x0604–0x0609` | Inverter battery block (BMS/inverter) | Read-verified; charge positive documented |
| Battery cycle count | `0x060A` | Inverter battery block | Read-verified |
| Battery energy counters | `0x0694/0698`, `0x0696/069A` | Inverter energy statistics | Read-verified |
| BMS identity/status/pack | `0x9000–0x9017`, `0x9022`, served-pack block | BMS via inverter | Read-verified; firmware-specific `0x900E–0x9013` scaling verified (V120005 documented vs V112351 ×0.1 capacity, ×0.01 A current, ×1 °C temperature); capacity unit, current sign and other encodings partly unresolved |

## PCC source configuration

The V1.22 workbook documents `0x1060` `PCCSampleMode` (0 not used, 1 power
meter, 2 CT, 3 ARPC, 4 collector) and `0x1062` `CT_rate`. Both were read on
2026-12-12 with operator authorization:

| Device | `0x1060` raw response | Inverter sample-mode interpretation | `0x1062` CT ratio |
|---|---|---|---|
| ARI | `1` | power meter selected | 40 |
| Labor | `0` | response word unpopulated on `V112351`; raw zero does **not** establish meter disabled/unselected | 40 |

`0x1060` answered although the acquired battery-configuration mask declares its
bit clear: a third confirmed mask/behaviour contradiction. `0x1062` is
mask-supported. Both are **inverter response/configuration words**, not meter
identity, physical presence, wiring or communication status.

The operator has separately confirmed that **both installations use identical
CHINT DTSU666 three-phase smart meters supplied by SOFAR**. That is installation
reference information, not locally acquired metadata. It means:

* Prior firmware analysis established that `V112351` leaves the Labor `0x1060`
  response word unpopulated. Raw zero must **not** be interpreted as "not used",
  "meter disabled", "meter unselected", or "no physical meter". Labor's actual
  PCC source configuration/fallback remains unresolved.
* ARI's `0x1060 = 1` does not prove that the meter is communicating or that the
  PCC values are meter-derived; it only says the power-meter mode is selected.
* Meter communication status, firmware, model and address are not exposed in the
  inverter register map. No identity/status register is documented in the
  inspected protocols.

**No meter manufacturer, model, address, firmware or positive communication-
status register is documented in the inspected protocols.** Automatic
meter-model identification is therefore **not supported** by this interface.
The V1.22 fault table does document a `MeterCommFault` fault bit (fault 105)
and a `CTDisconnect` bit (fault 45). v0.6.4 prepares read-only acquisition of
the fault words, but a zero fault bit is not proof that the meter is healthy or
that native meter registers are reachable. `0x1069` `PCCPowerDeviation` is
documented as an inverter configuration value, but both currently known
devices declare it unsupported, so it is not requested.

## CHINT DTSU666 meter interface

SOFAR HYD 5–20KTL-3PH manual V13.2 section 5.10.3 documents a dedicated meter
RS485 port: inverter COM pin 5 = RS485+ A2, pin 6 = RS485− B2; CHINT terminal
24 = A, terminal 25 = B. The meter is on its **own RS485 bus**, used by the
inverter; it is not part of the inverter's Modbus address space.

The CHINT operation manual ZTY0.464.1002 documents IEEE-754 single-precision
values (high word/ABCD first), FC03 read, with phase voltages, currents,
active/reactive power, power factor, frequency and four-quadrant reactive
energy. A separate research catalogue,
`registers/chint_dtsu666_research.toml`, records the addresses, scales, units
and sources. It is **not** assigned to a device, not read-authorized and not
part of the live acquisition path.

No documented forwarding of arbitrary CHINT register requests through the
inverter or the SOLARMAN V5 logger was found. The inverter exposes only its
mapped PCC values. v0.6.0 implements a **separate passive receive-only**
meter-side evidence path, offline-tested with synthetic fixtures. A physical
capture still requires a separately reviewed isolated listener, exclusive bus
ownership and operator authorization; no second active master is added. See
[CHINT integration](chint-integration.md).

## Consequences

* ARI's PCC registers are configured to be fed by a power meter. Labor's
  `0x1060` response word is unpopulated on `V112351`; raw zero does not
  establish that the CHINT meter is disabled or unselected. Labor's PCC
  registers are **not established** as meter-derived measurements; their
  provenance and source configuration remain unresolved, not "no meter".
  See the [PCC sample-mode, native CHINT and synchronized comparison plan](research/pcc-sample-mode-chint-synchronized-comparison-plan.md)
  for the 2026-12-19 correlation review, register mapping and capture design.
* The documented grid/CT voltage and CT-current words are zero on both devices.
  No measured PCC phase voltage source is established. PCC phase S/N/PF are
  not treated as measured; experimental `U_PCC_est ≈ U_INV` and
  estimated PCC S/N/PF/`|Q|_est` are available only under explicit validity,
  assumptions, 60 s prior-state freshness and provenance rules (direct reported
  PCC voltage takes precedence; otherwise withheld); see
  [experimental electrical reconstruction](electrical-reconstruction.md).
* PCC Q/PF per phase and total remain zero and mask-unsupported. No alternative
  local signed-Q region was found.
* `0x04BD` is documented as total PF in V1.22 but is empty in the 2021 protocol.
  Its constant negative near-unity value is consistent with a default/placeholder
  or unity displacement PF; it remains **unresolved** and is not used as a
  measurement or an input.
* The logger is a transparent transport in the tested SOLARMAN V5 configuration;
  no additional local measurement registers were observed through it. This does
  not prove that no other transport exposes more; no alternative transport was
  implemented.

## Battery direction

The 2021 protocol documents `0x0605 Current_Bat1` and `0x0606 Power_Bat1` as
**charge positive, discharge negative**. Stored observations agree:

* ARI: positive battery power throughout the long window, SOC 15→21 %, lifetime
  charge 3.0→3.2 kWh, lifetime discharge 0.6 kWh unchanged.
* Labor: net positive integrated battery power, SOC 87→88 %, lifetime charge
  1326.2→1326.3 kWh, discharge 360.8 kWh unchanged.

The UI therefore labels the sign convention and a compact Charging/Discharging/
Idle direction while leaving every stored signed value untouched. This is
documented and observationally consistent, not independently meter-validated.

## Alternative local interfaces

* **SOLARMAN V5 transparent Modbus** is the current transport. It forwards FC03
  requests to the inverter map; no additional local measurement registers were
  observed through it.
* **Direct inverter RS485 / Modbus RTU** documents the same register map. It is
  not implemented here; it would require a separate transport and physical
  wiring/ownership review, and must not introduce a second master on the
  inverter-meter bus.
* **Meter-side Modbus RTU** would require a known meter model, address and
  wiring. No local meter identity is exposed, and no meter-side connection is
  attempted.
* **Modbus TCP gateways** change transport, not the inverter register space.

No evidence was found that another transport exposes a larger measurement map.
The application keeps the existing SOLARMAN V5 path and does not require any
additional adapter, meter, cloud account or credential.

## SOLARMAN parity

The official application may show cloud-side calculations or values from a
meter/battery that are not present in the local inverter map. No local register
was found for a meter identity, meter phase voltage or a second signed-Q source.
No cloud access or credential handling is introduced.
