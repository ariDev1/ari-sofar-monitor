# Local information coverage and safe acquisition plan

The **complete register-level matrix** is produced from 52 base live
definitions, 53 `sofar_hyd_g3_v05` live definitions (base plus the internal DC
bus), 150 versioned auxiliary definitions (candidate6), 13 documented `0x04B0`
PCC candidates and 32 research-only CHINT DTSU666 meter-side definitions. The
matrix separates documented, defined, scheduled, mask-gated, observed, decoded
and displayed states; a catalogue entry alone is never reported as live
acquisition. The separate research-only BMS candidates and the meter-side
catalogue are kept out of any inverter request list:

```sh
.venv/bin/python scripts/coverage_matrix.py > /tmp/ari-coverage.csv
```

Its columns identify physical meaning, address, word count, type, scale,
unit, source, model/firmware applicability, required 64-bit address mask,
implementation status, physical verification and semantic validation.
Catalogue status is **not** per-device physical read verification; consult
private SQLite evidence before claiming any particular inverter answered.
Meter-side rows carry `not applicable; meter address space` in the mask column
and are never part of an inverter request list. v0.6.0 implements a separate
passive receive-only meter path for those definitions, but no physical meter
capture has been performed and all shipped CHINT observations are synthetic.
CSV rows marked as metadata or diagnostic acquisition are not enabled
unless the device explicitly assigns the reviewed catalogue and, for
diagnostics, the separate opt-in policy is enabled after physical acceptance.

| Region | Present coverage | Missing information / next step |
|---|---|---|
| 0x0040 protocol | Optional general mask and BCD protocol version; unknown firmware applicability | Validate on each device; do not infer transport or logger firmware. |
| 0x0400 identity/status | Optional system mask and identity fields; candidate6 adds the missing `0x0400–0x0403` mask, 30 fault words `0x0405–0x0416`/`0x0432–0x043D`, temperatures, insulation resistance, runtime and inverter clock | Fault map is V1.22 documentation with unverified firmware applicability; bounded v0.6.4 physical acceptance is recorded separately; no fault-free claim. See [diagnostics acquisition](diagnostics-acquisition.md). |
| 0x0480 AC | 62-word live block; 52 live catalogue definitions overall across AC/PV/battery; per-value mask-aware derived quantities; documented `0x04B0–0x04BC` grid/CT words are inside the block | Per-phase Q/PF, PCC Q and reported S are mask-declared unsupported and return `0x0000` on both devices; only device_1 total Q is exposed. `0x04B0–0x04BC` are zero and mask-unsupported, so PCC phase voltage is unavailable. `0x1060` reports inverter sample mode 1 on ARI and 0 on Labor; both installations have an operator-confirmed CHINT DTSU666 meter, and the mode is neither presence nor communication status. No meter manufacturer/model/firmware/address register exists; V1.22 documents only a `MeterCommFault` fault bit and `0x1069` PCC deviation configuration. `0x04BD` is documented total PF but constant and unresolved. See [measurement-source architecture](measurement-source-architecture.md) and the [CHINT communication research](chint-communication-research.md). |
| 0x0500 off-grid | No assigned catalogue or authorized reads | Documented candidate only; deferred in v0.6.4; needs per-device support and review. |
| 0x0580 PV | Live bounded 0x0584–0x0589; original responses preserved | Other PV strings and masks not acquired; deferred in v0.6.4; no unrestricted scan. |
| 0x0600 battery | Live bounded 0x0604–0x0609; block mask `0x0600`, cycle count `0x060A`, battery totals `0x0667–0x0669`, lifetime charge/discharge `0x0696`/`0x069A` read on both devices; candidate6 adds documented pack charge/discharge limits `0x0644`/`0x0645` and BMS protocol `0x1046` | No device-reported nominal kWh, usable energy, chemistry or validated BMS dynamic limits; a 10.24 kWh nominal figure is a **calculated documented candidate**. `0x0667` is retained raw and also has a separate signed candidate layer. Inverter-held configuration (200 Ah / 450 V) contradicts the installation and is not used. See [battery and BMS coverage](battery-bms-coverage.md). |
| 0x06C0/0x06CC internal | Reviewed v05 catalogue adds `0x06CC`; capability-gated optional acquisition is implemented and activated after integrated acceptance; candidate6 prepares `0x06C4–0x06CB` and `0x06CD–0x06D0` diagnostics without duplicating `0x06CC` | Extended internal values remain provisional and not calculation-eligible; see the v0.6.4 physical acceptance record. |
| 0x0680 energy/internal | Energy mask and all twelve documented counters `0x0684–0x069B` are defined in candidate6; the diagnostic plan is opt-in and disabled by default | Device-reported counters remain independent of sample integration; daily reset boundaries, rollover and continuity unresolved; `0x06ED` remains mask-declared unsupported. |
| 0x1000 settings | Versioned auxiliary research catalogues; `0x1060` PCC sample mode and `0x1062` CT ratio read once; candidate6 documents `0x1069` PCC deviation and prepares rate-limited `0x1062` acquisition; `0x1060` remains behind an explicit disabled exception | `0x1060` is inverter configuration, not meter presence or communication; `0x1069` is mask-declared unsupported and not requested; no positive meter identity/status register exists. Meter-side registers are outside the inverter address space; passive capture remains physically unauthorized. |
| 0x1100 power management | Versioned auxiliary research catalogue and reviewed read-only investigation | No setting is written; never read page/schedule selectors. |
| 0x9000 BTS tower | Mask, module string, version, cell type, pack layout, alarm words and online-group bitmap `0x9022` **read on both devices**; served pack `0x9044` and pack block `0x9072–0x9074` read without a selector write; candidate6 defines BMS real-time `0x900E–0x9015`, protection and version `0x9018–0x901B` | Version/cell-type/alarm/protection encodings and BMS current sign unresolved; `0x9022` answered with a clear mask bit. Other packs and cell data need the selector write: excluded. See [battery and BMS coverage](battery-bms-coverage.md) and [diagnostics acquisition](diagnostics-acquisition.md). |

## Battery-specific matrix (partly read-verified in v0.4.0)

The [SOFAR Modbus Protocol - General (2021), pp. 28–29](https://devicelib.my-gekko.com/download_docu.php?id_pk=75&ext=pdf&fname=Sofar%20Solar%20HYD/BTS-5K%2010-10.24%20Registerlist)
documents the 0x9000 U64 mask, 0x9007–0x900A four U16 manufacturer
words, 0x900B U16 BMS version, 0x900C U16 cell type, 0x900D U16 pack
counts (high byte parallel, low byte packs per group) and 0x9016–0x9017 U16
alarm words. A reviewed mask-gated FC03 run read all of them on both devices.
0x900E is documented as *realtime capacity*; firmware-specific scaling is verified from the V120005 vs V112351 ARM response builders (V120005 ×1, V112351 ×0.1), but its physical unit remains **unresolved** (0.1 % vs 0.1 Ah degenerate for the ~100 Ah modules); raw words are preserved and it is displayed with a neutral unresolved/raw unit, never as a percentage;
0x900F–0x9013 describe instantaneous voltage/current/temperature/SOC/SOH. V120005 and V112351 expose the same BMS internal fields with different register scaling: `0x9010` current ×0.1 A (V120005) vs ×0.01 A (V112351), and `0x9011` temperature ×0.1 °C (V120005) vs ×1 °C (V112351); `0x900F` voltage ×0.1 V, `0x9012` SOC ×1 % and `0x9013` SOH ×1 % are unchanged. Current sign/measurement point and the low-side voltage boundary remain unresolved;
not rated capacity. 0x9040 is a separate per-pack mask, but selecting a
pack requires a write to 0x9020; this architecture will not do so.

| Requested parameter | Current classification | Authority / constraint |
|---|---|---|
| Inverter manufacturer/model | Unavailable / requires validation | No confirmed identity register; serial prefix is not a manufacturer/model measurement. |
| Inverter serial, hardware, controller/communication firmware, protocol version, rated AC power | Serial/firmware/protocol read-verified; rated power mask-unsupported | Inverter, masks 0x0040/0x0440/0x06C0; `0x06ED` not implemented on either device (mask skip). |
| Logger serial/firmware | Locally configured only / unavailable | SOLARMAN V5 envelope serial is a transport parameter; inverter communication-chip firmware is **not** logger firmware. |
| Battery presence, chemistry, module type, BMS firmware, tower layout and alarms | Presence observed; module `BTS 5K` and layout `0x0201` read-verified; version/alarm encodings unresolved | BMS 0x9000 mask and 0x9007–0x9017 reads; raw words stored. A supported register does not prove a particular module is installed. |
| Nominal Ah/kWh, usable kWh, remaining kWh, BMS serials, cycle count, limits and permissions | Nominal kWh: **calculated documented candidate** (2 × 5.12 kWh); cycle count read-verified and mirrored by the served pack; inverter-held current/voltage configuration read; usable/remaining energy and BMS dynamic limits unavailable | The configured 200 Ah × 450 V profile contradicts the installation and is not used for energy. Served-pack Ah are read; Labor's remaining > full makes them unresolved. Other packs need a selector write, excluded. |
| Battery voltage/current/power/SOC/SOH/temperature | Already implemented | Inverter live catalogue; evidence remains independently timestamped. |
| Configuration and energy modes | Documented candidate / existing bounded research | 0x1000/0x1100/0x0680 auxiliary catalogues; only reviewed mask-gated reads allowed. |
| Official SOLARMAN application-only attributes | Potentially cloud-derived | Not evidence of any locally reachable Modbus register; no cloud dependency added. |

The [darkrain-nl/sofar-modbus README](https://github.com/darkrain-nl/sofar-modbus)
documents BTS layout at 0x900D and explicitly states per-pack selection
**writes 0x9020**; its `--packs` example is therefore unsafe here. The
[ha-solarman HYD G3 mapping](https://github.com/davidrapan/ha-solarman/blob/main/custom_components/solarman/inverter_definitions/sofar_g3hyd.yaml)
references the V1.22 three-phase workbook, but also contains write examples
not adopted here. Its [wiki](https://github.com/davidrapan/ha-solarman/wiki/Documentation)
is integration guidance, not per-device applicability evidence. The
[archived StephanJoubert integration](https://github.com/StephanJoubert/home_assistant_solarman)
documents local collector access, not an independent battery register
validation. No reference implementation code was copied.

## Prioritized physical validation

The exact addresses, counts, document references and prerequisites are kept in
the [bounded acquisition plan](acquisition-plan.md); the independent electrical
comparison is in the [Emonio validation procedure](emonia-validation.md).

1. With explicit site authorization, validate the *already reviewed* optional
   inverter identity plan for each assigned device; compare raw words, masks
   and decoded meanings with independently recorded nameplate/firmware.
2. Separately review a **read-only** BTS 0x9000 mask request for each physical
   inverter and confirm its target responds without affecting electrical
   polling. Only then authorize individual, mask-supported read candidates;
   preserve per-device catalogue identity and raw responses first.
3. If identity and layout are validated, inspect documented BMS alarms and
   aggregate status, with independent timestamps. Never claim access to packs
   requiring selector writes.
4. Validate any newly proposed nominal-capacity register independently,
   including units, firmware scope and comparison with nameplate. Until then
   capacity stays unavailable or explicitly a local reference.
