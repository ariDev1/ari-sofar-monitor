# Measurement availability inventory

Consolidated review of documented definitions, live coverage and research value.
The machine-readable register-level matrix remains
`python scripts/coverage_matrix.py`. “Available” here never means physically
qualified or calculation-eligible by itself.

## 1. Current live electrical measurements

| Area | Definitions | Status | Notes |
|---|---|---|---|
| Inverter AC, PCC block `0x0480/62` | 52 base definitions | Live, read-verified | Signed phase/total P/Q, voltages, currents, reported S, PF candidates; mask contradictions preserved. Labor phase P is now displayable diagnostically when mask-unsupported, without calculation eligibility. |
| PV input `0x0584/6` | PV1/PV2 voltage/current/power | Live | Input designations, not source identity |
| Battery `0x0604/6` | voltage/current/power/SOC/SOH/temperature | Live | Charge-positive documented; not meter-validated |
| Operating state `0x0404/1` | `inverter_operating_state` | Live, provisional | Code 2 documented grid-connected; other codes numeric; no transition instant inferred |
| Internal DC bus `0x06CC/1` | `dc_bus_voltage` in `sofar_hyd_g3_v05` | **Active**, read-verified | Capability bit `0x06C0` bit 12 set on both installations; adaptive acquisition activated after integrated acceptance; main workspace now shows the latest successful observation independently of the latest electrical cycle; physical semantics still provisional and not calculation-eligible |
| Internal mask `0x06C0/4` | raw capability words | Read-verified | Mask `[0,504,1,65535]` observed on both; raw block preserved; not a normal measurement |
| AC LOAD/EPS `0x0500/4` mask + `0x0504/1`, `0x050C/1`, `0x0514/1`, `0x051C/1` | `load_active_power_total` / `load_active_power_l1` / `load_active_power_l2` / `load_active_power_l3` in `sofar_hyd_g3_v06` | **Active**, mask-gated read-verified | Signed I16 ×0.01 kW (10 W/LSB) consumption-positive / feedback-negative; raw mask/words preserved; unsupported values explicit unavailable; normalized fields `load_active_power_*_w`; physical sign validation provisional |

The v0.5.0 activation corrected the earlier inventory statement that the internal
DC bus was inactive. DC-bus words and provenance are now stored under
`sofar_hyd_g3_v05/0.5.0`.

## 2. CHINT DTSU666 passive meter evidence

The CHINT path is independent of the inverter path and has **no physical
capture yet**. All shipped observations are `synthetic_fixture` evidence.

| Quantity | Documented | In captured traffic | Decodable | Physically validated | Calculation-eligible |
|---|---|---|---|---|---|
| Line voltages Uab/Ubc/Uca | Yes | Synthetic only | Yes, secondary | No | No |
| Phase voltages Ua/Ub/Uc | Yes | Synthetic only | Yes, secondary | No | No |
| Phase currents Ia/Ib/Ic | Yes | Synthetic only | Yes, secondary | No | No |
| Phase/total active power | Yes | Synthetic only | Yes, signed, secondary | No | No |
| Phase/total reactive power | Yes | Synthetic only | Yes, signed, secondary | No | No |
| Reported power factor | Yes | Synthetic only | Yes, documented sign convention | No | No |
| Calculated RMS S/PF/N | No S register documented | Calculated in backend | Yes, S = Urms × Irms from near-time U/I; PF = P/S; N unsigned VA; sqrt(P²+Q²) kept as a separate diagnostic | No | No |
| Frequency | Yes | Synthetic only | Yes | No | No |
| Active/reactive energy counters | Yes | Partial synthetic | Yes, but quadrant/import-export mapping unresolved | No | No |
| Wiring mode, CT/PT ratios | Yes | Synthetic only | Yes | No | Configuration evidence only |
| Apparent power S | No register found | No | Calculated only | No | No |

CHINT values are stored in a separate meter schema v1 database. Raw frames,
decoded secondary values and primary candidates are separate layers. Primary
candidates require observed ratio registers and remain
`candidate_from_observed_ratios_unvalidated`. No CHINT value is substituted for
an inverter PCC value.

## 3. Documented but unused / research-only inverter candidates

| Candidate | Source / status | Why unused | Research value |
|---|---|---|---|
| `0x06CD` BUS positive, `0x06CE` BUS negative, `0x06CF` LLC bus | 2021 PDF; U16 ×0.1 V | Not defined in a reviewed live catalogue; no read authorization | Could separate bus halves and LLC behavior; diagnostic value after `0x06CC` validation |
| `0x06ED` rated power | V1.22/2021; U16 ×0.1 kW | Mask-declared unsupported on both devices; not requested | Would replace model-nameplate assumptions if ever supported |
| Battery configuration `0x1048–0x1052` | V1.22/2021; read-verified on both | Configuration contradicts installation; no calculation eligibility | Useful for identifying configuration/installation mismatch, not energy truth |
| BMS masks/identity/pack fields `0x9000–0x9074` | Reviewed auxiliary catalogue; partly read-verified | Cell/pack selectors and further packs require excluded writes; encodings unresolved | Cell imbalance/temperature research only after safe selector review |
| Energy counters `0x0684–0x069B` | V1.22; daily/lifetime read-verified | Semantics, reset timezone and compatibility unverified; counters not continuously refreshed | Cross-check energy integration if identity/timezone resolved |
| `0x04B0–0x04BC` grid/CT words | V1.22/2021 | Mask-unsupported and zero in stored samples; PCC phase voltage unavailable | Meter/CT provenance research, not current AC calculation |
| `0x1060` PCC sample mode, `0x1062` CT ratio | V1.22; read once with authorization | Configuration, not measurement; `0x1060` mask contradiction | Meter/source provenance, not live electrical quantity |
| CHINT direct meter registers | CHINT ZTY0.464.1002; research catalogue only | Passive path implemented; physical capture blocked by receive-only hardware, authorization and unknown serial parameters | Direct meter comparison after a separately authorized passive capture |
| Internal mask and other auxiliary masks | V1.22/2021; read | Generic capability declarations | Explain unsupported/unknown availability, not physical values |
| Settings/regulation/energy management registers | Reviewed auxiliary catalogue | Configuration; selector/page reads excluded | Firmware/configuration comparison only |

## 3b. Extended diagnostics (opt-in, disabled by default)

| Area | Definitions | Capability evidence | Status |
|---|---|---|---|
| Inverter faults `0x0405–0x0416`, `0x0432–0x043D` | 30 U16 fault words, 480 documented bits | Mask `0x0400` not yet acquired | Opt-in and mask-gated; disabled unless configured; V1.22 firmware applicability unverified |
| Device energy `0x0684–0x069B` | 12 U32 counters | Mask `0x0680` read and supports all words on both current devices | Acquired and activated; quantized 0.01/0.1 kWh; PV increments consistent with integrated PV power within one quantum; scope of load/grid/battery counters unresolved; separate from sample integration |
| Internal diagnostics `0x06C4–0x06CB`, `0x06CD–0x06D0` | 12 internal values | Mask `0x06C0` supports them on both current devices | Opt-in and mask-gated; `0x06CC` remains the existing live value |
| BMS `0x900E–0x9015`, `0x9018–0x901B` | 12 BMS values/protection/version words | Mask `0x9000` supports the addresses | Acquired and activated; firmware-specific scaling verified from V120005/V112351 response builders (capacity Labor ×0.1, current Labor ×0.01 A, temperature Labor ×1 °C; ARI documented scales); `0x900E` physical unit remains unresolved (raw presentation, raw words preserved); BMS current sign/scope unresolved; SOC offset from inverter SOC constant |
| System `0x0417–0x0422`, `0x0426–0x042B`, `0x042C–0x0431` | 22 values (16 supported) | Mask `0x0400` acquired and reviewed | Acquired and activated; `0x0426` observed as local minutes-since-midnight; runtime counters advance with elapsed time; clock timezone unestablished |
| Battery limits/protocol `0x0644`/`0x0645`, `0x1046` | 3 configuration values | Masks `0x0640`/`0x1040` support them | Opt-in and mask-gated; dynamic BMS authority unverified |
| PCC context `0x1062`; `0x1060` conditional | 2 configuration values | `0x1062` supported; `0x1060` mask exception disabled | Opt-in and mask-gated; `0x1069` documented but mask-unsupported and not requested |

No extended diagnostic value is calculation-eligible. The plans are opt-in and
disabled by default; operator configuration decides activation.

## 4. Availability classification

| Class | Meaning |
|---|---|
| Accessible | The device answered FC03 at the address |
| Declared supported | The response capability mask bit is set |
| Decoded | The stored words decode with the assigned definition |
| Documented | A manufacturer/community source names the quantity |
| Physically validated | An independent same-point reference confirms value/sign/scale |
| Calculation-eligible | The accepted policy permits use in derived/energy calculations |

The internal DC bus is accessible, documented and actively acquired but **not**
physically validated or calculation-eligible. The state code is
accessible/provisional and used only as a same-cycle classification, not as a
qualified electrical value. CHINT observations are decodable from synthetic
fixtures only; they are not physically validated or calculation-eligible.


The v0.6.0 activation adds signed AC LOAD/EPS measurements under
`sofar_hyd_g3_v06/0.6.0`, gated by the reviewed `0x0500/4` mask; unsupported
values remain unavailable and the earlier reported system-load register
`0x04AF` remains separately labelled `load_power_w`.
