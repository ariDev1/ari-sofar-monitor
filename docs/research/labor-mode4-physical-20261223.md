# Labor physical Peak Shaving / Passive / Self-use experiment — 2026-12-23

Status: **physical evidence reconstructed from preserved production telemetry,
control audit, System Log, recovery snapshots and private screenshots.** This
document separates actual Labor V112351 hardware/gateway evidence from
virtual-PTY Modbus-bench and synthetic tests. Raw evidence remains private
under `.private-evidence/` with SHA-256 manifests; no credentials, tokens,
production configs, serials or private network details are published here.

## 1. Preserved evidence and scope

The handover bundle preserves the complete local test day window
`2026-12-22T23:00:00Z`–`2026-12-23T14:18:00Z` (private directory
`.private-evidence/labor-handover-evidence-20261223T141459Z`; archive
`.private-evidence/labor-to-ari-handover-20261223T142721Z.tar.gz`, SHA-256
`b3ebec639e3a00474a32f2610b71346aa3a37718f65a997ef704193981436d02`).
The bundle was exported read-only from SQLite WAL snapshots before retention
removal and independently hash-verified.

| Evidence | Preserved content |
|---|---|
| Labor telemetry | 15,257 cycles, 821,707 measurements, 135,256 blocks, auxiliary snapshots/blocks/values, schema manifest |
| ARI telemetry | 14,802 cycles, 797,504 measurements, 131,667 blocks, auxiliary data (context; no ARI physical writes today) |
| Control audit | Complete consistent SQLite snapshot and portable JSONL.gz exports; 10 sessions, 9 physical command rows, 38 physical audit events |
| System Log | Complete SQLite snapshot and 112 JSONL events in the preserved window |
| Recovery/config/API | 9 per-session recovery snapshots, owner-only monitor/EMS/Labor-gateway config snapshots, authorization templates, post-deployment API snapshots and post-stop status |
| Images/supplementary | Existing 2026-12-23 UI screenshots and mode-only commissioning/deployment receipts |

Reconstruction tool: `research/measurement/analyze_labor_mode4_physical.py`
(synthetic test `research/measurement/test_labor_mode4_physical.py`).

**Sign conventions preserved:** raw SOFAR battery power is positive charging /
negative discharging; raw inverter AC power is positive delivered output; raw
PCC active power is reported as persisted by the reviewed decoder/catalogue
(negative = import; `pcc_import_w = -pcc_raw`). LOAD/EPS (`0x0484/1284`) and
reported system load (`0x04AF`, `active_power_load_system_reported`) are
separate reported values, not calibrated meters. Values are largely 10 W
quantised. No independent calibrated AC/PCC or DC battery meter was present.

## 2. Manual LCD Peak Shaving setting and observation

The operator selected Peak Shaving on the Labor inverter using the inverter LCD.
The private LCD photograph shows **Priority Buy power 000.1 kW** (100 W) in the
editor. The operator reported behavior similar to Self-use. The Viewer image
around `10:19 UTC` shows provisional telemetry; its latest plot sample is
`10:18:57 UTC`:

- Grid PCC active power: `0 W` total and `0 W` on each phase.
- Grid currents L1/L2/L3: `7.39 / 7.32 / 7.00 A`.
- Inverter AC: `−30 W` total (`+30 / −50 / 0 W` phases).
- AC LOAD/EPS: `+200 W` provisional.
- Battery: `+40 W` charging, `405.7 V`, `+0.12 A`, SOC `80%`.
- PV1/PV2: `41.3 / 99.9 V`, both `0.00 A` and `0 W`.
- DC bus: `681.6 V`, stale by `71.9 s` (excluded from that comparison).

### 2.1 What the preserved telemetry proves and does not prove

Persisted energy-storage-mode readbacks in the preserved auxiliary data show:

| UTC readback | `0x1110` raw | Source |
|---|---:|---|
| `10:05:37.153` | `[0]` | diagnostics |
| `10:05:51.263` | `[3]` | physical command verified readback |
| `10:09:29.834` | `[0]` | physical command verified readback |
| `10:13:04.911` | `[4]` | diagnostics |
| `10:13:27.951` | `[3]` | diagnostics |
| `10:15:44.059` | `[4]` | diagnostics |
| `14:09:31.769` | `[3]` | physical command verified readback |
| `14:10:13.058` | `[0]` | physical command verified readback |
| `14:11:01.315` | `[3]` | physical command verified readback |
| `14:11:39.063` | `[4]` | physical command verified readback |

Thus Mode 4 was confirmed by `0x1110` readback at `10:13:04`, `10:15:44`
onward through the long `10:15:44`–`14:09:31` interval, and after restoration
`14:11:39`. The two short `10:13:27`–`10:15:44` Mode-3 readbacks are preserved
as observed; the exact cause is not recorded (no control-audit session/command
covers them).

**No synchronized `0x1130/4` threshold readback exists in the preserved
bundle.** The physical-session captured snapshot also has
`peak_shaving_threshold_1_w`/`peak_shaving_threshold_2_w` as `null`, and the
auxiliary diagnostic plan did not request `0x1130/4`. Therefore:

- The stored threshold pair is **not digitally established**.
- Static LCD-editor behavior predicts that if the prior stored pair was `[0,0]`
  and the operator confirmed without editing the seeded second field, the pair
  would be `[0,100] W`. This remains a **conditional hypothesis**, not a
  measured readback.
- With predicted `P4=100`, `P5=0`, the strict DS branches (`P4 > 100`,
  `P5 < −100`) would not engage. The observed similar-to-Self-use electrical
  behavior is consistent with that non-engagement hypothesis, but it does not
  prove the stored thresholds or the firmware path.

## 3. Physical command timeline, frames, readbacks and timings

All nine physical command rows have `physical_transmission = true`, match
between requested encoded words and immediate gateway FC03 readback
(`source=gateway_immediate_fc03_readback_after_fc16`), zero readback mismatches
and zero uncertain outcomes. The eight other sessions were preparation-only
(`ended_preparation_only`) and transmitted zero physical commands.

### 3.1 Session `1fadbeb1` (10:05:35–10:09:30 UTC): mode 0→3→0

Captured original: mode `0`, stored six-word schedule `0/0/0`, timeout/action
`0/0`, remote on/off `1`. Only `0x1110` was written; no schedule change.

| UTC | Action | Register | Change | FC16 request hex | Response hex | Readback raw words |
|---|---|---|---|---|---|---:|
| `10:05:51.264` | apply | `0x1110/1` | `0 → 3` | `01 10 11 10 00 01 02 00 03 E5 C0` | `01 10 11 10 00 01 05 30` | `[3]` |
| `10:09:29.836` | restore | `0x1110/1` | `3 → 0` | `01 10 11 10 00 01 02 00 00 A5 C1` | `01 10 11 10 00 01 05 30` | `[0]` |

Timings from verification events:

| Command | Gateway processing | Write ACK | Serial response latency | Readback verified | Write `write_s` | Total `total_s` |
|---|---:|---:|---:|---:|---:|---:|
| `10:05:51.264` | `224.192 ms` | `160.366 ms` | `35.896 ms` | `63.779 ms` | `0.235 s` | `0.659 s` |
| `10:09:29.836` | `136.712 ms` | `73.122 ms` | `35.570 ms` | `63.555 ms` | `0.147 s` | `0.644 s` |

Restoration completed as a single `operating_mode` step (`3 → 0`), readback
observed at `10:09:29.833910Z` and match true. Final verified values: mode `0`,
schedule `0/0/0`, timeout/action `0/0`, remote on/off `1`.

### 3.2 Session `0ff28218` (14:09:06–14:11:39 UTC): mode 4 → Passive/Self-use/Passive → restored mode 4

Captured original: mode `4`, stored six-word schedule `0/0/0`, timeout/action
`0/0`, remote on/off `1`; thresholds were not captured (`null`). All commands
used the exact six-word `0x1187/6` path; the reviewed ten-word alternative was
**not transmitted**. No `0x1130/4` write occurred.

| # | UTC | Action | Register / change | FC16 request hex | Response hex | Readback raw words |
|---:|---|---|---|---|---|---:|
| 1 | `14:09:31.770` | apply | `0x1110/1`: mode `4 → 3` | `01 10 11 10 00 01 02 00 03 E5 C0` | `01 10 11 10 00 01 05 30` | `[3]` |
| 2 | `14:09:33.401` | apply | `0x1187/6`: `0/0/0 → G0/Blo63/Bup400` | `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 3F 00 00 01 90 60 E9` | `01 10 11 87 00 06 F5 1E` | `[0,0,0,63,0,400]` |
| 3 | `14:10:13.059` | apply | `0x1110/1`: mode `3 → 0` | `01 10 11 10 00 01 02 00 00 A5 C1` | `01 10 11 10 00 01 05 30` | `[0]` |
| 4 | `14:11:01.316` | apply | `0x1110/1`: mode `0 → 3` | `01 10 11 10 00 01 02 00 03 E5 C0` | `01 10 11 10 00 01 05 30` | `[3]` |
| 5 | `14:11:02.953` | apply | `0x1187/6`: `0/63/400 → G0/Blo127/Bup400` | `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 7F 00 00 01 90 61 26` | `01 10 11 87 00 06 F5 1E` | `[0,0,0,127,0,400]` |
| 6 | `14:11:37.591` | restore | `0x1187/6`: `0/127/400 → 0/0/0` | `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 00 00 00 00 00 75 10` | `01 10 11 87 00 06 F5 1E` | `[0,0,0,0,0,0]` |
| 7 | `14:11:39.065` | restore | `0x1110/1`: mode `3 → 4` | `01 10 11 10 00 01 02 00 04 A4 02` | `01 10 11 10 00 01 05 30` | `[4]` |

Timings from verification events:

| # | Gateway processing | Write ACK | Serial response latency | Readback verified | Write `write_s` | Total `total_s` |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | `478.846 ms` | `415.482 ms` | `34.866 ms` | `63.299 ms` | `0.489 s` | `0.856 s` |
| 2 | `367.728 ms` | `304.203 ms` | `35.218 ms` | `63.470 ms` | `0.383 s` | `0.704 s` |
| 3 | `114.598 ms` | `50.748 ms` | `35.856 ms` | `63.803 ms` | `0.126 s` | `0.436 s` |
| 4 | `153.136 ms` | `89.736 ms` | `35.328 ms` | `63.365 ms` | `0.165 s` | `0.504 s` |
| 5 | `193.697 ms` | `129.770 ms` | `35.809 ms` | `63.870 ms` | `0.208 s` | `0.588 s` |
| 6 | `203.799 ms` | `124.507 ms` | `51.289 ms` | `79.246 ms` | `0.249 s` | `0.714 s` |
| 7 | `181.377 ms` | `117.894 ms` | `35.197 ms` | `63.448 ms` | `0.193 s` | `1.470 s` |

Readback observation timestamps were `14:09:31.768601`, `14:09:33.399884`,
`14:10:13.057821`, `14:11:01.314715`, `14:11:02.951966`, `14:11:37.589469`
and `14:11:39.063293` UTC respectively, all match true.

**Ordered restoration:** at `14:11:39.116` the restoration sequence recorded
two verified steps in order: (1) `passive_schedule` restored `0/127/400 →
0/0/0`; (2) `operating_mode` restored `3 → 4`. Final verified values:
`energy_storage_mode=4`, `gdes_w=0`, `blo_w=0`, `bup_w=0`, `remote_on_off=1`,
`timeout_s=0`, `timeout_action=0`. Session status is
`ended_after_physical_restoration`; no unresolved restoration obligation.

### 3.3 Preparation-only and workflow sessions

The eight preparation-only sessions (`10:34`, `10:43`, `11:30`, `11:31`,
`12:45`, `12:48`, `13:22` ARI, `13:24` Labor) all ended in
`ALREADY_ORIGINAL_NO_WRITE` or `prepared_review_only` with zero physical
transmission. They exercised proposal/review/restore refusal/authorization
paths and did not alter mode, schedule or thresholds. Session `0ff28218`'s
review also listed both six- and ten-word passive candidates, but the executed
command and raw frame were exclusively the six-word `0x1187/6` form.

## 4. Measured electrical responses

### 4.1 Stable telemetry windows (reported SOFAR values)

`pcc_raw` is persisted raw SOFAR PCC active power (negative = import; positive
= export); LOAD/EPS and system load are reported values. Means are in watts
except PCC current (A); `Vi` is the mean arithmetic `battery_voltage ×
battery_current` for that window, not an independent meter.

| Window (UTC) | Mode / schedule | Cycles | Battery mean (median) | Inverter mean | Raw PCC mean | LOAD/EPS mean | System load mean | PCC I avg | Vi mean |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `10:05:02–10:05:50` | Self-use 0 | 51 | `−14.71 (−10)` | `+29.02` | `+3.14` | `260.0` | `27.25` | `7.10` | `−15.78` |
| `10:05:54–10:08:12` | Passive 3, schedule `0/0/0` | 176 | `+4.49 (0)` | `+10.80` | `−3.30` | `259.4` | `14.09` | `7.10` | `+7.42` |
| `10:08:16–10:09:25` | Passive 3, schedule `0/0/0` (load changed to ~200 W at `10:08:14`) | 86 | `+5.23 (+10)` | `+10.00` | `+18.26` | `200.0` | `0.00` | `7.24` | `+7.80` |
| `10:09:35–10:12:59` | Self-use 0 | 191 | `+30.47 (+30)` | `−16.18` | `−1.26` | `198.5` | `2.15` | `7.25` | `+33.60` |
| `10:13:32–10:15:41` | Passive 3, schedule `0/0/0` | 118 | `+13.47 (0)` | `−3.31` | `+4.92` | `200.0` | `0.51` | `7.23` | `+14.98` |
| `10:15:47–10:30:00` | Peak Shaving 4 | 846 | `+31.19 (+30)` | `−16.30` | `−0.32` | `200.2` | `0.14` | `7.28` | `+34.00` |
| `10:18:30–10:20:00` | Peak Shaving 4, LCD-observation window | 89 | `+30.00 (+30)` | `−14.61` | `+0.34` | `200.0` | `0.00` | `7.23` | `+32.53` |
| `14:09:00–14:09:30` | Peak Shaving 4, pre-session | 36 | `+53.06 (+50)` | `−39.72` | `0.00` | `260.0` | `0.00` | `9.58` | `+55.62` |
| `14:09:34–14:10:12` | Passive 3, `0/63/400` | 47 | `+63.62 (+60)` | `−48.72` | `−0.85` | `260.0` | `0.00` | `9.59` | `+65.13` |
| `14:10:14–14:11:00` | Self-use 0 (stored schedule inactive) | 58 | `+46.90 (+50)` | `−38.10` | `+0.34` | `260.0` | `0.00` | `9.59` | `+49.58` |
| `14:11:04–14:11:36` | Passive 3, `0/127/400` | 40 | `+117.75 (+120)` | `−106.75` | `−54.25` | `260.0` | `0.00` | `9.60` | `+123.45` |
| `14:11:39–14:11:48` | Restoration transient | 6 | `−30.00 (+5)` | `−6.67` | `+30.00` | `260.0` | `16.67` | `9.59` | `−32.41` |
| `14:12:30–14:17:20` | Peak Shaving 4, post-restore | 285 | `+45.19 (+50)` | `−40.49` | `+0.63` | `259.4` | `0.00` | `9.59` | `+48.33` |

PV was `0 W` in every listed stable window; SOC remained `80%` and battery
temperature `23 °C` (except minor values outside listed windows). DC bus was
`~680–691 V` when freshly sampled.

### 4.2 Peak Shaving vs Self-use

At approximately 200 W reported LOAD/EPS and 7.24–7.25 A average PCC current
(no PV), **Peak Shaving Mode 4 vs Self-use** differed by only:

- Battery: `+31.19` vs `+30.47 W` mean (Δ `+0.72 W`, both median `+30 W`);
- Inverter AC: `−16.30` vs `−16.18 W` mean (Δ `−0.12 W`);
- Raw PCC: `−0.32` vs `−1.26 W` mean (Δ `+0.94 W`, both median `0 W`).

At approximately 260 W LOAD/EPS and 9.59 A average PCC current, the
post-restoration Peak Shaving window (`14:12:30–14:17:20`) vs the intervening
Self-use window (`14:10:14–14:11:00`) differed by:

- Battery: `+45.19` vs `+46.90 W` mean (Δ `−1.70 W`; both median `+50 W`);
- Inverter AC: `−40.49` vs `−38.10 W` mean (Δ `−2.39 W`);
- Raw PCC: `+0.63` vs `+0.34 W` mean (Δ `+0.29 W`; both median `0 W`).

The pre-session Peak Shaving 36-cycle window (`14:09:00–14:09:30`) had a
higher instantaneous battery mean (`+53.06 W`, median `+50 W`) and inverter
mean `−39.72 W` with raw PCC `0.00 W`, reflecting the surrounding low-power
scatter/state. Taking the longer 95-cycle `14:08:00–14:09:30` window gives
battery mean `+55.37 W` and inverter `−42.11 W`. There is no distinct
mode-4 grid-import or discharge signature at this operating point.

This measured similarity is consistent with the conditional non-engaging
LCD-predicted `[0,100] W` threshold state (neither `P4 > 100` nor
`P5 < −100`), but it cannot distinguish that hypothesis from other unobserved
stored thresholds/state because no `0x1130/4` readback was captured.

### 4.3 Passive schedule response

Passive schedule changes produced clear physical responses:

- At 260 W reported LOAD/EPS, `0/63/400` gave battery mean `+63.62 W`
  (median `+60 W`), inverter `−48.72 W`, raw PCC `−0.85 W` (near zero).
- Raising only Blo `63 → 127 W` (`0/127/400`) raised battery mean to
  `+117.75 W` (median `+120 W`, Δ `+54.13 W`), inverter to `−106.75 W`
  (Δ `−58.03 W`), and raw PCC to `−54.25 W` (Δ `−53.40 W`, import about
  `54 W`); average PCC current stayed `9.60 A`. This is consistent with
  Blo-driven charging and the previously observed Labor Passive behavior, now
  on actual `0x1187/6` writes with readback and restoration.
- Switching back to Self-use mode 0 while `0/63/400` remained stored returned
  battery to `+46.90 W` (median `+50 W`), inverter `−38.10 W`, raw PCC
  `+0.34 W`; the stored schedule is inactive in Self-use.
- The `10:05–10:09` session showed mode 3 with zero stored schedule changing
  battery from Self-use `−14.71 W` to Passive `+4.49 W` at 260 W reported load,
  then after the observed manual load change to ~200 W at `10:08:14`, Passive
  `+5.23 W` and restored Self-use `+30.47 W`. The load change was not a command
  and is preserved as a causal caveat.

### 4.4 Restoration transient and recovered behavior

Immediately after restoring schedule `0/0/0` and mode `4` on `14:11:39`, the
first cycles show a short reported transient: at `14:11:40` battery `−60 W`,
inverter `−90 W`, raw PCC `−50 W`; at `14:11:42` battery `−220 W`, inverter
`+60 W`, raw PCC `+220 W`, system load `40 W`; by `14:11:44–14:11:48` the
values oscillate and then settle back to the pre-session low-power pattern.
The post-restore stable window (`14:12:30–14:17:20`) is close to Self-use
(Δ battery `−1.70 W`, inverter `−2.39 W`, raw PCC `+0.29 W` above). The
transient is preserved as reported telemetry; its physical cause is not
identified and no independent meter was present. No FC16/FC03 command failed
and all restoration steps verified.

## 5. Authorization/configuration corrections and physical vs virtual evidence

Today's software/research corrections (committed separately on
`research/external-energy-management`) corrected:

- Passive/Peak Shaving review refusal messages and proposal preservation
  (§9.31) and Peak Shaving threshold-editing state/calculation (§9.32);
- Labor LCD Peak Shaving observation without treating display evidence as a
  register readback (§9.33);
- capability separation between Mode 4 selection/restoration and persistent
  `0x1130/4` threshold modification (§9.34), including separate authorization
  checkboxes/scopes and mode-only restoration with unchanged observed
  thresholds;
- the comprehensive control-restriction audit and its software/gateway
  recommendations.

The deployed Labor gateway mode-only change widened only `0x1110/1` allowed
values to `[0,3,4]`; **no `0x1130/4` rule, `peak_shaving_thresholds`
commissioning, or classification-B acceptance was enabled**. The physical
sessions used the deployed gateway `[0,3,4]` mode rule and `0x1187/6` schedule
rule; all writes/readbacks/restorations succeeded.

**Evidence classes must not be conflated:**

- **Physical today:** actual Labor gateway/inverter FC16 `0x1110/1` mode
  transitions, `0x1187/6` schedule writes, immediate FC03 readback, ordered
  restoration, measured telemetry windows and the 14:11:39–14:11:48 transient.
- **LCD observation:** private photograph/operator report shows editor
  `000.1 kW`; persisted mode readbacks establish Mode 4 presence, but no
  synchronized threshold readback exists.
- **Virtual/synthetic:** the PTY virtual serial/Modbus gateway bench tests
  (Peak→Passive→restore, Peak→Self-use→restore, zero `0x1130` writes) validated
  the software/gateway contract before deployment; they are not physical
  measurements and are not substituted for the today evidence.

## 6. Findings, unresolved questions and limitations

**New findings**

1. Labor V112351 physically accepts `0x1110/1` values `0`, `3` and `4` in the
   deployed exact-rule gateway path; all writes returned acknowledged FC16 and
   immediate readback matched.
2. Labor V112351 physically accepts six-word `0x1187/6` Gdes/Blo/Bup writes;
   changing Blo `63 → 127 W` changed reported battery charging by about
   `+54 W` and raw PCC by about `−53 W` (import), with inverter changing about
   `−58 W`, while `0/63/400` held battery near `+60–64 W` and raw PCC near
   zero.
3. Ordered restoration (schedule `0/0/0` first, original mode `4` second)
   completed with verified readbacks and no unresolved obligation; no
   `0x1130/4` write occurred.
4. At zero PV/low reported load (~200 W or ~260 W), Peak Shaving Mode 4 and
   Self-use had very similar reported battery/inverter/PCC values.
5. A short restoration transient (`14:11:40–14:11:48`, including one cycle
   battery `−220 W`/raw PCC `+220 W`) followed mode restoration; it settled
   back to the low-power Self-use-like state.

**Unresolved / limitations**

- Exact stored `0x1130/4` threshold pair was not read back; LCD display
  `000.1 kW` is not a register readback and `[0,100] W` is conditional only.
- Threshold-write behavior on Labor was **not tested** and remains disabled;
  the class-C limitation for exact original `0x1130/4` restoration is
  unchanged.
- No independent calibrated AC/PCC or DC battery meter; reported telemetry
  cannot close the physical energy balance, and signs/10 W quantisation are
  preserved rather than calibrated.
- The brief Mode-3 readbacks at `10:13:27`–`10:15:44` have no corresponding
  control-audit action; the exact operator/device cause is unrecorded.
- The first session included an observed load step at `10:08:14` not caused by
  a command; segment comparisons preserve it as a caveat.
- The restoration transient's physical origin and whether it is a normal
  mode-switch/capacitor/load interaction remain unproven.
- Single-site, short-duration, one-day evidence; no ARI physical write was
  performed today (only preparation-only sessions).
- Gateway/system-log timeouts during the day (communication failures) were
  preserved; none occurred as a failed physical command/readback in these
  sessions.
