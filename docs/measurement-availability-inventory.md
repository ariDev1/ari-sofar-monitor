# Measurement availability inventory (v0.5.0)

Consolidated review of documented definitions, live coverage and research value.
The machine-readable register-level matrix remains
`python scripts/coverage_matrix.py`. “Available” here never means physically
qualified or calculation-eligible by itself.

## 1. Current live electrical measurements

| Area | Definitions | Status | Notes |
|---|---|---|---|
| Inverter AC, PCC block `0x0480/62` | 52 base definitions | Live, read-verified | Signed phase/total P/Q, voltages, currents, reported S, PF candidates; mask contradictions preserved |
| PV input `0x0584/6` | PV1/PV2 voltage/current/power | Live | Input designations, not source identity |
| Battery `0x0604/6` | voltage/current/power/SOC/SOH/temperature | Live | Charge-positive documented; not meter-validated |
| Operating state `0x0404/1` | `inverter_operating_state` | Provisional, read-verified | Code 2 documented grid-connected; other codes numeric; no transition instant inferred |
| Internal DC bus `0x06CC/1` | `dc_bus_voltage` in `sofar_hyd_g3_v05` | Documented candidate, read-verified historically | Capability bit `0x06C0` bit 12; physical semantics provisional; not activated |
| Internal mask `0x06C0/4` | raw capability words | Read-verified | Raw block preserved when acquired; not a normal measurement |

## 2. Documented but unused / research-only candidates

| Candidate | Source / status | Why unused | Research value |
|---|---|---|---|
| `0x06CD` BUS positive, `0x06CE` BUS negative, `0x06CF` LLC bus | 2021 PDF; U16 ×0.1 V | Not defined in a reviewed live catalogue; no read authorization | Could separate bus halves and LLC behavior; high diagnostic value after `0x06CC` validation |
| `0x06ED` rated power | V1.22/2021; U16 ×0.1 kW | Mask-declared unsupported on both devices; not requested | Would replace model-nameplate assumptions if ever supported |
| Battery configuration `0x1048–0x1052` | V1.22/2021; read-verified on both | Configuration contradicts installation; no calculation eligibility | Useful for identifying configuration/installation mismatch, not energy truth |
| BMS masks/identity/pack fields `0x9000–0x9074` | Reviewed auxiliary catalogue; partly read-verified | Cell/pack selectors and further packs require excluded writes; encodings unresolved | Cell imbalance/temperature research only after safe selector review |
| Energy counters `0x0684–0x069B` | V1.22; daily/lifetime read-verified | Semantics, reset timezone and compatibility unverified; counters not continuously refreshed | Cross-check energy integration if identity/timezone resolved |
| `0x04B0–0x04BC` grid/CT words | V1.22/2021 | Mask-unsupported and zero in stored samples; PCC phase voltage unavailable | Meter/CT provenance research, not current AC calculation |
| `0x1060` PCC sample mode, `0x1062` CT ratio | V1.22; read once with authorization | Configuration, not measurement; `0x1060` mask contradiction | Meter/source provenance, not live electrical quantity |
| CHINT DTSU666 meter registers | CHINT ZTY0.464.1002; research catalogue only | Separate meter-side RS485, no documented forwarding | Direct meter comparison if a separately authorized meter-side path is built |
| Internal mask and other auxiliary masks | V1.22/2021; read | Generic capability declarations | Explain unsupported/unknown availability, not physical values |
| Settings/regulation/energy management registers | Reviewed auxiliary catalogue | Configuration; selector/page reads excluded | Firmware/configuration comparison only |

## 3. Availability classification

| Class | Meaning |
|---|---|
| Accessible | The device answered FC03 at the address |
| Declared supported | The response capability mask bit is set |
| Decoded | The stored words decode with the assigned definition |
| Documented | A manufacturer/community source names the quantity |
| Physically validated | An independent same-point reference confirms value/sign/scale |
| Calculation-eligible | The accepted policy permits use in derived/energy calculations |

The internal DC bus is accessible and documented but **not** physically
validated or calculation-eligible. The state code is accessible/provisional and
used only as a same-cycle classification, not as a qualified electrical value.
