# Time-of-Use, timed-operation and Peak Shaving read-only diagnostics

Status: 2026-12-18, branch `research/external-energy-management`. This document
consolidates the owner-authorized single-snapshot read-only acquisition after
the five FC03 gateway intervals were added (40 read intervals, 6 unchanged
command write rules). **No physical write, mode change, selector write,
gateway write permission or Labor configuration change was performed.**

Private raw evidence (ignored by Git, not committed):

- `.private-evidence/tou-timed-peak-20261218/ari-labor-snapshot.sqlite`
  - ARI snapshot `cc58b26c-6c70-43d4-9545-84ed9684c99a`
  - Labor snapshot `5eeed483-e889-413d-9f01-033cc33022a5`
  - 12 raw blocks (`outcome=success` for all), 12 value rows; integrity/FK OK
- `.private-evidence/tou-timed-peak-20261218/ari-labor-snapshot-ledger.json`
  - Full raw words/hex, masks, request/response timestamps and latencies

## 1. Mask and requested blocks

Both devices returned `remote_control_mask` (`0x1100/4`) raw
`[0x000F, 0xFFFF, 0xFFFF, 0x0FFF]` = `0x000FFFFFFFFF0FFF` with valid self-bits,
supporting offsets `0–11` and `16–51` (`0x1100–0x110B`, `0x1110–0x1133`).
Follow-up requests were issued only for mask-supported ranges:

- `0x1111/1`, `0x1112/1`, `0x1113/13`, `0x1120/16`, `0x1130/4`

`0x1134/1` (grid-charge enable) and `0x1135/1` (backup SOC) are mask-unsupported
(offsets 52/53 clear) on both devices and were **not requested**. `0x1136–0x113F`
are likewise not requested/undocumented.

## 2. Address-by-address acquired values

The arrays below preserve start-address plus zero-based index; this corrects
indexing ambiguities in earlier shorthand notes where a single word such as
`0x1118` or `0x1126` was named without its two-word pair.

### 2.1 Selector and timed enable

| Address | ARI raw | Labor raw | Documented purpose | Interpretation status |
|---|---:|---:|---|---|
| `0x1111/1` | `[0]` (`0x0000`) | `[0]` (`0x0000`) | TOU/timed rule selector | Register documented; selector index/value mapping and write-trigger behavior unverified |
| `0x1112/1` | `[0]` (`0x0000`) | `[0]` (`0x0000`) | `Timing_On_Off_Control` bitmask | Manufacturer-documented bits: bit0 charge enable, bit1 discharge enable; `0` = disabled |

### 2.2 Timed/TOU rule block `0x1113–0x111F` (13 words)

ARI and Labor are identical:

| Address | Raw U16 | Hex | Candidate interpretation (unverified) | Status |
|---:|---:|---:|---|---|
| `0x1113` | 5632 | `0x1600` | `22:00` from packed bytes high=0x16(22), low=0x00(00) | Candidate packed-byte time; role unverified |
| `0x1114` | 1310 | `0x051E` | `05:30` from high=0x05(5), low=0x1E(30) | Candidate packed-byte time; role unverified |
| `0x1115` | 1536 | `0x0600` | `06:00` from high=0x06(6), low=0x00(0) | Candidate packed-byte time; role unverified |
| `0x1116` | 5376 | `0x1500` | `21:00` from high=0x15(21), low=0x00(0) | Candidate packed-byte time; role unverified |
| `0x1117` | 0 | `0x0000` | High word of candidate high-first 2-word pair `0x1117–0x1118` | Pair candidate = `1000`; unit/scale/role unverified |
| `0x1118` | 1000 | `0x03E8` | Low word of pair `0x1117–0x1118` | **Indexing correction:** part of pair, not a standalone 1000 field |
| `0x1119` | 0 | `0x0000` | High word of candidate high-first 2-word pair `0x1119–0x111A` | Pair candidate = `1000`; unit/scale/role unverified |
| `0x111A` | 1000 | `0x03E8` | Low word of pair `0x1119–0x111A` | **Indexing correction:** part of pair, not a standalone 1000 field |
| `0x111B–0x111F` | 0 | `0x0000` | Raw reserved/unresolved words | Mapping/scaling unresolved |

**Candidate interpretation only:** the high-byte/low-byte time pattern
(`22:00`, `05:30`, `06:00`, `21:00`) is consistent across all four words and
both devices, and the two `0x0000/0x03E8` pairs read 1000 when treated as
high-word-first 2-word values. Neither encoding is a manufacturer-verified
field definition in this project's reviewed evidence.

### 2.3 TOU/self-consumption/Peak-Shaving rule block `0x1120–0x112F` (16 words)

**Persisted-ledger reconciliation (Labor):** the Labor block
`tou_peak_rule_block_1120` raw array is
`[0, 0, 0, 0, 0, 0, 0, 0x0100, 0x0100, 0, 0, 0, 0, 0, 0, 0]`. With block start
`0x1120`, array index 7 is address `0x1127` and index 8 is address `0x1128`;
both are `0x0100` (256). There is no shift: `0x1123`, `0x1124`, `0x1125`,
`0x1126` and `0x1129–0x112F` are all zero on Labor. The decoder treats Labor's
zero `0x1123` as an ambiguous zero/unset word (not a `00:00` time) and
`0x1127`/`0x1128 = 0x0100` as an invalid month/day candidate (month 1/day 0).

| Address | ARI raw | ARI hex | Labor raw | Labor hex | Candidate interpretation | Status |
|---:|---:|---:|---:|---:|---|---|
| `0x1120` | 0 | `0x0000` | 0 | `0x0000` | Zero: ambiguous packed `00:00`, disabled or unused | Candidate/ambiguous |
| `0x1121` | 1 | `0x0001` | 0 | `0x0000` | Reviewed map candidate: rule enable (1 vs 0) | Candidate; exact layout/activation unverified |
| `0x1122` | 0 | `0x0000` | 0 | `0x0000` | Zero: ambiguous packed `00:00`, disabled or unused | Candidate/ambiguous |
| `0x1123` | 5947 | `0x173B` | 0 | `0x0000` | ARI candidate packed time `23:59` (high 0x17=23, low 0x3B=59); Labor zero is ambiguous (not a confirmed `00:00`) | Candidate packed-byte time; role unverified |
| `0x1124` | 20 | `0x0014` | 0 | `0x0000` | Reviewed map candidate: target SOC `20 %` ARI; Labor zero/unset | Candidate; scale/placement unverified |
| `0x1125` | 0 | `0x0000` | 0 | `0x0000` | High word of candidate high-first pair `0x1125–0x1126` | **Indexing correction:** U32 candidate starts at 0x1125 |
| `0x1126` | 1000 | `0x03E8` | 0 | `0x0000` | Low word of pair `0x1125–0x1126`; ARI pair = `1000`, Labor pair = `0` | Unit likely W but scale/role unverified |
| `0x1127` | 257 | `0x0101` | 256 | `0x0100` | ARI: packed month/day candidate `01/01` (high=1, low=1). Labor: month=1/day=0 invalid candidate (likely unconfigured/default sentinel) | Candidate date encoding unverified |
| `0x1128` | 3103 | `0x0C1F` | 256 | `0x0100` | ARI: packed month/day candidate `12/31` (high=12, low=31). Labor: invalid day=0 candidate | Candidate date encoding unverified |
| `0x1129` | 127 | `0x007F` | 0 | `0x0000` | Candidate weekday mask: ARI low 7 bits all set (`0x7F`); Labor none | Candidate; bit-to-day order unverified |
| `0x112A` | 0 | `0x0000` | 0 | `0x0000` | Reviewed map candidate: rule mode raw 0 | Enum mapping unresolved |
| `0x112B` | 0 | `0x0000` | 0 | `0x0000` | Reviewed map candidate: grid/force-charge enable bit0 clear | Unverified |
| `0x112C–0x112E` | 0 | `0x0000` | 0 | `0x0000` | Raw unresolved words | Mapping unresolved |
| `0x112F` | 0 | `0x0000` | 0 | `0x0000` | Reviewed note names active-write/status word; reads 0 | Read-only evidence only; **never written** |

**ARI vs Labor difference:** only this block differs. ARI stores nonzero rule
fields (`0x1121=1`, `0x1123=0x173B`, `0x1124=20`, `0x1126=1000`,
`0x1127=0x0101`, `0x1128=0x0C1F`, `0x1129=0x007F`); Labor is all zero except
`0x1127/0x1128=0x0100`. This demonstrates a stored rule/config difference even
though both have selector `0x1111=0` and timed enable `0x1112=0`.

### 2.4 Peak Shaving thresholds `0x1130–0x1133`

| Field | Address | ARI raw | Labor raw | Documented definition | Interpretation |
|---|---|---|---|---|---|
| Max grid import candidate | `0x1130/2` | `[0,0]` | `[0,0]` | V1.41/V1.43 U32 high-word-first, scale 1, W, documented range `[100,65535]` W | Observed `0 W` is below documented active range; disabled/unconfigured or revision conflict unresolved |
| Max grid export candidate | `0x1132/2` | `[0,0]` | `[0,0]` | V1.41/V1.43 U32 high-word-first, scale 1, W, documented range `[100,65535]` W | Observed `0 W` below documented active range; 2021 names `Peak_Shaving_Discharge_Threshold`/`Charge_Threshold` conflict with V1.41/V1.43 direction wording |

`0x1134/1` grid-charge enable and `0x1135/1` backup SOC are documented only in
V1.41/V1.43 and declared **unsupported** by the observed Remote1 mask on both
devices; no request or value was fabricated.

## 3. Diagnostics implementation and acquisition policy

Candidate11 (`registers/sofar_g3_aux_122_candidate11.toml`, version
`0.10.0-candidate11`) adds only read-only definitions for these registers and
the infrequent `tou_timed_peak` diagnostic plan in `diagnostics.py`:

- interval **21,600 s (6 h)**, not part of electrical polling cadence;
- mask `0x1100/4` is read/revalidated first and every target block is gated by
  its bits; only the five already-allowlisted blocks are requested;
- no write method, write rule, selector write or mode command exists;
- raw words persist before decode; the versioned
  `tou-timed-peak-candidates/1` decoder is stored alongside the raw evidence
  and labels candidate encodings as unverified;
- the viewer's **Diagnostics → Faults & status** tab renders a human-readable
  **Time-of-Use, timed operation & Peak Shaving · read-only diagnostics**
  section with per-address candidate decoding and a collapsed raw-register
  evidence table. Unsupported `0x1134/0x1135` are shown as mask-unsupported and
  not requested.
- Enabling candidate11 in a device's private configuration remains a separate
  deployment/config action; this code change does not change production
  config, gateway permissions or operating modes.

## 4. Independent verification checklist for Rene (no configuration changes)

Inspect the inverter local LCD and official application without pressing
Save/Apply/Confirm or changing mode; compare displayed settings to the raw
evidence above:

1. **Operating mode:** confirm both ARI and Labor remain in Self-use; do not
   switch to Timed, Time-of-Use or Peak Shaving.
2. **Timed charge/discharge settings page:** read-only inspect whether any rule
   is enabled, the rule start/end times, charge/discharge power values, target
   SOC and any date/weekday selection. On ARI check whether a stored rule shows
   an enabled flag and values resembling 22:00, 05:30, 06:00, 21:00, 1000 W,
   date range 01/01–12/31 and all weekdays; on Labor expect no active rule or
   default values. Back out without saving.
3. **Time-of-Use / self-consumption rule page:** inspect rule enable/mode,
   time window, target SOC (candidate 20 % on ARI), power (candidate 1000 W on
   ARI), date range (candidate Jan 1–Dec 31) and weekday selection (candidate
   all seven days). Compare with `0x1121`, `0x1123`, `0x1124`, `0x1125–0x1126`,
   `0x1127`, `0x1128`, `0x1129`, `0x112A`, `0x112B`. Back out without saving.
4. **Peak Shaving / grid-limit settings page (if available without enabling):**
   inspect configured max grid import/export, grid-charge enable and backup SOC
   displays. ARI/Labor raw thresholds are `0` and `0x1134/0x1135` are
   mask-unsupported; do not enable Peak Shaving to inspect.
5. **Date/time and weekday display:** note inverter local date/time and weekday
   display format to help confirm or reject the packed-byte time/date/weekday
   candidate interpretation. Timezone is not established by these registers.
6. **No changes:** never save, apply, toggle mode, enable Timed/TOU/Peak Shaving
   or write selectors during inspection. If a screen requires confirmation to
   enter edit mode, cancel/back out without changing values.

## 5. What remains blocked

No new **write** control mechanism is justified by this evidence. TOU/timed
rule field layout/activation/shadow/EEPROM semantics, FC16 grouping/order,
Peak Shaving direction/range conflict, mode transitions and physical
commissioning remain unresolved. Peak Shaving grid-charge/backup SOC remain
mask-unsupported on both devices. Read-only diagnostics, candidate decoding and
LCD/app verification are the only implemented/justified next steps.

## §9.27 static firmware addendum (2026-12-22)

The ARM images implement and consume the **real TOU/timed rule handlers**
separately from the absent Passive scheduler: `0x1111` (start exact, width 1
or 15; four-slot table, NVM `0xD00/0x2D00`; V120 `0x24298`/V112 `0x22C54`)
and `0x1120` (width 1 or 16; separate table; V120 `0x23FC8`/V112 `0x22A2C`),
evaluated by mode 1/2 handlers into the runtime B2 target record. Peak-shaving
`0x1130/4` (V120 `0x23744`/V112 `0x221C4`) and related `0x113A`/`0x1144`/
`0x1146` handlers also statically build/send control frames; physical effect
is unproven. In contrast, the 2021 Passive scheduler addresses
`0x1191–0x11A9` (and `0x11A9` management mode) have **no handler, readback
field or runtime consumer** on V120005 or V112351. No physical writes or
commissioning are authorized by this note.

## §9.28 implementation addendum (2026-12-22)

Peak Shaving mode 4 and the exact atomic `0x1130/4` threshold group are now
implemented in a gated, default-off declarative control path with a compact
neutral Viewer area and offline simulator/virtual-bench tests. Physical
threshold writes remain unavailable: both sites last observed `[0,0,0,0]`, NVM
persists thresholds, mode 0 does not clear them, V120005 rejects `<100 W`, and
2021 vs V1.41/V1.43 names/directions conflict. `0x1134/0x1135` remain
mask-unsupported and unexposed. See
[Peak Shaving 0x1110=4 / 0x1130/4 §9.28](peak-shaving-0x1130-mode4-20261222.md).


## §9.29 LCD editor evidence addendum (2026-12-22)

The operator LCD photograph (`Peak Shaving` / `Priority Buy power  000.1kW`)
and independent V120005/V112351 disassembly confirm the LCD editor init seeds
the second edit-buffer word to 100 W and shows 0.1 kW steps without persisting;
the displayed 0.1 kW therefore differs from stored Modbus `[0,0]` until
confirmation. Confirmation copies both edit values to threshold RAM, persists
them to NVM `0xB30`/`0x2B30` and selects mode 4 via the shared mode dispatcher;
local LCD confirmation is itself a persistent configuration change. The Viewer
Peak Shaving area is now a compact Passive-like table with Technical details
and plain-language status. Physical threshold writes remain disabled pending a
documented operator decision (acceptance of non-exact persistent change or a
manufacturer exact zero/clear procedure), direction/sign resolution and
separate gateway/deployment authorization. See
[Peak Shaving 0x1110=4 / 0x1130/4 §9.29](peak-shaving-0x1130-mode4-20261222.md#8-929-lcd-editor-verification-compact-viewer-table-and-commissioning-decision-2026-12-22).
