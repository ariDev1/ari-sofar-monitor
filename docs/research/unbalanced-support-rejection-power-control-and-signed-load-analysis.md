# Unbalanced Support rejection, real-time power-control registers and signed AC LOAD correlation

Status: 2026-12-17, read-only documentation and retained-history analysis. **No
physical Modbus write, retry, allowlist change, service restart, view/bench
redesign, Labor control or capacitor change was performed for this analysis.**
Evidence is the single supervised `0x1038` attempt already recorded in
[load-acquisition-and-unbalanced-support-commissioning](load-acquisition-and-unbalanced-support-commissioning.md),
retained production SQLite observations, local audit/auxiliary evidence and
manufacturer protocol/manual documents. Physical write authorization remains
absent.

## 1. Direct answers

1. **Why did `0x1038: 1 -> 0` return exception `0x04`?** The request was
   protocol-correct (FC16, exact address `0x1038`, length 1, value in range,
   valid CRC, single transmission, descriptor supported, Parallel Control
   `0x1035=0`). Exception `0x04` maps to “slave device failure” (later
   revisions: “slave device failure”; newer exception lists separately define
   `0x06` busy and `0x80` no permission). The device itself rejected the write
   internally; no value changed and no fault words latched. The strongest
   supported conclusion is a **device/firmware-side refusal or configuration
   write/storage failure on ARI `V120005/01.36`**, consistent with the earlier
   operator-reported application FAIL on the same setting. Access-level
   (“Installer”) or operating-state (grid-connected state 2, EPS disabled,
   not standby) restrictions are plausible secondary explanations, but neither
   is documented as a Modbus write prerequisite and neither can be distinguished
   from generic exception `0x04` without vendor information. Incorrect
   address/value/FC/grouping and transport/preflight faults are ruled out.
2. **What are `0x1105–0x110B`?** Documented **end-user real-time AC power
   scheduling controls**, distinct from installer configuration `0x1038`:
   common active/reactive flags, aggregate active output/input percentage
   limits, reactive/PF setpoints, active ramp rate and reactive response time.
   Revisions agree broadly; newer V1.41/V1.43 add bits/fields and rename the
   block “[Power Scheduling]”, with `0x1106` range extended to 0–1100
   (0.1 %) and `0x110A` units shown as `Pn/min`. All seven registers are
   declared supported by Remote1 masks on ARI and Labor and have persisted
   local readbacks: flags `0`, limits `1000` (100.0 %), reactive `0`, PF `100`
   (1.00 p.u.), ramp `100`, response `1` (0.1 s). They are **inactive while
   `0x1105` flags are clear**. Older/V1.17/2023 documents explicitly mark them
   `V`/`RWV`/volatile for frequent real-time writes; V1.41/V1.43 no longer
   repeat the volatile wording. They do **not** provide per-phase active-power
   targets or direct battery charge/discharge authority, and nothing documents
   that enabling them can make the inverter absorb negative per-phase active
   power into the battery. Their plausible effect is limited to aggregate AC
   output/input/reactive/PF limits (and indirect grid-exchange response); that
   could interact with battery/DC power only indirectly and remains unverified.
   A `0x1038` rejection says nothing about whether `0x1105–0x110B` writes would
   be accepted; they are a separate register block, access class and handler.
3. **What did the new signed LOAD measurements show?** In the frozen analysis
   window (`2026-12-17T08:19:24Z–08:56:32Z`, 37 min), `0x0504/050C/0514/051C`
   were **never negative** on either inverter (0 negative total or phase
   samples out of 2199 ARI and 1660 Labor cycles). ARI LOAD total stayed
   160–180 W (L1 50–70 W, L2 0–20 W, L3 100–120 W); Labor LOAD total was mostly
   190–250 W (L1 ~60 W, L2 70/130 W or exceptional positive spikes, L3
   ~60 W). LOAD total was nearly independent of ARI battery/PV/inverter/PCC
   flows; on Labor its variation was dominated by the positive L2 70→130 W
   step, which coincided with **less** battery charging/more discharge, not
   excess charging. Therefore no measured interval supports negative/reverse
   signed LOAD power being absorbed into the battery.
4. **Battery charging exceeding PV input:** ARI had 117/2199 cycles (5.3%) with
   battery charging > PV, in 60 short episodes (longest ~8 s; 117 cycles,
   battery mean 265 W vs PV 197 W, excess mean 68 W, max 290 W). During those
   cycles signed LOAD was unchanged positive (~172 W, all phases positive) and
   inverter AC was positive in 112/117 cycles; PCC showed import in 80/117
   cycles. In 65/117 cycles battery power exceeded PV + measured PCC import.
   These are transient telemetry/power excursions (often alternating with
   discharge spikes in adjacent seconds), not sustained negative-LOAD
   absorption. Labor has PV = 0 in every cycle and battery charging > 0 in
   1250/1660 cycles (75.3%, median +40 W), while signed LOAD stays positive;
   its sustained ~40 W charging with near-zero PCC cannot be attributed to
   negative signed LOAD and remains only partly explained by measured AC
   channels (10 W quantization/sequential reads/low-power offset; no negative
   LOAD sample).

## 2. Investigation A — `0x1038` exception `0x04`

### 2.1 Verified facts from the single attempt

| Item | Evidence |
|---|---|
| Request | `01 10 10 38 00 01 02 00 00 B3 29`; FC16 slave 1, start `0x1038`, quantity 1, data `0x0000`; CRC verified |
| Response | `01 90 04 4D C3`; exception function `0x90`, code `0x04`; CRC verified |
| Outcome | `physical_transmission=true`, `write_acknowledged=false`, `applied=false`, no retry; gateway counters `requests=1, acknowledged=0, failed=1` |
| State before / after | ARI mode `0x1110=0` Self-use, operating state `2` on-grid, fresh `0x1038=[1]`; readback after sequence remained `[1]`; restore returned `ALREADY_ORIGINAL_NO_WRITE` |
| Mask/evidence prerequisites | `config_basic_mask` declares `0x1038` supported; Parallel Control `0x1035=0`; supported fault words zero preflight and still zero in the post-attempt auxiliary snapshot (`08:58Z`, 24 supported words zero); BMS protection raw `[0,0]`; BMS alarm raw `[4096,0]` bit 28 unchanged/unresolved |
| Event record | History event list `0x1480–0x160C` is not acquired/authorized and was not requested; protocol does not document a configuration-write-failure event ID. No new fault event was observed in acquired fault words; exact event-list contents remain unverified. |

### 2.2 Documented write contract and access classification

| Source | `0x1038` contract | Access / grouping / notes |
|---|---|---|
| SOFAR Modbus Protocol General (2020/2021 download) | `UnbalancedSupport_Control`, U16, 0 default disabled / 1 enabled, RW | Basic Configuration area; `Installer` column for surrounding installer settings; no `0x1038` write-length note in this older table |
| 2021-10-14 internal protocol extract | Same 0/1 enum, `UnbalancedSupport_Control`, RW | `Installer`; mask bit listed |
| SOFAR G3 V1.17 (2023-04-27) | Same 0/1 enum, RW; read example at line `0x1038` shows `0x0001` enabled | `Installers`; “fixed first address is 0x1038 and length is 1” |
| SOFAR G3 V1.22 workbook sheet 3 row 590 | Same 0/1 enum, RW | `installer`; “fixed first address 0x1038, length 1” |
| SOFAR Modbus User Guide 7/24/2023 | Write table requires FC16 from 4152/`0x1038`, length 1 | Supports the exact frame format used |
| V1.41 (2025-08) / V1.43 (2026-07) | `Grid unbalance support enable`, U16 0 disabled / 1 enabled, RW | No Installer label in generic table; V1.41/V1.43 exception list adds `0x06` busy and `0x80` no permission; ARI is older protocol 01.36 and returned `0x04` |
| Manual V13.2 §3.5.7/§7.4.3 item 11 | Default disabled; with supplied three-phase smart meter and correct phase wiring, per-phase output current responds independently; setting only allowed if parallel is disabled; EPS interaction described | No Modbus password/unlock sequence. ARI has `0x1035=0` (satisfied) and `0x1029=0` EPS disabled; `0x1038` reads `1` despite EPS disabled |

Important distinction: “Installer” is a manufacturer documentation category,
not a documented Modbus authentication handshake. No inspected protocol
defines an unlock/access-level register or session for `0x1038`. The manual’s
LCD advanced-settings password (`0001`) is a local display mechanism, not a
Modbus command sequence.

### 2.3 Hypothesis assessment

| Hypothesis | Evidence for | Evidence against / limits | Assessment |
|---|---|---|---|
| **Device/firmware write restriction or parameter storage failure on ARI V120005/01.36** | Correct FC16/address/length/value/CRC; generic exception `0x04` means device failure; no change/readback stays 1; fault words stay zero; operator-reported app enable FAIL on same setting | Single attempt cannot distinguish persistent refusal from transient internal failure; no V120005-specific write documentation | **Most consistent with observation (moderate confidence)**; exact internal reason unproven |
| **Operating-state prerequisite not met (grid-connected/active rather than standby; EPS disabled)** | Manual links Unbalanced Support activation to EPS/standby sequence; V1.17 documents some installer config changes (`0x1011–0x1020`) only when inverter is not on-grid/off-grid; other SOFAR writes use async status words | No explicit protocol note says `0x1038` requires standby or EPS enabled; `0x1038=1` already stored while state 2/EPS off; no write was attempted in standby (not authorized) | **Plausible secondary cause (low-moderate confidence)** |
| **Installer/configuration authorization gate** | `0x1038` labeled Installer while `0x1105–0x110B` are End-user; newer protocol defines `0x80 No permission` | No documented Modbus auth/unlock mechanism; response was `0x04`, not `0x80`; older firmware exception list has no `0x80` so firmware could collapse denied config writes to `0x04` | **Possible but undocumented (low confidence)** |
| **Wrong FC/address/length/value/grouping/shadow commit** | — | 2023 guide explicitly requires FC16 `0x1038` length 1; request matches exactly; value 0 is valid enum; `0x1038` is not in the `0x1035–0x1037` grouped block and has no documented shadow/control commit | **Ruled out (high confidence)** |
| **Gateway/transport/CRC/preflight fault** | — | Inverter exception response received; CRC valid; request transmitted once; preflight READY; gateway counters consistent; no retry | **Ruled out (high confidence)** |
| **BMS alarm bit 28 caused rejection** | Bit 28 raw set before/after with unresolved meaning | Command does not alter charging permission; active charging/operation continues; BMS protection words zero; preflight intentionally did not require clearing unknown bit28; no documented link to config writes | **Unsupported (very low confidence)** |

### 2.4 Persistent configuration vs volatile real-time control

`0x1038` lies in the `0x1000–0x10FF` Basic Parameter Configuration area and is
labeled Installer; the 2021 general protocol states that multi-register config
blocks use shadow registers plus `Config_Control`, whereas single-register
settings such as `0x1038` are direct writes. Its failure concerns installer
configuration persistence/acceptance, not the volatile Remote Control block.

`0x1105–0x110B` lie in the Remote Control `0x1100–0x12FF` area, are labeled
End-user, and older/V1.17/2023 sources explicitly mark them volatile for
frequent real-time updates. Therefore the `0x1038` rejection is not evidence
that `0x1105–0x110B` are unwritable, nor that the two blocks share firmware
authorization or persistence behavior.

## 3. Investigation B — `0x1105–0x110B` across revisions

### 3.1 Revision comparison

| Address / field | 2021-10-14 extract | V1.17 (2023-04-27) / V1.22 workbook | 2023 Modbus User Guide | V1.41 (2025-08) / V1.43 (2026-07) |
|---|---|---|---|---|
| `0x1105` | `Power_Control`; bits 0 active enable, 1 reactive enable, 2 reactive mode (0 reactive / 1 PF); RW | Same plus bits 3 SVG enable, 4 SVG reactive mode; **V1.22 adds bit 5 SVG PF compensation and bit 8 night operation**, reserved 6–7; `RWV` | Same active/reactive/reactive-mode/SVG definitions; `RWV`; text: volatile memory to avoid damage from frequent writing | Renamed `[Power Scheduling] Enable`; bits 0–5 as above; RW (volatile wording not repeated). Note V1.43 write example at `0x1105/4` sets flags=3, export=500, import=0, reactive=0 |
| `0x1106` | `Active_Power_Export_Limit`, U16 ×0.1 % [0,1000] output max active power percentage, RW | Same, `RWV`, “Percentage of maximum active power output” | Same [0,1000] `RWV` | `[Power Scheduling] Output active power percentage`, U16 ×0.1 % **[0,1100]**, RW |
| `0x1107` | `Active_Power_Import_Limit`, U16 ×0.1 % [0,1000] input max active power percentage, RW | Same, `RWV` | Same `RWV` | `[Power Scheduling] Input active power percentage`, U16 ×0.1 % [0,1000], RW |
| `0x1108` | `Reactive_Power_Setting`, I16 ×0.1 % [-1000,1000], RW; positive inverter end leading / negative lagging | Same, `RWV`; model-dependent max | Same `RWV` | `[Power Scheduling] Reactive power percentage`, I16 ×0.1 % [-1000,1000], RW |
| `0x1109` | `Power_Factor_Setting`, I16 ×0.01 p.u. [-100,100], RW; positive leading / negative lagging | Same, `RWV`; model-dependent min | Same `RWV` | `[Power Scheduling] Power factor target`, I16 ×0.01 p.u. [-100,100], RW |
| `0x110A` | `Active_Power_Limit_Speed`, U16 ×1 % [1,65535] active limit change rate, RW | Same, `RWV` | Same `RWV` | `[Power Scheduling] Active power ramp rate`, U16 **[0,65535], unit `1Pn/min`**, RW |
| `0x110B` | `Reactive_Power_Response_Time`, U16 ×0.1 s [0,65535], RW | Same, `RWV` | Same `RWV` | `[Power Scheduling] Reactive power response time`, U16 ×0.1 s, RW |
| Write grouping | No block note in 2021 extract | V1.17: “first address is fixed to any address within this range, and length is the length of the range”; V1.22 same note on `0x1105` | Guide gives 16-register read-first/write-later examples for 1–40K protocol; library writes paired `0x1105/0x1106` | V1.43 example uses FC16 `0x1105` length 4; documents writes as continuous register blocks |

Additional V1.17/V1.22/V1.41/V1.43 context: `0x1104` Remote On/Off (`0` off,
`1` on) sits just before the block and is Read/Write; V1.17/V1.22 note a fixed
starting address `0x10A5` for `0x1104`, an apparent documentation typo versus
readable `0x1104`. V1.22/V1.17 project notes otherwise match the local
readbacks.

### 3.2 Local capability, readbacks and Self-use availability

Remote1 mask raw `[15,65535,65535,4095]` = `0x000FFFFFFFFF0FFF` is identical
on ARI (`V120005/01.36`) and Labor (`V112351/01.08`), self-bits valid, and
declares offsets 0–11 and 16–51 supported, covering `0x1105–0x110B` on both.

| Parameter | ARI persisted raw → decoded | Labor persisted raw → decoded | Mask | Current relevance |
|---|---:|---:|---|---|
| `0x1105` flags | `[0]` → bits inactive | `[0]` → bits inactive | supported | Active/reactive/SVG control not enabled |
| `0x1106` active export limit | `[1000]` → 100.0 % (inactive context) | `[1000]` → 100.0 % | supported | Ignored while `0x1105` bit0 clear (manufacturer/V1.17 semantics) |
| `0x1107` active import limit | `[1000]` → 100.0 % | `[1000]` → 100.0 % | supported | Inactive while bits clear |
| `0x1108` reactive setting | `[0]` → 0.0 % | `[0]` → 0.0 % | supported | Inactive while reactive flag clear |
| `0x1109` PF setting | `[100]` → 1.00 p.u. | `[100]` → 1.00 p.u. | supported | Default; inactive |
| `0x110A` active ramp | production DB lacks row; earlier read-verified `[100]` → 100 % | earlier read-verified `[100]` → 100 % | supported | Tied to active control |
| `0x110B` reactive response | production DB lacks row; earlier read-verified `[1]` → 0.1 s | earlier read-verified `[1]` → 0.1 s | supported | Tied to reactive control |

Both inverters remain in `0x1110=0` Self-use. The protocol describes
`0x1105–0x110B` as an independent real-time power-scheduling/control block
gated by `0x1105` enable bits; it does not state that entering Self-use mode
disables the block, nor that Passive Mode is required. Because `0x1105=0` on
both, the setpoints are in their default/inactive state and current actual
behavior under nonzero flags is unverified locally.

`sofar-modbus` v0.34.0 models only the paired `0x1105/0x1106` active control
and comments that `0x1106` caps the inverter's own generation/output, not
export directly, is volatile/safe to write often, and that the paired
registers require a block write. That is third-party interpretation, not local
manufacturer validation, and does not establish priority versus Self-use,
Passive `Gdes`, `0x1023/0x1024` feed-in limit, battery bounds or Unbalanced
Support.

### 3.3 Can `0x1105–0x110B` influence battery absorption of negative active power?

* **No direct battery control:** none of these registers sets battery
  charge/discharge power, per-phase current/power, or DC-bus absorption. They
  limit aggregate inverter AC active output/input (as percentage of rated
  power), reactive/PF, ramp/response. Battery charging in Self-use remains
  governed by the internal Self-use algorithm and BMS/mode limits; Passive
  battery bounds remain `0x1189/0x118B`.
* **No per-phase target:** `0x1106/0x1107` are aggregate percentages, not
  per-phase setpoints. Unlike `0x1187` scalar `Gdes`, they also are not a
  grid-power W target. There is no documented mapping that would route
  negative L2 active power into the battery.
* **Possible indirect interaction only:** limiting output or changing reactive
  power could change PCC balance and therefore indirectly change Self-use
  battery charging/discharging. It could cap the positive/exporting phase only
  if firmware applies the limit per phase internally; the documentation does
  not say that, and `0x1106` is an output percentage, not an export limit.
  No local or manufacturer evidence supports using it to absorb negative-phase
  power into the battery.
* **Availability during Self-use:** registers are readable/supported and
  writable per generic protocol; `0x1105` flags are clear so active control is
  currently inactive. Whether a write would succeed on ARI `V120005` is not
  tested and cannot be inferred from `0x1038` exception `0x04`.

## 4. Signed AC LOAD measurement correlation

### 4.1 Scope, data quality and semantics

Frozen window: `2026-12-17T08:19:24Z–08:56:32Z` (37 min of catalogue `0.6.0`
after LOAD deployment; production DB continues growing after this cutoff).
Counts are cycles with a retained `load_active_power_total`:

* **ARI `inverter_home`:** 2199 cycles (2197 success, 1 paused, 1
  partial_failure; 20 overruns); operating state 2 in all 1460 cycles where
  state was acquired; mode 0 Self-use; PV1 only ~170–220 W; PV2 0 W.
* **Labor `inverter_lab`:** 1660 cycles (1657 success, 3 partial_failure; 470
  overruns, max cycle gap ~32.8 s); state 2 where acquired; mode 0 Self-use;
  PV1 = PV2 = 0 W in every cycle.

Measurement caveats:

* LOAD uses signed I16 decode at 10 W/LSB for total and phases, read
  sequentially near the end of each cycle (~0.4–1.1 s after cycle start; phases
  up to ~65–130 ms apart and total/phases occasionally straddle an update).
  Total differs from phase sum in 11/2199 ARI and 33/1660 Labor cycles, always
  by ≤10 W (one 10 W LSB) at transitions; raw words remain preserved.
* LOAD total is read ~0.3–0.7 s after inverter/battery/PV rows; production
  cycles last ~0.7 s ARI and ~1.2 s Labor average, up to 20 s Labor. Treat
  correlations as matched-cycle association, not simultaneous energy balance.
* All observed LOAD values are positive; physical negative/reverse sign remains
  `sign_status=unvalidated_preserved` because no negative case occurred.
* V1.17 places `0x0500–0x057F` under “2.3 Off-grid output”, with `0x0504`
  “ActivePower_Load_Total” and phase rows described as load consumption
  positive/feedback negative. On-grid values are therefore interpreted as
  AC LOAD/EPS output/port load telemetry, not necessarily total grid-side
  house load.

Important confirmation: **`0x0504` is not `0x04AF` system load.** On ARI,
`inv_active_total − pcc_active_total − 0x04AF_system_load` has mean −0.5 W and
median 0 W, while `inv − pcc − 0x0504_signed_load` has mean −95.9 W. `0x0504`
(total 170/180/160 W) is much larger and nearly constant versus `0x04AF`
(mean 77.9 W, range 0–300 W). Thus `0x0504` and `0x04AF` must remain separate
signals; using `0x0504` as total house load misstates the AC balance. The
underlying physical port/boundary of `0x0504` is not proven locally (EPS
disabled `0x1029=0` on ARI, yet the register reports a steady ~170 W).

### 4.2 Distributions and correlations with battery/PV/inverter/PCC

| Metric (mean; median; range; negative count) | ARI | Labor |
|---|---:|---:|
| Signed LOAD total W | 173.3; 170; 160–180; 0 neg | 210.9; 200; 190–620; 0 neg |
| LOAD L1 / L2 / L3 mean W | 58.2 / 3.6 / 111.4 | 60.0 / 90.3 / 60.7 |
| `0x04AF` system load W | 77.9; 80; 0–300 | 12.8; 0; 0–1180 |
| Battery power W (+ charging) | 100.9; 100; −270…480 | 25.6; 30; −1410…280 |
| PV total W | 196.6; 200; 170–220 | 0; 0; 0–0 |
| Inverter AC total W | 77.3; 80; −230…360 | 5.0; 0; −210…1170 |
| PCC total W (+ export, − import) | −0.1; 0; −220…170 | 0.0; 0; −80…100 |
| Pearson r LOAD total vs battery | +0.014 | −0.633 |
| Pearson r LOAD total vs PV | −0.187 | n/a (PV constant 0) |
| Pearson r LOAD total vs inverter AC | −0.001 | +0.623 |
| Pearson r LOAD total vs PCC | +0.004 | +0.034 |
| Pearson r LOAD total vs `0x04AF` | +0.004 | +0.617 |
| Pearson r LOAD total vs L1 / L2 / L3 | 0.360 / 0.090 / 0.538 | −0.023 / **0.996** / −0.002 |

Interpretation:

* **ARI:** signed LOAD is essentially a constant positive ~170 W pattern
  (L1 mostly 60 W, L2 mostly 0 W, L3 mostly 110 W) while PV, battery,
  inverter and PCC fluctuate substantially. It has no meaningful correlation
  with battery/PV/inverter/PCC flows (PV r −0.187 is weak and tracks slow
  changes; no negative phase). It does not show reverse feedback or tracking
  of negative phase power.
* **Labor:** signed LOAD variation is almost entirely positive L2 steps
  (70 → 130 W, with two brief positive 490 W samples); L2 r = 0.996 with
  total. During L2 = 70 W cycles (n=833): LOAD total 191 W, `0x04AF` 1 W,
  battery +40 W, inverter −10 W, PCC −0.1 W. During L2 = 130 W cycles (n=452):
  LOAD total 250 W, `0x04AF` 39 W, battery **−8 W (slight discharge)**,
  inverter **+40 W**, PCC +0.8 W. The positive L2 load increase therefore
  coincides with reduced battery charging and increased inverter AC output,
  consistent with Self-use load response, **not** with increased battery
  charging from load reverse power. The two brief positive L2 490 W spikes
  (total 620 W) were followed by a discharge/inverter transient; no negative
  LOAD appeared.
* Absolute values across devices differ strongly (ARI steady ~170 W vs Labor
  ~190–250 W) and do not correlate with `0x04AF`; this further supports keeping
  signed AC LOAD/EPS as its own measurement boundary and avoiding inferred
  whole-house balance from it without independent phase current/meter data.

### 4.3 Intervals with battery charging greater than PV input

**ARI conditions:** `battery1_power > 0` and `battery1_power > pv_total` in
117/2199 cycles (5.3%), grouped into 60 short episodes separated by >5 s;
longest episode 8.0 s (5 cycles), most 1–3 cycles. Some adjacent cycles have
large alternating discharge spikes (e.g. around `08:48:41Z`: battery +480 W,
next cycles −270 W, then +190 W, while LOAD stayed 170 W and PV 190–200 W;
phase LOAD stayed 60/0/110 W). Within the 117 excess cycles:

| Metric | Value |
|---|---:|
| Battery charge W (mean; median; range) | 265.0; 250; 190–480 |
| PV total W (mean; range) | 196.8; 180–210 |
| Excess battery − PV W (mean; max) | 68.3; 290 |
| LOAD total W (mean; range) | 172.0; 160–180 |
| LOAD L1 / L2 / L3 mean W | 58.4 / 3.0 / 110.6 |
| Negative LOAD total/phase cycles | 0 |
| Inverter AC total W (mean; range) | +120.5; −40…360 |
| Inverter sign in excess cycles | positive 112, negative 3, zero 2 |
| PCC total W (mean; range) | −48.0; −220…70 (negative 80, zero 16, positive 21) |
| `0x04AF` system load W (mean; range) | 87.9; 0–280 |
| Battery > PV + measured PCC import (`max(0,−pcc)`) | 65/117 cycles |

The excess intervals are not accompanied by negative or reduced signed LOAD:
LOAD remains in its normal positive band and all phases remain positive.
Inverter AC is typically outputting positive power in the same cycles rather
than acting as an AC charger; only 3/117 cycles have negative inverter power.
The recurring short battery spikes (up to 480 W, mean excess 68 W, occasionally
exceeding PV plus measured PCC import) look like transient battery/telemetry
excursions or an unmeasured/rapid source-sink dynamic rather than sustained
energy transfer from reverse phase load. They cannot be explained by
`0x0504–0x051C` reverse power because no reverse LOAD values exist, and they
do not satisfy an energy-balance acceptance for negative-phase absorption.

**Labor conditions:** PV is zero in all cycles, so any positive battery power
satisfies “charging > PV”: 1250/1660 cycles (75.3%), mean +40.1 W, median
+40 W, range 10–280 W, in 43 episodes (longest 408 s, 283 s, 256 s; these are
sustained +40 W charging periods with near-zero PV/PCC). Signed LOAD remained
positive (mean 200 W, L1 60, L2 80, L3 61; no negative phase) and `0x04AF`
mean 4.6 W. Inverter AC was negative in 580, zero in 400, positive in 270 of
these cycles; PCC was zero in 890, import in 235, export in 125. Thus Labor
does show sustained battery charging while PV = 0 and signed LOAD is positive,
with PCC near zero and inverter AC nearly balanced around zero. This is
consistent with an internal AC-side/self-use behavior or low-power offset
already noted in prior Labor research, **not** with negative signed LOAD
feedback. Because signed LOAD is always positive here, it provides no
evidence that reverse AC LOAD power is being routed to the battery; exact
low-power energy balance is also limited by 10 W quantization, 0.5–1.2 s
sequential sampling, occasional 32 s gaps and ~0.01 A current resolution.

## 5. Ranked next-step recommendations (no writes authorized)

1. **Do not retry the same `0x1038` write in state 2 under the current
   authorization.** The documented frame/value was rejected once with
   exception `0x04` and readback remained `1`; repeating without new evidence
   is not justified. Before any future write, obtain manufacturer/firmware
   clarification for ARI `V120005/01.36`: whether `0x1038` is Modbus-writable
   on this build, any required standby/EPS/parallel/installer sequence, and the
   meaning of exception `0x04` versus newer `0x80` no permission. Requesting
   read-only acquisition of the V1.17 event history `0x1480–0x160C` under a
   separate bounded authorization could check whether the rejection left an
   event entry; it was not acquired here.
2. **Treat `0x1105–0x110B` as aggregate real-time AC power controls, not a
   battery/per-phase solution.** If a separate supervised experiment is later
   authorized, the only meaningful first test would be a minimal documented
   block write (`0x1105/0x1106` or longer block as confirmed for the target
   firmware) to verify acceptance and observe aggregate output/export limiting;
   it would not be expected to absorb negative phase active power into the
   battery. Self-use/Passive priority and per-phase behavior remain
   unverified; do not combine with Passive `Gdes`/battery bounds or `0x1038`
   without explicit manufacturer clarification.
3. **Use the signed LOAD acquisition as a separate AC LOAD/EPS boundary, not
   as whole-house load.** Before interpreting any future negative LOAD sample,
   confirm its physical measurement point (EPS/backup port versus grid-side
   load) with an independent phase meter/load reference; keep `0x0504` and
   `0x04AF` separate and preserve `sign_status=unvalidated_preserved` until a
   controlled sign observation exists.
4. **For the negative-phase-to-battery objective, prioritize measurement
   validation over new writes.** Current data show no negative LOAD and no
   correlation linking LOAD variation to excess battery charging; ARI excess
   charging is short/transient and mostly occurs with positive inverter output,
   while Labor sustained +40 W charging occurs at zero PV and positive LOAD
   with near-zero PCC. A next physical experiment should therefore first
   establish an independently measured negative-phase excitation and a valid
   energy balance (PCC phases, experimental load DC input, inverter AC phases,
   PV, battery DC power/current) before any control write; no such experiment
   or write is authorized by this analysis.

## 6. Source list

* [SOFAR Modbus User Guide 2023-07-24](https://manuals.plus/m/2ee9b3a9462f202a1cef6555a4b137a25c9a733051cb8acf25a9c843dbfb73a7)
  (FC16 write table for `0x1038` length 1; volatile real-time `0x1105–0x110B`).
* SOFAR G3 Modbus Protocol V1.17 (2023-04-27) local PDF extract: `0x1038`
  Installer/Installers fixed address length 1; `0x1105–0x110B` End-users `RWV`
  definitions/write-range note; event-history register list.
* SOFAR Modbus Protocol General 2020-11-23/2021-05-01 local PDF: error codes,
  shadow/config-control explanation, basic config table, `0504`/`04AF` rows.
* SOFAR G3 Modbus Protocol V1.22 only 3PH workbook (local copy): sheet 3 rows
  590 (`0x1038`) and 688–694 (`0x1105–0x110B`).
* SOFAR G3 Protocol V1.41 (2025-08) and V1.43 (2026-07) local extracts:
  `[Power Scheduling]` definitions, V1.43 `0x1105/4` example, exception list
  including `0x06`/`0x80`, Passive parameters.
* SOFAR 2021-10-14 internal protocol extract (`proto2021`): `0x1038` Installer,
  `0x1105–0x110B` definitions, history events.
* SOFAR HYD 5–20KTL-3PH Installation and User Manual V13.2 (2025-07-31):
  §3.5.7 Unbalanced load; §7.4.3 item 11 Unbalanced Support, parallel
  prerequisite and EPS/standby wording.
* `sofar-modbus` v0.34.0 `settings.py`/`device.py`: ActivePowerControl model
  and comments (third-party interpretation only).
* Retained production `ari-sofar.sqlite` (read-only) and
  `ari-sofar-control-audit.sqlite`/auxiliary fault snapshots for the frozen
  analysis window and single supervised attempt.

## §9.27 addendum — static rejection/handshake and SVG findings (2026-12-22)

The `0x1038` exception `0x04` is statically consistent with a downstream
`0x82` frame/handshake retry failure, not an absent handler: V120 `0x24534 →
0x43DC0 → 0xD184 → 0x37BC4` retries an exchange up to three times and maps
failure to exception 4; V112 `0x22EF8` similarly maps failure from `0x42660`
to exception 4. Exact physical cause on a specific device remains unproven.
For `0x1105–0x110B`, the ARM handler accepts contiguous width 1–7 and
forwards all seven words, but the inspected DM consumer processes only flag
bits 0–2; bits 3/4/5/8 (version-dependent SVG/night definitions) are not
referenced there and `0x110C` is mask-unsupported on both devices. SVG modes
are therefore excluded from supported/commissioned control and bits 3+ must
never be physically written. See
[passive-mode-registers](passive-mode-registers.md) §9.27 for addresses and
negative findings.
