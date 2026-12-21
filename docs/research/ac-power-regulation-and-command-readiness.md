# AC power regulation, manual V13.2 findings and command-specific physical readiness

Status: 2026-12-17, branch `research/external-energy-management`. This is a
read-only research and preparation-layer update: no physical Modbus write,
gateway allowlist change, Passive/Peak Shaving activation or Labor control was
performed. Existing persisted physical evidence and the deployed restricted
viewer were used. No new physical requests were issued.

## 1. Manufacturer manual V13.2 findings

Inspected: SOFAR HYD 5–20KTL-3PH Installation and User Manual V13.2
(2025-07-31). Cross-checked against the 2021-10-14 protocol PDF, V1.22 workbook
definitions, V1.41 (2025-08) and V1.43 (2026-07) protocol sections, and
`sofar-modbus` v0.34.0.

* **§5.11 Feed-in limit (printed p. 81):** requires an external meter/CT.
  **Feed-in limit** limits the sum of the feeding-in phases and disregards
  phases drawing power from the grid; **3-phase limit** limits the sum of
  feed-in power of all three phases (balancing-meter mode) and requires correct
  L1/L2/L3 CT assignment. Meter communication loss limits output to the set
  limit.
* **§7.3.1 Self-use (pp. 92–93):** if PV ≈ load (ΔP < 100 W) the battery does
  not charge/discharge; otherwise surplus PV charges the battery, then exports;
  deficit discharges the battery, then imports. Except forced charging,
  self-use battery charging is PV-based. The 100 W ΔP rule is a battery
  control deadband, **not** an export-control deadband; no Modbus register for
  configuring it was found in 2021/V1.22/V1.41/V1.43.
* **§7.3.4 Passive Mode (p. 95):** external controller via Modbus RTU; the
  manual defers the protocol definition to SOFAR and does not state whether
  Unbalanced Support or self-use per-phase logic is retained in Passive Mode.
* **§7.3.5 Peak Shaving (pp. 95–96):** autonomous alternative that supplies
  load from the grid first; when purchase exceeds the configured maximum, the
  battery starts discharging to stabilise grid power at the set value.
* **§7.4.3 Advanced Settings (pp. 99–106):** item 3 Set Feed-in Limit
  (Disable / Three phase limit / Feed-in Limit, power in kW); item 11 Unbalanced
  Support (default disabled; with supplied three-phase smart meter and correct
  phase wiring, per-phase output current responds independently; setting only
  allowed if parallel is disabled); item 12 PCC Purchase Control (enable +
  maximum total purchase power; load priority remains above purchase limit);
  item 13 PCC Power Bias (±300 W PCC acquisition correction; example −100 W
  bias to make 100 W export read as 0 W — a calibration function, not an
  operating mode).
* **§3.5.7 Unbalanced load (pp. 18–19) / §7.4.3 item 11:** documents per-phase
  current compensation for unbalanced local loads/EPS or zero-export support,
  not a signed per-phase active-power target API.

## 2. Targeted register definitions and actual ARI / Labor readbacks

No new allowlist deployment was made. Values below are the latest successful
persisted physical FC03 readbacks; timestamps are retained in the viewer state
and database. `0x1060`, `0x1069–0x106B` were acquired earlier under the
explicitly reviewed bounded research exceptions; their capability masks still
declare them unsupported, which is preserved as a restriction rather than
overridden.

| Parameter | Register / width | Type, scale, range / enum | Mask support | Firmware / access evidence | Actual ARI | Actual Labor |
|---|---|---|---|---|---|---|
| Feed-in limitation enable + regulation method | `0x1023/1` | U16 mode; 2021: 0 disabled, 1 default anti-backflow, 2 average; V1.22 adds 3 phase-power; V1.41/V1.43: 0 disabled, 1 default, 2 total-power, 3 phase-power. Manual labels Disable / Three-phase / Feed-in Limit lack an explicit enum map. | `config_basic_mask` supported both | RW documented; read-verified both 2026-12-14; V120005/01.36 write mapping unverified | raw `[0]` = disabled (0) | raw `[0]` = disabled (0) |
| Feed-in power limit | `0x1024/1` | 2021/V1.22 U16 ×100 W [0,65535]; V1.41/V1.43 I16 ×0.1 kW [-32768,32767]; sofar-modbus says `0x1023`/`0x1024` written together | supported both | RW documented; read-verified both 2026-12-14; signedness/grouping/write applicability unverified | raw `[0]` = 0 W | raw `[0]` = 0 W |
| Unbalanced Support | `0x1038/1` | U16, 0 disabled / 1 enabled | supported both | RW documented; raw read 1 both 2026-12-14; effective per-phase behavior, app FAIL cause and Passive interaction unverified | raw `[1]` = enabled | raw `[1]` = enabled |
| Parallel Control (prerequisite) | `0x1035/1` | U16, 0 disabled / 1 AC parallel / 2 AC+BAT parallel | supported both | read 0 both 2026-12-14, resolving the manual's parallel-disabled prerequisite for Unbalanced Support | raw `[0]` = disabled | raw `[0]` = disabled |
| PCC Purchase Control enable | `0x106A/1` | U16, 0 disabled / 1 enabled; total-power scope | **unsupported by `config_battery_mask`** | V1.22 `PCCInputPowerControl`; V1.41/V1.43 `Grid import enable`; bounded research FC03 read returned 0 both 2026-12-14; write applicability unverified | raw `[0]` = disabled (research read) | raw `[0]` = disabled (research read) |
| PCC Purchase Power / grid import limit | `0x106B/1` | U16 ×100 W / 0.1 kW [0,65535] → 0…6553.5 kW | unsupported by `config_battery_mask` | V1.22 `PCCInputLimitPower`; V1.41/V1.43 `Grid import power limit`; research read returned 0 both; write applicability unverified | raw `[0]` = 0 W | raw `[0]` = 0 W |
| PCC Power Bias (calibration) | `0x1069/1` | I16 ×1 W [-300,300]; V1.22 only, absent from V1.41/V1.43 tables | unsupported by `config_battery_mask` | V1.22 `PCCPowerDeviation`; manual item 13 calibration; research read returned 0 both; kept strictly read-only | raw `[0]` = 0 W | raw `[0]` = 0 W |
| Peak Shaving operating mode | `0x1110/1` = 4 | U16 mode; 4 = Peak Shaving | `remote_control_mask` supports `0x1110` both | read-verified 0 self-use both 2026-12-17; mode 4 write/behavior unverified | raw `[0]` = 0 self-use (current) | raw `[0]` = 0 self-use (current) |
| Peak Shaving max grid import power | `0x1130/2` | V1.41/V1.43 U32 ×1 W [100,65535]; 2021 names it `Peak_Shaving_Discharge_Threshold` but describes max power allowed to buy from grid | supported both | no persisted physical readback acquired; not in current gateway allowlist; 2021 name/description conflict; V120005 applicability unverified | not acquired | not acquired |
| Peak Shaving max grid export power | `0x1132/2` | V1.41/V1.43 U32 ×1 W [100,65535]; 2021 names it `Peak_Shaving_Charge_Threshold` but describes max power allowed to sell to grid | supported both | no persisted physical readback acquired; 2021 name/description conflict | not acquired | not acquired |
| Peak Shaving grid charge control enable | `0x1134/1` | V1.41/V1.43 U16 0 disabled / 1 enabled; absent in 2021 | **unsupported both** | mask never allowed request; no actual readback | not acquired | not acquired |
| Peak Shaving backup SOC limit | `0x1135/1` | V1.41/V1.43 U16 [20,100] %; absent in 2021 | **unsupported both** | mask never allowed request; no actual readback | not acquired | not acquired |
| Self-use power-difference deadband | no documented register | firmware behavior ΔP < 100 W | n/a | manual V13.2 §7.3.1 only; no 2021/V1.22/V1.41/V1.43 register | not readable / not configurable | not readable / not configurable |
| PCC sample source / CT ratio (context) | `0x1060/1`, `0x1062/1` | 0 not used, 1 power meter, 2 CT, 3 ARPC, 4 collector; CT ratio 40 both | masks declare `0x1060` unsupported; `0x1062` supported | `0x1060` research read 2026-12-14; `0x1062` read 2026-12-17; correction: `V112351` leaves `0x1060` response word unpopulated | `0x1060=[1]` meter, CT ratio 40 | `0x1060=[0]` unpopulated response word, CT ratio 40; raw zero does **not** establish meter disabled/unselected |

ARI and Labor therefore share `0x1023=0`, `0x1024=0`, `0x1038=1`,
`0x1035=0`, `0x1069–0x106B=0` and current mode `0x1110=0`; firmware/protocol
and battery/BMS state differ. ARI reads `0x1060=[1]` (meter mode); Labor's
`0x1060` response word is unpopulated on `V112351`, so raw zero is not a
confirmed configuration difference. A future refresh of `0x1130–0x1135` would
require explicit allowlist/mask-exception authorization (and
`0x1134/0x1135` remain mask-unsupported on both).

## 3. Interactive panel extension

The existing restricted **Inverter Control** panel shows the seven highest-
priority remote power-scheduling registers `0x1105–0x110B` as read-only
evidence with persisted ARI/Labor readbacks, revision conflicts (`0x1106`
range, `0x110A` percent vs `Pn/min`), mask evidence, grouping notes and
restoration cautions. The contiguous five-word `0x1105/5` block (flags,
export/import limits, reactive-Q and PF targets) is now additionally prepared
for separately authorized restricted commissioning in the existing Advanced
section through the same propose/review/apply/restore flow; `0x110A/0x110B`
remain read-only/out of scope. No physical write is authorized or sent by this
preparation change; see
[remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md).

The compact **AC Power Regulation** section shows every setting above with:

* separate actual ARI and Labor raw/decoded readbacks and observation times;
* documented meaning, range, revision conflicts, evidence source, capability
  mask and firmware applicability;
* command availability and specific restriction per setting;
* preparation-only proposal inputs only for mask-supported, readback-verified
  `0x1023`, `0x1024` and `0x1038`; all other AC settings are read-only;
* `PCC Power Bias` is explicitly read-only with a warning that calibration must
  not falsify PCC measurements or bypass export restrictions;
* the existing mode selector now exposes documented `0` Self-use, `3` Passive
  and `4` Peak Shaving (TOU/timed modes are not exposed);
* a **command-specific physical readiness matrix** for operating-mode selection,
  Passive scheduling/watchdog, AC power regulation and configuration
  restoration, with applicable blockers, resolved prerequisites and exact
  missing evidence.

Review candidates now include grouped `0x1023/2` feed-in-limit and `0x1038`
single-word commands, in addition to mode, timeout and six/ten-word Passive
candidates. Restoration preview captures AC-regulation original values with a
separate SHA-256 digest and lists AC restoration candidates; physical execution
remains disabled.

## 4. Command-specific physical readiness matrix

All four categories report `physical_executable=false` and
`physical_transmission=false`; no command bypasses electrical protection,
firmware verification or operator authorization. The prerequisite sets are not
identical:

| Category | Genuinely applicable unresolved requirements | Resolved/known or excluded from this category |
|---|---|---|
| Operating-mode selection (`0x1110/1`) | 0x1110 FC06/FC16, activation-precedence/reset semantics and Peak Shaving/Passive behavior; electrical fault/BMS/measurement safety; single-owner gateway/credential + ownership handover; ARI-only operator authorization; restoration plan; Emonio validation for experiment acceptance | 0x1187 six/ten-word write-width issue does **not** apply to single-register mode selection; documented modes 0/3/4 and current 0 self-use are read-verified; watchdog is conditional only when entering Passive/configuring timeout |
| Passive scheduling + watchdog (`0x1184/2`, `0x1187/6` or `/10`, `0x118D/2`, `0x118F/2`) | V120005/01.36 write width/FC16 grouping/order (both candidates unverified); timeout-action 1 conflict + watchdog/fallback physics; 0x118D/0x118F sign/scope conflict; Passive retention of Unbalanced Support; endurance; electrical/gateway/ownership/authorization/restoration; Emonio validation | `remote3` mask supports addresses and persisted physical readbacks exist for both widths; candidate encodings round-trip; no width is assumed |
| AC power regulation (`0x1023`, `0x1024`, `0x1038`; read-only `0x1069–0x106B`, `0x1130–0x1135`) | 0x1023 mode-to-label/revision mapping; 0x1024 U16-vs-I16 range and 0x1023/2 grouping; Unbalanced Support effective per-phase current vs active-power behavior, phase/CT correlation and mode interactions; 0x106A/B mask/write applicability; Peak Shaving parameter definitions/readback; electrical/gateway/ownership/authorization/restoration; Emonio validation | `0x1023/2`, `0x1024/1`, `0x1038/1` are mask-supported with actual readbacks; Parallel Control `0x1035=0` resolves the manual prerequisite on both devices; ARI `0x1060=1` and CT ratio 40 are known configuration values; PCC Power Bias remains read-only; peak-shaving params are not exposed as controls |
| Configuration restoration | Physical verification of restoration order/partial-write handling/readback; V120005/01.36 write width/grouping; timeout/fallback semantics; AC-setting semantics for AC restore candidates; electrical/gateway/ownership/authorization | Session captures persisted original values/raw words and SHA-256 digest; deterministic plan preview exists; restoration does **not** require completion of the independent Emonio experimental sign/phase validation, although electrical protection and independent shutdown remain required |

The six/ten-word Passive block, timeout-action conflict and feed-in semantics
are therefore no longer presented as identical prerequisites for a single
`0x1110` mode write or a `0x1038`/`0x1023` AC setting. Conversely, every
physical command still lacks the deployed write-capable path, operator
authorization and unresolved electrical safety evidence.

## 5. Research assessment for the delta-capacitor objective

The delta capacitors remain permanently connected; Labor remains an
autonomous reference and is never controlled. The objective is absorption of
negative-phase active power into the ARI battery without increasing grid-
supplied active energy. Acceptance still requires measured PCC phases/total,
experimental load/DC input, inverter AC phases/total, PV and DC-battery power,
with grid import ruled out as the charging source.

**A. Self-use with exporting-phase-only feed-in regulation (approach A).**
*Documented:* manual §5.11 says Feed-in Limit constrains the sum of feeding-in
phases while disregarding phases importing power; 3-phase limit constrains the
total of all phases. *Hypothesis:* the exporting-phase-only mode could prevent
the positive/exporting phase from pushing power to the grid while leaving room
for the negative-phase converter current to be absorbed through the DC bus,
with Unbalanced Support (`0x1038=1`) and the ARI meter source active.
*Limitations:* feed-in limitation is an export **ceiling/curtailment** loop, not
a battery-charging command; it may reduce inverter output rather than increase
battery charging; the manual label-to-`0x1023` enum mapping and V120005
behavior are unverified. Needs physical A/B comparison against current
disabled baseline.

**B. Self-use with documented PCC Purchase Control (approach B).**
*Documented:* manual §7.4.3 item 12 caps total power purchased from the PCC;
load supply keeps priority when load exceeds the cap. V1.22/V1.41/V1.43 expose
enable + total purchase limit only. *Hypothesis:* a tight total-purchase cap
could bias the inverter away from importing while per-phase compensation
continues. *Limitations:* total-power (not per-phase) control; cannot directly
target negative L2 power or force charging; 0x106A/0x106B are mask-declared
unsupported on both devices and only a research read returned `[0,0]`. Lower
priority than the per-phase/export mechanisms until mask/write and physical
behavior are established.

**C. Passive Mode with external aggregate power scheduling (approach C).**
*Documented:* Passive mode accepts aggregate `Gdes`, `Blo`, `Bup` (and
conflicting `0x118D/0x118F` bounds) from an external controller via Modbus RTU;
current ARI/Labor values are zero/zero/zero and 0x118D/0x118F are zero.
*Hypothesis:* with `Gdes` near zero and battery bounds allowing charging
(positive `Bup`/bounds), a retained internal Unbalanced Support loop might route
negative-phase power into the battery. *Limitations:* no per-phase setpoint
exists; static bounds do not track measured available negative-phase power;
Passive retention of Unbalanced Support is not documented; timeout/fallback and
six/ten-word write width are unresolved; requires an external measurement loop
(not implemented/authorized) and would risk losing per-phase compensation.

**D. Peak Shaving with its alternative autonomous regulation algorithm
(approach D).** *Documented:* Peak Shaving prioritises grid supply to load and
starts battery discharge when grid purchase exceeds the configured maximum;
parameters are `0x1130/2` max grid import, `0x1132/2` max grid export,
`0x1134/1` grid charge enable and `0x1135/1` backup SOC. *Hypothesis:* the
autonomous import/export thresholds might interact with phase asymmetry and
cause additional battery activity. *Limitations:* algorithm is aimed at
demand/weak-grid peak shaving, not absorption of negative active power; it can
discharge the battery rather than charge it; `0x1130/0x1132` actual values are
unavailable, `0x1134/0x1135` are mask-unsupported, and 2021 names conflict
with V1.41/V1.43 descriptions. Low confidence for the primary objective.

### Ranked settings to investigate (preparation order)

1. **Self-use baseline with unchanged settings and independent Emonio
   validation** — establish matched ARI negative-phase balance and Labor
   reference under controlled converter excitation before changing anything.
2. **Approach A: Self-use + `0x1023/0x1024` Feed-in Limit (exporting-phase or
   total-power mode selected only after manufacturer enum confirmation)** — most
   directly tied to the documented feeding-phase distinction; test with a
   bounded feed-in ceiling and Unbalanced Support left enabled; compare phase
   PCC/inverter/DC battery balance.
3. **Approach D: `0x1110=4` Peak Shaving with bounded `0x1130/0x1132`** — only
   after reading parameters with explicit authorization and confirming the
   import/export interpretation; single-word mode selection has narrower write-
   width prerequisites, but autonomous discharge behavior makes it less likely
   to achieve battery absorption.
4. **Approach C: Passive with `Gdes≈0` and measured dynamic battery bounds** —
   aggregate-only and retention of per-phase regulation unproven; requires
   external measurement/control loop and watchdog validation.
5. **Approach B: PCC Purchase Control `0x106A/0x106B`** — lowest priority for
   this objective because it is total-power only and mask-unsupported; PCC
   Power Bias `0x1069` is **not** an experiment candidate (read-only calibration
   must not falsify PCC measurements or bypass export limits).

## 6. Exact operator actions still required for physical commissioning

1. **Explicitly authorize any new read-only allowlist deployment** if fresh
   ARI/Labor readbacks of `0x1130/2` and `0x1132/2` are wanted (currently not
   acquired; `0x1134/0x1135` are mask-unsupported and would need a separately
   reviewed exception). No allowlist or gateway change was made here.
2. **Obtain manufacturer confirmation for V120005/01.36**: `0x1023` mode enum
   and manual label mapping; `0x1024` signed/unsigned range and `0x1023/2`
   atomic grouping; `0x1110` single-word write function code/activation order;
   `0x1187/6` vs `/10`, timeout action 1 and watchdog fallback; `0x118D/F`;
   Unbalanced Support interaction with Self-use/Passive/Peak Shaving and the
   meter phase/CT mapping; `0x106A/106B` mask contradiction; `0x1130–0x1135`
   definitions.
3. **Complete independent Emonio P3 PCC sign/phase/CT validation** and establish
   measured experimental load/DC input boundary; define the ARI-only power
   envelope, trip limits and independent electrical shutdown procedure.
4. **Grant a short-lived device-bound operator authorization/grant** for the
   first bounded experiment; each inverter requires its own explicit
   commissioning/authorization under the 2026-12-21 equal-access contract (the
   earlier Labor prohibition is superseded); keep delta capacitors connected.
5. **Deploy and independently review the guarded single-owner physical command
   path** (write-capable gateway endpoint/credential and coordinator handover;
   no second Modbus master). Enable command categories incrementally; retain
   interlocks/fail-closed behavior.
6. **Execute one authorized reversible parameter change through the viewer**,
   verify FC03 readback and audit chain, capture independently measured
   electrical balance, then restore original configuration and verify
   restoration. Until steps 1–5 are complete, all physical controls remain
   restricted to preparation/review and nothing can physically execute.

## 7. Mechanism selection after compact authorization review (2026-12-18)

No write-side Time-of-Use, timed-operation or Peak Shaving mechanism has
adequate evidence for implementation in this increment; none was added to the
mode selector, authorization scopes, command catalogue or gateway rules:

* **Time-of-use (`0x1110=1`)** — manual V13.2 §7.3.2 documents rule behavior
  (enable, time window, SOC, charge power, date range and weekday mask) but
  not the Modbus rule encoding. Selector `0x1111` and rule blocks
  `0x1113–0x112F` remain unacquired; mode/rule/restore semantics unresolved.
* **Timed (`0x1110=2`)** — manual V13.2 §7.3.3 documents up to four daily
  rules and that self-use is not restored automatically; `0x1112` bitmask is
  read-verified `[0]` on both devices, but selector/rule blocks remain
  unacquired. This increment adds only the safe read-only status display
  `timed_control_enable` (0x1112/1) to AC power regulation evidence and mode
  matrix evidence gaps; no write is exposed.
* **Peak Shaving (`0x1110=4`)** — manual V13.2 §7.3.5 and V1.41/V1.43 document
  import/export thresholds and grid charge/backup SOC, but `0x1130/2` and
  `0x1132/2` have no persisted readback and conflict with 2021 names, while
  `0x1134/1` and `0x1135/1` remain mask-unsupported on both devices. No
  parameter acquisition, gateway allowlist change or write route was added.

The compact Session authorization dialog now shows standard included controls
by name and presents supported optional permissions as unchecked checkboxes
(`Extended Passive schedule`, `Feed-in limitation`, `Remote start/stop`);
register addresses, exact scopes, protocol/contract notes and unresolved
blockers live under **Technical authorization details**. Authorization payload
fields, capability gating, restoration scopes and explicit confirmations are
unchanged.

## 8. Bounded read-only acquisition plan for TOU, timed and Peak Shaving (2026-12-18)

**Status update: owner approved and deployed the five FC03 read intervals on
2026-12-18 (40 read intervals, 6 unchanged command write rules), and the
mask-first single snapshot completed successfully on ARI and Labor.**
Consolidated address-by-address results, candidate packed-byte interpretations,
candidate11 infrequent diagnostics plan and Rene's no-change LCD/app
verification checklist are in
[TOU/timed/Peak Shaving read-only diagnostics](tou-timed-peak-readonly-diagnostics.md).
The remainder of this section preserves the pre-acquisition approval plan.

**Original pre-approval status: prepared for owner approval; no read interval
or physical request was added by this plan.** Existing deployed gateway read
permissions did **not** cover the missing blocks. Authenticated status and
config inspection on 2026-12-18 confirmed 35 read intervals and 6 unchanged
write rules; the only existing remote-control intervals are `0x1100/4`,
`0x1110/1`, `0x1104/1`, `0x1180/4` and `0x1187/10`. None of `0x1111`,
`0x1112`, `0x1113–0x112F` or `0x1130–0x1135` was allowlisted before approval.

### Mask-first classification

`remote1_mask` (`0x1100/4`) is documented and read-verified on both local
devices as raw `[15, 65535, 65535, 4095]` = `0x000FFFFFFFFF0FFF` with valid
self-bits, supporting offsets `0–11` and `16–51` (`0x1100–0x110B`,
`0x1110–0x1133`). The acquisition plan must re-read the mask first and skip any
block whose complete range is not declared supported; a mask bit is a
read-request gate, not semantic or write validation.

| Proposed block | Documented purpose | Registry/mask evidence | Decision |
|---|---|---|---|
| `0x1100/4` | Remote1 capability mask | Documented; read-verified both; valid self-bits | Read first in every snapshot; never follow up if invalid |
| `0x1110/1` | Energy-storage mode | Documented; mask-supported; already read `[0]` both | Existing evidence only; no new interval |
| `0x1111/1` | TOU/timed rule selector | Documented; mask-supported (offset 17); value unverified | Request read-only FC03 only; never write selector |
| `0x1112/1` | Timed charge/discharge enable bitmask (`0` off, bit0 charge, bit1 discharge, `3` both) | Documented; mask-supported (offset 18); historically read `[0]` both but not in current gateway allowlist | Request fresh read-only FC03 |
| `0x1113–0x111F` (`13` words) | Timed/TOU rule fields | Documented in V1.22/2021; mask-supported (offsets 19–31); values unverified | Request one bounded FC03 block |
| `0x1120–0x112F` (`16` words) | TOU/self-consumption/Peak-Shaving rule block (rule enable/mode/grid-charge/SOC/power/active-write fields per V1.22/2021) | Documented; mask-supported (offsets 32–47); values unverified | Request one bounded FC03 block; `0x112F` is read-only evidence only, never written |
| `0x1130–0x1133` (`4` words) | Peak Shaving max grid import `0x1130/2` and max grid export `0x1132/2` (V1.41/V1.43 U32 W; 2021 names/directions conflict) | Mask-supported (offsets 48–51); values unverified/unacquired | Request one bounded FC03 block; keep 2021/V1.41 name/semantic conflict preserved |
| `0x1134/1` | Peak Shaving grid-charge enable (V1.41/V1.43 only) | Mask **unsupported** (offset 52 clear) on both local devices | Do not request; remains unsupported/unverified |
| `0x1135/1` | Peak Shaving backup SOC limit (V1.41/V1.43 only) | Mask **unsupported** (offset 53 clear) on both local devices | Do not request; remains unsupported/unverified |
| `0x1136–0x113F` | No established definitions; mask offsets clear | Unsupported/undocumented | Do not request |

### Exact proposed gateway read-only change for approval

If the owner approves fresh acquisition, add only these five FC03 read intervals
to `~/.config/ari-sofar-gateway/gateway.toml` for channel `inverter_1`;
existing 35 intervals, serial parameters, authentication, tunnel and all 6
command write rules remain unchanged:

```toml
# Proposed TOU/timed/Peak Shaving read-only acquisition intervals.
[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1111
quantity = 1

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1112
quantity = 1

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1113
quantity = 13

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1120
quantity = 16

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1130
quantity = 4
```

Resulting expected state after separate approved deployment: **40 read
intervals, 6 unchanged command write rules**. No `[[command.rules]]`, write
permission, selector write or mode write is proposed.

### Bounded execution sequence after approval

1. Confirm no active control session, no unresolved restoration, gateway
   healthy and existing baseline acquisition online; preserve a gateway config
   backup and rollback path for the approved read-only deployment.
2. Read `0x1100/4` first per device/snapshot and evaluate self-bits plus every
   target bit. If the mask is missing/invalid or a target block is unsupported,
   record that separately and do not request the affected block.
3. Issue one bounded snapshot only (no continuous polling, scanning or retry
   loop): at most the five follow-up FC03 blocks above (35 target words),
   sequential through the existing single-owner read path and 20 ms RS485 gap;
   persist raw words before decode. No writes of any kind.
4. Decode only with cited V1.22/2021/V1.41/V1.43 definitions, preserving
   `documented_unverified` and unresolved direction/selector/active-write
   semantics rather than promoting values to validated controls.
5. Apply the same mask-first rule to Labor over its existing read path if that
   path can issue bounded FC03 blocks without a new interface or serial port;
   otherwise record `not_acquired`/unverified. In the 2026-12-21 equal-access
   correction Labor control is independently operator-configurable with
   firmware-specific supported command profiles and its own guarded remote-RTU
   gateway/authorization; this earlier research-only restriction is superseded.
   No physical command is transmitted without the existing full protections.
