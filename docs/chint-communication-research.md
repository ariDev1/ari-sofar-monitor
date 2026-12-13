# CHINT DTSU666 communication research (v0.4.3a1)

> **v0.6.0 update:** the documented research conclusion is unchanged: no
> inverter/SOLARMAN forwarding path is claimed. v0.6.0 implements the separate
> **passive meter-side** evidence path with synthetic offline validation. No
> physical capture, second master, write or scan was performed. See
> [CHINT integration](chint-integration.md) and
> [physical integration](chint-physical-integration.md).

Scope: determine whether the existing SOLARMAN V5 / SOFAR inverter path can
reach the CHINT DTSU666 meters that the operator confirms are installed on both
sites, and which mechanisms remain hypotheses. **No physical request, connection
or configuration change was made for this research.** The installed meter is an
installation reference, not acquired metadata.

## Three separate questions

| Layer | Question | Evidence here |
|---|---|---|
| Physical connectivity | Is the meter wired to something this workstation can reach? | Operator-confirmed installation. SOFAR HYD manual V13.2 §5.10.3 documents a dedicated meter RS485 port (inverter COM pin 5 = A2, pin 6 = B2; CHINT terminal 24 = A, 25 = B). |
| Transport addressing | Can a request be addressed to the meter through an existing interface? | The logger tunnel addresses the **inverter** Modbus slave. No documented equipment-category frame or meter slave route exists. |
| Register namespace | In which address space do the CHINT registers live? | Meter-side `0x0000/0x1000/0x2000` space from CHINT manual ZTY0.464.1002. It is **not** the inverter's `0x0xxx/0x1xxx/0x2xxx` space and shares no mask semantics. |

Changing a slave ID or the SOLARMAN frame type moves within the first two
layers only; it does not by itself change the register namespace the inverter
forwards.

## Evidence sources

| Source | Revision / location | Use |
|---|---|---|
| `pysolarmanv5` | 3.0.6 installed; `pysolarmanv5/pysolarmanv5.py` | V5 frame structure, frame type, slave ID, transport limits |
| This project | `src/ari_sofar/transport/solarman_v5.py` | Only FC03 `read_holding_registers` to the configured inverter slave |
| SOFAR 2021 protocol | full PDF, grid/PCC and battery/configuration areas | Inverter register map; no meter namespace or forwarding |
| SOFAR V1.22 workbook | `Address Description`, `Mask` sheets | `0x1060` sample mode, `0x1062` CT ratio, documented grid words |
| SOFAR HYD 5–20KTL-3PH manual V13.2 | section 5.10.3 (operator citation) | Dedicated meter RS485 wiring |
| CHINT DTSU666 manual | ZTY0.464.1002, sections 4.3/4.4 | Meter-side register map, RS485 settings, F32 format, ratios |
| `sofar-modbus` (Apache-2.0) | reviewed source | Inverter polling only; no meter proxy |
| HA-Solarman | reviewed YAML | Inverter polling only; no meter proxy |

## Mechanisms investigated

### 1. SOLARMAN V5 FC03 to the inverter

* Source/revision: `pysolarmanv5` 3.0.6.
* Source location: `_v5_frame_encoder` / `_v5_frame_decoder` in
  `pysolarmanv5/pysolarmanv5.py`; project wrapper
  `src/ari_sofar/transport/solarman_v5.py`.
* Hardware/firmware: any SOFAR inverter behind a SOLARMAN LSW V5 logger; used
  by both installations.
* Communication route: TCP 8899 → V5 envelope → logger → inverter Modbus RTU.
* Supported operation: read holding registers (FC03) of the configured inverter
  slave only.
* Evidence strength: **strong** — this is the accepted acquisition path, proven
  by stored cycles.
* Remaining uncertainty: none for inverter registers.
* Additional hardware: no.
* Physical verification justified: no.

### 2. Changing the Modbus slave ID

* Source/revision: `pysolarmanv5` 3.0.6 (`mb_slave_id` argument).
* Source location: `mb_slave_id` is inserted inside the forwarded RTU frame.
* Hardware/firmware: as above.
* Route: same inverter bus, different RTU address.
* Supported operation: address another slave **on the inverter's bus**.
* Evidence strength: **strong negative** — the CHINT meter is not on that bus;
  the SOFAR manual puts it on the inverter's separate meter RS485 port.
* Remaining uncertainty: whether some SOFAR model bridges the two ports
  internally is undocumented.
* Additional hardware: no.
* Physical verification justified: no — there is no address to test that the
  documentation places on that bus.

### 3. Changing the SOLARMAN Frame Type

* Source/revision: `pysolarmanv5` 3.0.6 hard-codes `v5_frametype = 0x02` and
  validates `0x02` in replies.
* Source location: `PySolarmanV5.__init__` (`self.v5_frametype = bytes.fromhex("02")`),
  `_v5_frame_decoder`.
* Hardware/firmware: all tested loggers.
* Route: V5 envelope header/payload.
* Supported operation: selects the logger payload class for inverter Modbus
  tunnel traffic. No documented alternative equipment category exists.
* Evidence strength: **strong for the observed value; negative for the
  hypothesis** — the current value `0x02` is the inverter tunnel, not a meter
  selector. No manufacturer document maps other frame types to meter access.
* Remaining uncertainty: undocumented firmware may accept other values.
* Additional hardware: no.
* Physical verification justified: no — testing blind frame-type values on live
  equipment is exactly the un-authorized exploration this project excludes.

### 4. SOFAR meter proxy / transparent forwarding

* Source/revision: SOFAR 2021 protocol; V1.22 workbook; reviewed `sofar-modbus`
  and HA-Solarman code.
* Source location: inverter register map and reviewed implementations.
* Hardware/firmware: HYD 5–20KTL-3PH family.
* Route: inverter → meter RS485.
* Supported operation: the inverter reads the meter for its own PCC sample; no
  documented command envelope, proxy register window or opcode forwards
  arbitrary CHINT requests from an external master.
* Evidence strength: **documented negative** — absence of a documented
  mechanism in three independent sources. Not proof of impossibility.
* Remaining uncertainty: a vendor-private mechanism could exist.
* Additional hardware: no for hypothesis testing, but the only evidenced
  alternative is a meter-side master (see 7).
* Physical verification justified: only if a documented request format is found.

### 5. Logger-side cached electrical measurements

* Source/revision: `pysolarmanv5` 3.0.6; SOLARMAN V5 path in this project.
* Source location: transport layer; no cache API is implemented or documented.
* Hardware/firmware: SOLARMAN LSW V5.
* Route: local logger interface (TCP 8899).
* Supported operation: Modbus RTU tunnelling as tested.
* Evidence strength: **negative for local cache access** — no documented local
  register/API exposes cached meter values; cloud values are not local evidence.
* Remaining uncertainty: vendor cloud API only.
* Additional hardware: no.
* Physical verification justified: no.

### 6. Inverter PCC measurement registers (mapped values)

* Source/revision: SOFAR 2021 protocol; V1.22 workbook masks.
* Source location: `0x0480/62` AC block, `0x04B0–0x04BD`, `0x1060`, `0x1062`.
* Hardware/firmware: both tested inverters.
* Route: inverter map via the accepted path.
* Supported operation: read the inverter's mapped PCC values and its sample-mode
  configuration.
* Evidence strength: **strong that these are inverter-mapped values; weak that
  they equal raw meter registers** — no documented 1:1 mapping, and mode 0 on
  Labor coexists with both zero and nonzero PCC words.
* Remaining uncertainty: whether any PCC word is a direct meter passthrough.
* Additional hardware: no.
* Physical verification justified: yes, but only as a **comparison** against a
  meter-side read or reference instrument; not as a proxy claim.

### 7. Direct meter-side RS485

* Source/revision: CHINT manual ZTY0.464.1002 (RS485, FC03, register table);
  SOFAR HYD V13.2 §5.10.3 wiring.
* Source location: not implemented in this project.
* Hardware/firmware: CHINT DTSU666/DTSU666-CT.
* Route: a separate RS485 master on the meter bus (CHINT terminals 24/25).
* Supported operation: FC03 reads of the documented meter registers.
* Evidence strength: **strong for capability, unresolved for access** — the
  inverter is the existing master on that bus; a second master requires
  electrical/ownership review and must not be added ad hoc.
* Remaining uncertainty: bus arbitration, termination, existing master polling
  timing, meter address/baud settings.
* Additional hardware: yes — an isolated USB/RS485 interface or equivalent.
* Physical verification justified: **later**, only after an operator-approved
  plan for exclusive ownership/isolation; deferred beyond this milestone.

### 8. Alternative local inverter interfaces

* Source/revision: SOFAR manual/inspected protocols.
* Route: inverter service/USB/RS485 port; Modbus TCP gateway.
* Supported operation: the same inverter register map.
* Evidence strength: **strong negative for meter registers** — no document shows
  meter addresses served on these interfaces.
* Remaining uncertainty: none material for meter access.
* Additional hardware: possibly an adapter/gateway.
* Physical verification justified: no.

### 9. SOLARMAN cloud

* Route: internet → vendor cloud.
* Supported operation: vendor-reported values.
* Evidence strength: excluded by project policy (no cloud dependency, values are
  not locally acquired evidence).
* Additional hardware: no; requires a cloud account.
* Physical verification justified: no.

### Conclusion

Frame type `0x02` is documented and implemented as the inverter/logger tunnel.
No document in the reviewed sources assigns it an equipment-category meaning for
the CHINT meter, and no documented mechanism lets a changed frame type or slave
ID cross from the inverter's RS485 port to the meter bus. **No documented and
applicable mechanism for meter-register forwarding was found.** This is an
evidence-supported negative result, not a proof that forwarding is impossible in
undocumented firmware. The only documented route to raw CHINT registers is a
separate meter-side RS485 master, which requires physical/ownership review and
is **not** implemented.

## CHINT catalogue review

`registers/chint_dtsu666_research.toml` (version `0.1.0-candidate2`, 32
definitions) remains research-only, unassigned and not a request list. Reviewed
against ZTY0.464.1002:

* Values are **IEEE-754 single precision, two registers each**; the manual's
  note states "single-precision floating point mode is assumed to be 0,
  ABCD (high type in the front, low byte behind)", which is why the decoder
  reads the high word first. FC03 read only.
* **Two different scaling layers must not be conflated.** (1) A *fixed*
  engineering-unit factor is part of each register definition: voltage ×0.1 V,
  current ×0.001 A, active/reactive power ×0.1 W/var, PF ×0.001, frequency
  ×0.01 Hz. The catalogue stores exactly these factors and nothing else.
  (2) A *dynamic* transformer-ratio correction depends on the installed CT/PT
  settings and is **not** part of the stored value.
* The register table is explicitly **secondary-side data** ("Electricity data
  on the secondary side", "Power secondary side data"), and the manual's
  troubleshooting table confirms that communicated values are secondary-side
  and must be multiplied by the transformer ratios. The canonical formulas,
  each applied **once**, are:

  | Quantity | Primary value |
  |---|---|
  | Voltage | `read × (UrAt × 0.1)` (`0x0007`) |
  | Current | `read × IrAt` (`0x0006`) |
  | Active/reactive power, energy | `read × IrAt × (UrAt × 0.1)` |
  | Power factor, frequency | unscaled (dimensionless / already Hz) |

  `UrAt` is itself a ×0.1-encoded ratio: a 1:1 PT reads `UrAt = 10`
  (10 × 0.1 = 1). The `0.1` belongs **inside** the UrAt factor. Applying both
  `UrAt` and an additional `× 0.1`, or applying the factor to a value the
  firmware already ratio-corrected, would double-count the PT ratio. The
  catalogue records "applied once" with each definition to make that explicit.
* Unresolved dependencies: the installed `IrAt`/`UrAt` values are not read
  locally; the manual's display section describes primary-side display data
  while the register section is secondary-side; and it is not established
  whether any firmware variant ratio-corrects communication values. Until a
  meter-side read and the ratio registers confirm the behaviour, no
  primary-side value is claimed and no ratio is assumed.
* Line voltages `0x2000/0x2002/0x2004`; phase voltages `0x2006/0x2008/0x200A`;
  phase currents `0x200C/0x200E/0x2010`; active power total/phases
  `0x2012–0x2018`; reactive power `0x201A–0x2020`; PF `0x202A–0x2030`;
  frequency `0x2044`; four-quadrant reactive energy `0x1032/0x103C/0x1046/0x1050`.
* **Added after review:** active-energy totals `0x101E` (positive) and `0x1028`
  (negative); software version `0x0000`; wiring mode `0x0003` (0 = 3P4W,
  1 = 3P3W); CT ratio `0x0006`; PT ratio `0x0007` (register ×0.1).
* **Power direction:** the manual documents the PF sign (positive inductive,
  negative capacitive) and includes a four-quadrant measurement diagram
  (Figure 11) that relates input/output active and reactive power to the four
  quadrants. The extracted figure does not provide an unambiguous sign table,
  and no text maps active/reactive power signs to import/export. The energy
  note says "Combined active energy = Positive active energy + Reserve active
  energy", so `0x101E` (ImpEp) and `0x1028` (ExpEp) are recorded with the
  manual's own positive/negative wording; a mapping to import/export or
  charge/discharge is **not** assumed. These remain unresolved.
* **Word order:** the manual documents ABCD with the high byte first; the
  project reads the high register word first accordingly. A swapped-word meter
  would decode as a completely different magnitude, so this remains an
  unverified transport assumption until a meter-side read is available.
* **Phase values** are marked invalid in three-phase three-wire mode
  (`0x0003 = 1`); wiring mode must be read before interpreting them.
* **Apparent power:** the manual's feature description mentions apparent power
  and apparent energy, but the inspected register table (section 4.3) defines
  no S register; the `0x2022–0x2028` gap is simply absent. No apparent-power
  candidate was invented, and `0x2022–0x2028` must not be assumed to hold S.
  Apparent power can only be calculated from U/I when read directly, clearly
  labelled as a calculation.
* **Firmware applicability:** the manual covers DTSU666 and DTSU666-CT. The
  installed model is operator-confirmed as DTSU666; no definitions were copied
  from unrelated variants. Firmware version/encoding at `0x0000` is unresolved.
* The meter address space is entirely separate from the inverter namespace.

## Status

* No physical requests, writes, scans, new connections or second master.
* No forwarding path is claimed or activated.
* Raw CHINT access is a **documented candidate requiring a separate meter-side
  transport and operator review**; v0.6.0 implements passive receive-only parsing
  and offline replay, but the physical meter-side capture remains unauthorized
  and blocked by hardware/serial-parameter/ownership prerequisites.
