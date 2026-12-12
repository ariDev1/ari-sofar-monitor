# Local information coverage and safe acquisition plan

The **complete register-level matrix** is produced from all 52 live definitions,
32 versioned auxiliary definitions and 7 *unread* BMS research candidates:

```sh
.venv/bin/python scripts/coverage_matrix.py > /tmp/ari-coverage.csv
```

Its columns identify physical meaning, address, word count, type, scale,
unit, source, model/firmware applicability, required 64-bit address mask,
implementation status, physical verification and semantic validation.
Catalogue status is **not** per-device physical read verification; consult
private SQLite evidence before claiming any particular inverter answered.
CSV rows marked "reviewed optional identity acquisition" are not enabled
unless a device is explicitly assigned the reviewed candidate3 catalogue.

| Region | Present coverage | Missing information / next step |
|---|---|---|
| 0x0040 protocol | Optional general mask and BCD protocol version; unknown firmware applicability | Validate on each device; do not infer transport or logger firmware. |
| 0x0400 identity | Optional system mask, 14-character serial (stored privately), hardware and distinct communication/master/slave firmware | Manufacturer and exact model not established by these registers; do not infer from serial prefixes without independent validation. |
| 0x0480 AC | 62-word live block; 52 live catalogue definitions overall across AC/PV/battery; per-value mask-aware derived quantities | Per-phase Q/PF, PCC Q and reported S are mask-declared unsupported and return `0x0000` on both devices; only device_1 total Q is exposed. See [reactive power investigation](reactive-power-investigation.md). Verify physical sign convention and PCC voltage applicability. |
| 0x0500 off-grid | No assigned catalogue or authorized reads | Documented candidate only; needs per-device support and review. |
| 0x0580 PV | Live bounded 0x0584–0x0589; original responses preserved | Other PV strings and masks not acquired; no unrestricted scan. |
| 0x0600 battery | Live bounded 0x0604–0x0609 (electrical/status readings); a battery is locally observed on both devices by varying voltage, current and SOC | No validated Ah, nominal kWh, usable kWh, remaining energy, limits or chemistry. See [battery and BMS coverage](battery-bms-coverage.md). |
| 0x0680 energy/internal | Versioned auxiliary masks and guarded counters; optional rated-power 0x06ED through 0x06C0 mask | Counters not automatically refreshed; energy origin not independently validated. |
| 0x1000 settings | Versioned auxiliary research catalogue and reviewed read-only investigation | Settings applicability and BMS configuration require further validation. |
| 0x1100 power management | Versioned auxiliary research catalogue and reviewed read-only investigation | No setting is written; never read page/schedule selectors. |
| 0x9000 BTS tower | Seven research candidates in `registers/sofar_bts_9000_research.toml`, **not** physically read | Obtain authorization for controlled read-only 0x9000 mask and per-device applicability; only then review guarded reads of manufacturer, version, pack layout and alarms. Pack-detail access depends on write to selector 0x9020: excluded. |

## Battery-specific candidate matrix (not read authorized)

The [SOFAR Modbus Protocol - General (2021), pp. 28–29](https://devicelib.my-gekko.com/download_docu.php?id_pk=75&ext=pdf&fname=Sofar%20Solar%20HYD/BTS-5K%2010-10.24%20Registerlist)
documents the 0x9000 U64 mask, 0x9007–0x900A four U16 manufacturer
words, 0x900B U16 BMS version, 0x900C U16 cell type, 0x900D U16 pack
counts (high byte parallel, low byte series) and 0x9016–0x9017 U16 alarm
words. Their byte encoding, model/firmware applicability, support bits and
semantic meaning have **not** been physically verified for this installation.
0x900E reports a percent *realtime capacity*, **not** nominal/usable kWh;
0x900F–0x9013 describe instantaneous voltage/current/temperature/SOC/SOH,
not rated capacity. 0x9040 is a separate per-pack mask, but selecting a
pack requires a write to 0x9020; this architecture will not do so.

| Requested parameter | Current classification | Authority / constraint |
|---|---|---|
| Inverter manufacturer/model | Unavailable / requires validation | No confirmed identity register; serial prefix is not a manufacturer/model measurement. |
| Inverter serial, hardware, controller/communication firmware, protocol version, rated AC power | Documented candidate; optional reviewed FC03 identity plan | Inverter, masks 0x0040/0x0440/0x06C0; actual physical status per device in SQLite. |
| Logger serial/firmware | Locally configured only / unavailable | SOLARMAN V5 envelope serial is a transport parameter; inverter communication-chip firmware is **not** logger firmware. |
| Battery presence, chemistry, manufacturer, BMS firmware, tower layout and alarms | Requires further validation | BMS 0x9000 mask and candidates; no physical read authorization yet. A supported register does not prove a battery is installed. |
| Nominal Ah/kWh, usable kWh, remaining kWh, BMS serials, cycle count, charge/discharge limits and permissions | Unavailable / potentially cloud-derived | No independently validated local read definition; do not substitute instant voltage × Ah, percent SOC, or manufacturer marketing figures. |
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
