# ARI / Labor firmware, PCC/EPS and BMS semantics — independent review

Status: 2026-12-19, read-only investigation using existing evidence and local
official archives/manuals; no Modbus write, firmware change, battery setting
change, gateway change, service restart or Labor change was performed. Private
serials/network details are excluded. “Read-verified” means an actual register
word exists; it does not establish physical semantics or causality.

## 1. What is actually different (and what is not)

| Observation | ARI (`inverter_home`) | Labor (`inverter_lab`) | Classification |
|---|---|---|---|
| Firmware / protocol | `V120005` / `01.36` | `V112351` / `01.08` | Confirmed firmware/protocol generation difference |
| `0x1060` PCC sample mode | `[1]` = electricity meter (read 2026-12-12 and re-read 2026-12-14 17:13 UTC) | `[0]` = response word unpopulated on `V112351` (same dates) | **Raw-word observation only for Labor:** `V112351` leaves the response word unpopulated; raw zero does **not** establish that the PCC meter is disabled or unselected. Earlier “not used” interpretation withdrawn. |
| `0x1029` EPS control | `[0]` disabled in persisted 2026-12-14 17:13 UTC read; **LCD 2026-12-19 shows EPS Mode Control Enable** | `[1]` enabled no cold start (2026-12-14 17:13 UTC) | **Stale/conflicting snapshot, not a proven current difference.** No Modbus reread exists after the manual LCD change; operator reports enabled on both |
| `0x1038` Unbalanced Support | `[1]`; LCD 2026-12-19 Enable | `[1]` | Same stored raw value; effective grid-tied behaviour not proven by the value alone |
| `0x2004` country code | `[3328]` = `0x0D00` | same | Same raw country/region; LCD/package evidence maps ARI to **Austria TOR-A cos phi** (13,00) |
| `0x2005` safety profile version | `[1008]` | `[608]` | **Actual profile/package version difference**, not shown to be a register decoding error; exact Labor 608 package absent locally |
| Battery BMS raw `0x900B` | `[10033]` (components `[86,1,0,33]`) | `[10012]` (`[86,1,0,12]`) | **Actual installed BMS firmware difference**; archive binaries corroborate `V010033` vs `V010012` |
| BDU / PCU versions | LCD 2026-12-11: BDU `V010011`, PCU `V010033` (serial withheld) | historical app/LCD: BDU `V010008`/archive `V010009`, PCU archive `V010014`; current installed PCU/BDU not Modbus-read | Actual difference corroborated by LCD/archive evidence, not protocol-register reads |
| BMS alarm `0x9016/2` | `[4096,0]` word-0 bit 12 / combined bit 28 set | `[0,0]` | Actual raw difference; bit 12/28 is firmware-identified as `Battery low-temperature charging indication` (V010033 defaults ≤5 °C / >10.9 °C; V010012 ≤5 °C / >5.9 °C; defaults only, runtime permission/config unverified); other bits unresolved |
| BMS real-time `0x900E/8` | e.g. `[69,537,38,70,69,100,0,0]` | e.g. `[922,525,10,23,93,100,0,0]` | **Firmware-dependent scaling / incorrect cross-version decoding**, not a directly comparable physical temperature/capacity difference |
| Capability masks | AC/basic/battery masks differ (0x0480 bits, 0x1012, 0x060B–0x0611) | — | Partly **model/hardware difference** (10 vs 8 kW, 2 vs 1 battery input on family manual) and partly firmware reporting; not a protocol-version rule |
| Binary feature strings | V120005 contains `Feed-in Priority`, `30 days SOC Calibration`, `E-Saving`, `Sleep`, `PCC Meter Control` | V112351 lacks those strings; contains `EPS Time`/`PCC Limit Scheme Config` etc. | Firmware-dependent feature/UI set difference; not proof of specific register-semantics change |

## 2. `0x1060` PCC sample mode

**Correction (2026-12-21).** Prior firmware analysis established that
`V112351` leaves the `0x1060` response word unpopulated. Raw zero is therefore
not evidence that the PCC meter is disabled, unselected, absent or
non-communicating. Earlier interpretations of Labor `[0]` as `0 not used` are
withdrawn.

**Raw-word evidence.** Both official read events returned stable words:
ARI `[1]`, Labor `[0]`. The 2021 PDF, V1.22 workbook and V1.39 document a
configurable PCC power-acquisition device selector (`0 not used`, `1 meter`,
`2 CT`, `3 ARPC`, `4 collector/logger`; option wording/coverage varies by
version). ARI's LCD additionally reports `Ele meter state: Identified Success`
(2026-12-11 photograph), consistent with meter mode selected and recognized.
For Labor, the zero response word is unpopulated on `V112351`; it is not a
reliable setting value and must not be decoded as proof of disabled/not used.

**Not sufficient to explain control behaviour.** `0x1060` is declared
unsupported in both devices' `config_battery_mask`; that mask contradiction is
preserved. Both sites physically use CHINT DTSU666 meters (operator-confirmed);
Labor's zero/unpopulated response does not contradict the installed meter or
establish a disabled PCC source. Labor PCC registers still return plausible
nonzero phase currents/P, but their actual source and configuration remain
unresolved. No inspected HYD 5-20KTL-3PH manual exposes a local LCD menu for
`0x1060`; the V112351/V120005 ARM binaries both contain PCC-menu strings but
V120005 adds `PCC Meter Control` while V112351 contains
`PCC Limit Scheme Config`.

**Relationship to observed regulation.** The raw response differs (`[1]` on
ARI, unpopulated zero on Labor), but it is not established as a real
Labor-side configuration difference. It is therefore not a proven cause of
PCC/phase regulation behavior; Labor has no matched active-converter excitation
in the retained window, and ARI's phase imbalance/PCC offset exists while its
meter mode is selected. The actual Labor PCC source/control-loop feedback
remains unresolved.

## 3. `0x1029` EPS control

The only persisted `0x1029` reads are from 2026-12-14 17:13 UTC: ARI `[0]`
(disabled under the documented 0=off, 1=on/no-cold-start, 2=on/cold-start
enum) and Labor `[1]` (enabled/no cold start). However, operator LCD
photographs on **2026-12-19** show ARI `EPS Mode Control: Enable` and
`Unbalanced Support: Enable`, while the operator reports EPS enabled on both.
No later Modbus read of `0x1029` exists because the targeted plan ran once.

Therefore the apparent register difference is best classified as **stale
snapshot / manual configuration timeline**, not confirmed current mismatch and
not decoding error. All stored operating states are grid-connected code `2`;
no EPS/off-grid transition was captured. Manual V13.2 links EPS enable to
Unbalanced Support startup, but a persisted-data test around the reported ARI
EPS change found no sustained battery-current/power/energy improvement and no
off-grid state. Actionable: do not use EPS as an explanation for the observed
phase/PCC difference; resolve the current raw value with a single reviewed
read-only read when acquisition ownership permits (no write). Continue keeping
EPS unchanged.

## 4. BMS/BDU/PCU firmware and BMS decoding

**Installed firmware difference is real.** ARI's LCD photographs (2026-12-11)
show BDU firmware `V010011` and PCU firmware `V010033`; its BMS raw `0x900B`
is `10033` with components `[86,1,0,33]`, matching the downloaded 2026
`V120005` package containing BDU `V010011`, BMS `V010033`, PCU `V010033`.
Labor's current BMS raw `10012` and components `[86,1,0,12]` match the older
local historical Labor-era archive BMS binary `V010012`; that archive also
contains PCU `V010014` and BDU `V010009`, and historical Labor app/LCD
screenshots show older `V100013` inverter/communication firmware, protocol
`1.08`, `Tor Erzeuger` safety standard and BDU `V010008`. Current Labor
installed PCU/BDU are not Modbus-read; per-module BMS/PCU identities remain
unavailable without forbidden pack-selector writes. The BMS `10033`↔`V010033`
and `10012`↔`V010012` mapping is strongly corroborated but still an inferred
naming mapping, not an official register encoding table.

**Do not compare decoded BMS real-time capacity/temperature directly across
the two devices.** The catalogue applies the same V1.22 scales to both, but
observed raw relations disagree by firmware:

* ARI `0x900E` word 0 is ~68–69 while BMS SOC word 4 is 69 (≈1:1); Lab word 0
  is ~922–946 while SOC is 93–95 (≈10×). Either remaining capacity in 0.1 Ah
  or a firmware-dependent percentage scale fits; the data cannot break the
  degeneracy.
* ARI word 3 is raw 50/70, consistent with ~5/7 °C at ×0.1 and the inverter
  battery temperature; Labor word 3 is raw 22–23, consistent with ~22–23 °C at
  ×1 and inverter temperature, not 2.2 °C at the catalogue ×0.1 scale.
* BMS current raw/sign is likewise inconsistent with inverter battery current
  (different measurement point/scale/sign); BMS voltage is tens of volts
  (~52.5–53.7 V) while inverter battery voltage is hundreds of volts
  (~400 V), so these are different scopes, not convertible numbers.

This is **incorrect cross-version decoding / unverified scaling**, not proof
that Labor's battery is at 2.3 °C or has 10× capacity. Alarm word-0 bit 12 /
combined U32 bit 28 on ARI is a verified raw difference and is identified by
the completed firmware research as the `Battery low-temperature charging
indication`: firmware-default hysteresis is activation `≤ 5.0 °C` and release
`> 10.9 °C` on V010033 versus `> 5.9 °C` on V010012 (defaults only, not the
actual runtime configuration). Observed charging while set means it is not a
confirmed unconditional charge prohibition, is not proven harmless, and its
runtime charging-permission interaction remains unverified; other alarm bits
remain unresolved.

**Relationship to regulation.** BMS firmware/limits/state genuinely differ
(configured 35/35 A vs 14/14 A; diagnostic pack limit 2.66 A charge on ARI vs
13.33 A; SOC/temperature differ; newer BMS notes add cell-temperature sleep
protection and SOC-jump fix). However, observed ARI charging during the
controlled sequences was ~80–100 W (~0.2 A), far below the 2.66 A pack limit,
with protection words `0/0` and unchanged SOC/temperature; the historical
stateful experiment also showed battery charging tracking `Blo` without a
demonstrated BMS limit. BMS differences are a real operating-state confound,
not an established cause of the phase/PCC regulation difference. Actionable:
keep raw BMS words, label capacity/temperature scales unresolved, never merge
BMS and inverter battery telemetry, and include raw BMS words in any future
matched comparison without changing battery settings/firmware.

## 5. Protocol `01.08` vs `01.36` and safety profile

No complete per-firmware Modbus specification for either `01.08` or `01.36` is
available locally. The 2021 PDF, V1.22 workbook and V1.39 are generic G3
protocol documents; they do not establish a register-meaning revision tied to
`01.08`/`01.36`. For the reviewed focus registers, documented enums decode the
raw words consistently (`0x1060` 0/1; `0x1029` 0/1/2); there is no evidence of
incorrect decoding for those registers.

Available local evidence does establish firmware/package-dependent differences:

* **Safety/country profile is different.** Raw country `0x2004` is `[3328]` =
  `0x0D00` on both (high byte 13, low byte 0), and the official Country Code
  Setting Instruction lists Austria `013-000` Tor Erzeuger. ARI LCD shows
  `Austria TOR-A cos phi`, and ARI `0x2005=[1008]` matches the embedded
  `ESHV_SAFETY.bin` headers in the V120005 package
  (`COUNTRY&Region&Ver:13,00,1008` = Austria TOR-A cos phi and `13,01,1008` =
  TOR-A Q-U). The historical V100013 package embeds safety version `801` with
  Austria `Tor Erzeuger`; the downloaded V112351 Austria package carries
  external safety text `13,00,1051` (not `608`). Labor `0x2005=[608]` is
  therefore an actual older/other safety-profile version whose exact package
  is absent locally. This is a real profile/package difference and a plausible
  firmware/profile-dependent effect on grid-support/reactive behaviour, but
  no measurement here proves it altered the observed active-power/phase loop.
* **Firmware feature set differs.** V120005 release notes add feed-in priority,
  SOC automatic calibration (30-day default), battery temperature protection
  prompts, BDU/BMS/E-Saving fixes and EPS recovery buffer LCD setting.
  Independent read-only string inspection of the ARM binaries agrees:
  `Feed-in Priority`, `30 days SOC Calibration`, `E-Saving`, `Sleep` and
  `PCC Meter Control` occur in V120005 and are absent from V112351; V112351
  has different EPS/PCC/safety menu strings. This proves firmware-dependent
  feature differences, not a specific change to `0x1060`/`0x1029` semantics.
* **Capability masks partly reflect hardware/model.** HYD 5/6/8KTL family
  manuals describe one battery input for 5/6/8K and two inputs for
  10/15/20K; ARI's extra Battery2 mask (`0x060B–0x0611`) and extra input
  channel mask (`0x1012`) align with the 10K model's two-input capability,
  not necessarily protocol decoding differences. The AC mask extra bits and
  BMS/phase-power mask contradictions remain model/firmware-specific and
  must not be generalized into protocol rules.

## 6. Other decoding caveats found in historical LCD evidence

* **PCC Purchase `0x106B`:** LCD 2026-12-11 shows `PCC Buy Control Disable`
  and `PCC Buy Power Control 0003.0 kW`, and `PCC power bias 000W`. The
  bounded `0x1069/3` Modbus read on 2026-12-14 returned raw `[0,0,0]` while
  the capability mask declares `0x1069–0x106B` unsupported. Thus `0x1069=0`
  (bias) and `0x106A=0` (disabled) are corroborated, but **`0x106B` raw zero
  must not be treated as a confirmed 0.0 W setting**; it may be a
  mask-unsupported placeholder or a changed/stale value. Keep it read-only;
  do not write calibration/purchase registers.
* **BMS version format:** raw `10033`/`10012` and component minor word
  `33`/`12` are consistent with archive versions `V010033`/`V010012`; the
  rendered `86.1.0.33` string is a raw component rendering, not a proven
  semantic version format. Preserve raw words and record package mapping as
  inferred.
* **Hardware version `0x044D`:** returns `V001` on both, while historical
  Labor LCD shows `Hardware Version V2.00`; treat `0x044D` naming/encoding as
  unconfirmed rather than proof of board revision.

## 7. Actionable conclusions and priorities (read-only, no downgrade/writes)

1. **`0x1060` correction:** ARI reads `[1]` (meter mode selected, LCD
   meter-identified success). `V112351` on Labor leaves the `0x1060` response
   word unpopulated; raw zero does **not** establish that the PCC meter is
   disabled or unselected. Do not treat Labor `0` as a confirmed configuration
   difference or use it to explain PCC/regulation behavior without independent
   meter/source evidence.
2. **Resolve `0x1029` stale read:** LCD 2026-12-19 shows ARI EPS Enable; no
   post-change Modbus read exists. Obtain a single reviewed read-only `0x1029`
   read when ownership permits; expect it may now be `[1]` like Labor. Do not
   write EPS or use the old `[0]` as a current difference.
3. **Separate BMS firmware from BMS decoded values:** BMS/BDU/PCU firmware
   really differs and must be preserved as a confound; decoded BMS capacity/
   temperature scales are not comparable across firmware. Use raw words only.
4. **Safety profile is a real second firmware/package difference:** ARI
   Austria TOR-A cos phi safety version 1008 vs Labor safety version 608
   (package absent; V112351 archive is 1051). Check whether grid-support
   reactive/grid-code differences affect the same low-PF network before
   attributing everything to PCC mode; no setting changes.
5. **Do not blame protocol `01.08` vs `01.36` for incorrect decoding of
   `0x1029`:** its raw difference is decoded by a documented enum. For
   `0x1060`, Labor `V112351` leaves the response word unpopulated, so raw zero
   is not a decoded “disabled” setting; firmware feature/string and
   safety-package differences are established independently.
6. **Do not rely on `0x106B` zero, decoded BMS capacity/temp, or `0x044D`
   `V001` as literal physical truth.** Preserve raw words and label unresolved
   semantics; no undocumented calibration/purchase/selector writes.
7. **Cheapest discriminating measurements using existing evidence:** passive
   isolated CHINT RS485 capture on both sites (reveals native meter words/
   requests vs SOFAR PCC registers and actual meter use under mode 1 vs 0),
   plus existing read-only firmware/register snapshots and matched active-
   converter data on Labor when available. Controlled setting changes require
   separate authorization and are not part of this investigation. Keep Labor
   unchanged and all current protections intact. The 2026-12-19 correlation
   review, native CHINT register mapping, Viewer decision and synchronized
   capture/comparison design are in
   [PCC sample mode, native CHINT evidence and synchronized ARI/Labor measurement plan](pcc-sample-mode-chint-synchronized-comparison-plan.md).

## 8. Addendum 2026-12-21 — Passive setpoints target the DS controller

The newly traced ARM Passive mode and schedule path refines the KISS review:
`0x1110=3` selects the ARM Passive mode handler, and `0x1187/6` is encoded as
a `B2/00` ARM→DSP frame carrying 20 bytes `[Bup,Blo,Gdes,0,0]` directly to the
**DS** battery-side controller (`0x8b2e2`/`0x8b2a9` parser;
`0x8dae5`/`0x8d716` handler). It does not enter the DM `P2` `absf32` headroom
calculation directly. The V120005 and V112351 DS regulation functions
(`0x8c5e8`/`0x87ba5` vs `0x8dc73`/`0x88507`) differ in schedule branch
gating, ramp/integrator state structure and target calculation; details and
limits are in
[§9.14 of the firmware DC-bus report](ari-labor-internal-power-regulation-dc-bus.md#914-passive-mode-command-path-arm-interpretation-armds-frame-and-ds-battery-regulation-divergence-2026-12-21).
This strengthens the DS battery-controller focus while preserving the
independent energy-balance requirement and all earlier measurement caveats
(`0x1060`, BMS scale, safety profile, source boundaries).

**Updated 2026-12-21 replay limitation.** The extended trace in
[§9.14.6–§9.14.12 of the firmware DC-bus report](ari-labor-internal-power-regulation-dc-bus.md#9146-complete-ds-state-map-initialreset-values-and-cross-references)
adds exact V120/V112 state maps, initialization/reset values, handler flag
semantics, regulation equations, threshold/hysteresis/ramp details, DM→DS
feedback paths and offline December 19 command replay. Each model converges
to a history-independent steady state under constant synthetic inputs/flags
(the two variants still differ internally), so the non-repeatable ARI
setpoint response cannot be attributed solely to exponential state memory;
identifying which internal packet/status flag or feedback input differed
remains unproven and must not be replaced by a Modbus setting hypothesis.

**2026-12-21 CHINT/`3BD`/`3B7@26` follow-up.** The DM CHINT master, `0x4D03`
mode map, DS `3BD` helper sums and V112 residual path are documented in
[§9.15 of the firmware DC-bus report](ari-labor-internal-power-regulation-dc-bus.md#915-dm-mailbox-modes-chint-derived-pcc-feedback-3b726-and-3bd-channel-sums-2026-12-21).
The reported DS `p45A@34/36/38` values are derived from DM `p3B7@2A/2C/2E`
averages that mix CHINT phase-power readings with DM `pf@06/3`, not raw CHINT
registers or pure internal power. V112 `3B7@26` is `3BD@16 − H` (negative
values ×1.065, `F15A` clamp, post-override, `0x5303` sentinel to DM
`p1C@26`), where `3BD@16` is a positive-filtered sum over hidden per-channel
state/substates; V120 writes `0x5303` word `0x14 = 0` and uses a different
`3B7@26`. The extended offline simulation and updated evidence classification
are recorded in §9.15; the independent AC/DC balance remains required.

**2026-12-22 completion correction.** The corrected V112 CHINT/accumulation
mapping and protocol-`0x20` builder resolution are in
[§9.16 of the firmware DC-bus report](ari-labor-internal-power-regulation-dc-bus.md#916-completion-addendum-arm-0x20-protocol-routes-corrected-v112-pcc-mapping-p1c26-low-power-branches-and-preserved-target-replay-2026-12-22).
V112 mode-2 `p45A@34/36/38` uses `p3B7@1E/20/22` averages of
`p3B6@14/16/18` from `p17@24/26/28` (V120 uses `p3B7@2A/2C/2E` from
`p3B6@1A/1C/1E` from `p17@26/28/2A`). DM `pf@06/0C` is the periodically
forwarded, clamped `0x1069` PCC power bias, not a power factor or measured
internal quantity. The DS residual `3B7@26` is V112-specific, maps through
the `0x5303` sentinel to DM `p1C@26`, and only feeds a DM bound reduction;
`p45A` does not feed DS `88507`/`87BA5`. The independent AC/DC balance and
all earlier measurement caveats remain required.
