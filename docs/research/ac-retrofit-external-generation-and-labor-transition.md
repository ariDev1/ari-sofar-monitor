# AC retrofit, external AC generation, AC charging and Labor Self-use transition

Status: 2026-12-17. Branch `research/external-energy-management` from `7f5ad3b`.
Read-only document/register and retained-history analysis. No new physical
request, allowlist change, measurement calibration, capacitor change, write,
viewer interface, virtual-bench extension or Labor control was performed.

## 1. Manual V13.2 findings

* **§3.5.2 System without PV connection:** no PV panels are connected and the
  battery is charged through the grid connection (AC-side charging). The
  manual does not name a dedicated Modbus enable register for this topology.
* **§3.5.6 AC retrofit system / §3.4.1 item 13:** an existing PV system with a
  solar inverter of any brand can be supplemented by the hybrid inverter. By
  installing a **second smart meter**, the external PV production can be taken
  into account and used for charging the battery. The PCC meter is address
  `1`; external PV meters use addresses `2..4`; up to three external CHINT
  DTSU666 meters are supported. No dedicated Modbus enable/address register
  for this feature was found (meter address/type is configured on the meter
  side and/or auto-identified).
* **§7.3.6 Off-grid Mode / AC Source / AC Charge / DG Charge:** when the
  battery reaches power loss, the inverter transfers the load to grid or
  generator and charges the battery from that source; `Grid charge` vs `DG
  charge` is selected by AC Source. This belongs to Off-grid Mode
  (`0x1110=5`), not on-grid Self-use.
* **§7.3.7 Manual Genset Mode (`energy storage mode → generator mode`):**
  manual grid/generator changeover with CHINT meter address `01` and Ankeri
  meter address `05`; generator input power is set in the menu. PV and battery
  are prevented from feeding back into the generator, and PV is used for
  battery charging. This is generator mode (`0x1110=6`), not AC retrofit.
* **§7.4.3 item 3.3 “PV-EX-Set Feed-In”:** “Enable this function to allow
  charging the batteries from PV.” It appears menu-only; no unambiguous
  matching Modbus register name was found in the inspected 2021/V1.22/V1.41/
  V1.43 register tables. Do not map it speculatively to another register.

## 2. Register comparison (available evidence)

| Topic | Register | Definition | ARI (`V120005/01.36`) | Labor (`V112351/01.08`) |
|---|---|---|---:|---:|
| DC input mode | `0x1010` | `PV_InputMode_Config`, 0 parallel / 1 independent | mask unsupported; not read | mask unsupported; not read |
| DC input channel types | `0x1011–0x1014` | 0 unused, 1–127 PV, 128–255 battery, 256–271 fan | `[128, 0, 1, 2]` (battery, unused, PV, PV) | ch0 `128`, ch1 mask unsupported/not read, ch2 `1`, ch3 `2` |
| Mode | `0x1110/1` | 0 self-use, 3 Passive, 4 Peak Shaving; V1.41/V1.43 add 5 off-grid, 6 generator, 7 feed-in priority | `0` self-use | `0` self-use |
| PCC sample source | `0x1060/1` | 0 not used, 1 power meter, 2 CT, 3 ARPC, 4 collector | `[1]` meter (research read; mask unsupported) | `[0]` not used (research read; mask unsupported) |
| CT ratio | `0x1062/1` | configured current ratio | `40` | `40` |
| EPS control | `0x1029/1` | 0 off, 1 on/prohibit cold start, 2 on/allow cold start | Physically confirmed enabled by operator LCD photographs 2026-12-19; exact enum pending fresh read (2026-12-14 `[0]` is historical only, not current) | 2026-12-14 digital `[1]`; fresh read pending |
| External generation power | `0x04AE/1` | U16 ×0.01 kW = 10 W/LSB, RO, `PV-Ext Power` external power generation | `0` in every retained cycle | `0` in every retained cycle |
| Total system load power | `0x04AF/1` | U16 ×0.01 kW = 10 W/LSB, RO, `Total load power`; cannot be negative | nonzero ~96 % cycles, mean ~77–78 W, max 280–350 W | nonzero ~20–23 % cycles, mean ~6–8 W, max 750–1300 W |
| External meter auto-ID status | `0x7080/1` | V1.22: 0 not activated, 1 in progress, 2 success, 3 failed; bits4–15 type reserved | not acquired | not acquired |
| External meter count | `0x7081/1` | V1.22: number of external system meters | not acquired | not acquired |
| PV meter communication failure | `0x0479` bit 11 | System status 3 bit 11 | status word not acquired | status word not acquired |
| Meter communication error | `0x040B` bit 8 | Fault ID 105 `MeterCommFault` | acquired fault words zero | acquired fault words zero |
| CT disconnect | `0x0407` bit 4 | Fault ID 45 `CTDisconnect` | acquired fault words zero | acquired fault words zero |
| AC GRID/PCC active power | `0x0488`, `0x048B`; phases `0x0493/049E/04A9` | I16 signed; workbook/manual meter sign: export/feed-in positive, import/purchase negative | acquired; normalized separately (+ import / − export) | acquired; normalized separately (+ import / − export) |
| AC LOAD/EPS active power | `0x0504`; phases `0x050C/0514/051C`; L1N/L2N `0x0524/0527` | I16 signed ×0.01 kW; **load consumption positive, feedback negative** | not acquired in production | not acquired in production |
| Generator / dry contact | `0x1064/1` | 0 disable, 1 generator mode, 2/3 relay modes | not acquired; mask support not established | not acquired; mask support not established |
| Generator settings | `0x10B8`, `0x10BB–0x10BD` | bit0 auto/manual, bit1 manual on/off, bit2 lockout; start/stop voltage; start/stop SOC | not acquired | not acquired |
| Off-grid charge source/power | `0x1144–0x1146` | 0 grid / 1 generator / 2 reserved; grid pickup power; max generator power | not acquired | not acquired |
| Grid port type | `0x1075/1` | V1.41/V1.43 only: 1 grid / 2 generator | not acquired | not acquired |
| Peak Shaving grid charge permission | `0x1134/1` | V1.41/V1.43: 0 disabled / 1 enabled | mask unsupported; not acquired | mask unsupported; not acquired |
| TOU/self-consumption/Peak-Shaving rule block | `0x1120–0x112F` | rule enable `0x1121`, rule mode `0x112A`, grid charge/force-charge enable `0x112B` bit0, target SOC `0x1124`, power `0x1125`, active write `0x112F` | not acquired; remote1 mask supports range | not acquired; remote1 mask supports range |
| Scheduled timed charge | `0x1111–0x1119` | selector, enable bits (`0x1112` bit0 charge), times/power | not acquired | not acquired |
| EMS period grid-charge permissions | `0x120C, 0x1219, 0x1226, 0x1233, 0x124B, 0x1258` | V1.22 `periodN_Enable_charge_from_grid` with `period_control 0x1204`; note “useful only in constant power mode” | not acquired | not acquired |
| BMS charge/discharge status candidate | `0x902E/1` | V1.22 `bms_discharge_charge_mode`: bit8 0 prohibit charge/1 allow charge; bit9 0 prohibit discharge/1 allow discharge; read-only | not acquired; not validated | not acquired; not validated |
| Battery configuration/limits | `0x104B/104C`, `0x104D/104E`, `0x0644/0645` | configured max charge/discharge current, DOD/EOD, pack current limits | 35/35 A, 80/80 %, 2.66/13.33 A | 14/14 A, 90/90 %, 13.33/13.33 A |

`0x1060`, `0x1069–0x106B` remain research reads whose capability masks declare
them unsupported; fresh reads would require explicit authorization. Generator,
off-grid and meter-count registers above were not requested; missing values
are preserved as not acquired.

## 3. Direct answers

1. **No dedicated Modbus register for external AC generation recognition/AC
   retrofit enable was found.** `0x1010`/`0x1011–0x1020` configure only DC input
   channels; `0x1060` selects PCC source; `0x1064`/`0x10B8`/`0x1144–0x1146`
   configure generator/off-grid behavior. External PV meters use physical
   meter addresses 2–4 and read-only status `0x7080/0x7081`.
2. **External PV power:** `0x04AE` (U16 ×0.01 kW, RO). **External meter
   status:** `0x7080` auto-identification state, `0x7081` connected meter count,
   system status 3 `0x0479` bit 11 (PV meter communication failure), fault
   `MeterCommFault` ID 105 at `0x040B` bit 8. `0x04AF` reports system total
   load power, not external generation.
3. **Interface-level distinction:** yes. `0x04AE` is external generation and
   `0x04AF` is unsigned system load; signed AC LOAD/EPS active power
   `0x0504/050C/0514/051C` explicitly allows negative feedback; AC GRID/PCC
   `0x0488/0493/049E/04A9` is separately signed with opposite convention.
   Internal classification of negative phase/load power as “generation” for
   charging is not documented and cannot be proven from registers.
4. **No single universal AC charging permission register was found.** Explicit
   mode/rule-specific candidates are `0x1134` (Peak Shaving grid charge),
   TOU rule block `0x1120–0x112F` (`0x112A`/`0x112B` bit0), timed charge
   `0x1112` bit0, and V1.22 EMS period `Enable_charge_from_grid` addresses.
   `0x902E` is a read-only BMS status candidate, not a validated control.
   Current ARI/Labor values for these permission candidates were not acquired.
The backup recovery window also shows Labor charging with load 0/PV 0/external
0 while importing from AC (`0x04AF=0`, `0x04AE=0`, PCC/import and inverter AC
negative), consistent with an AC-side charging path, though that window
followed an EPS/off-grid and fault event rather than a delta-capacitor step.
5. **AC retrofit requires additional physical meter(s).** Manual §3.5.6 requires
   a second smart meter (external PV meters address 2–4; PCC address 1) to
   account external PV production for charging. The existing PCC meter alone
   measures net grid exchange and cannot provide AC retrofit's separate
   external-PV production; ordinary Self-use can still respond to net AC/PCC
   power without AC retrofit metering. No second meter or external PV power is
   evidenced on ARI or Labor (`0x04AE=0` in all retained cycles).
6. **`0x1060` is PCC acquisition source, not AC retrofit enable.** ARI `1`
   (meter) vs Labor `0` (not used) selects/configures PCC power harvesting;
   external PV meter recognition is separate (`0x7080/0x7081`) and `0x04AE`
   is the external-generation measurement. Exact interaction of `0x1060`
   modes with AC retrofit/self-use charging is not documented; mode 0 is not
   proof of meter absence.
7. **Yes, AC LOAD and AC GRID reverse active power are distinguished in the
   register map.** AC GRID/PCC and inverter output have signed I16 registers
   with export/discharge-positive convention; AC LOAD/EPS has independent
   signed I16 registers (`0x0504` and phases) with load-consumption-positive,
   feedback-negative convention. `0x04AF` is unsigned and cannot represent
   reverse load power. The physical AC LOAD registers were not acquired on
   ARI/Labor, so actual values remain missing rather than zero.

## 4. Labor historical transition search

Searched all available Labor measurement snapshots read-only: current
production DB (`2026-12-17 06:36–07:53 UTC`, ~4,000 cycles), private pre-Phase-
4.1 backup (`2026-12-16 14:30–20:34 UTC`, ~19,787 cycles), pre-v9 backup
(`2026-12-16 06:40–08:13 UTC`, ~4,893 cycles), and the Dec-13 v0.6.5 snapshots
(`2026-12-11 14:40–2026-12-13 15:58 UTC`, ~44,758–51,757 cycles). All were
queried with SQLite `mode=ro`. No delta-capacitor connection state, capacitor
current or external-load identity is stored. Labor PV1/PV2 and `0x04AE` were 0
in every retained cycle. No window in any snapshot showed a sustained ~−100 W
discharge followed within 30–60 s by sustained ~+70 W charging at zero load.

**The exact described transition (~100 W discharge with no external load →
~70 W charge after 30 s with delta capacitors, ~170 W improvement) is not
recorded in either retained Labor history.** Closest recorded intervals:

PCC total below is the stored SOFAR telemetry value (positive export /
negative import; the EMS normalized view inverts this to positive import).
Battery power is charge-positive, inverter AC is output/discharge-positive.

| Window (UTC) | State / context | Battery power | PCC total | Inverter AC total | Load system | PV / external | DC bus |
|---|---|---:|---:|---:|---:|---|---:|
| Current 07:20–07:21 | Self-use, load ~1 W | +37.5 W mean | −2.2 W | −11.6 W | 1.4 W | 0 / 0 W | 679.8 V |
| Current 07:21–07:31 (494 cycles) | Self-use, load ~40 W | **−14.1 W mean** (range −560…+50; mostly −10…−40) | +1.1 W | +39.6 W (L2 +45.8 W, L1 −6.3 W, L3 +2.3 W) | 40.0 W mean | 0 / 0 W | 682.7 V mean (100 samples) |
| Current 07:31–07:32 | Load returns ~1 W | +36.0 W mean (first +92.5 W transient) | −3.0 W | −5.8 W | 1.0 W | 0 / 0 W | 685.2 V |
| Backup 14:44:30–14:46:10 (93 cycles) | **State 3 EPS/off-grid**, load 90 W | **−173.6 W** (−170…−190) | 0 W | +90 W (20/30/30 W phases) | 90 W | 0 / 0 W | 691.9 V (2 samples) |
| Backup 14:48:30–14:49:00 (29 cycles) | State 2 after fault state 4; load 0 W | **+96.9 W mean** (first +70, +118, +170 W; range +10…+190) | −40.7 W | −67.9 W | 0 W | 0 / 0 W | 679.2 V mean |
| Backup 17:21–17:30 / 18:25–18:33 / 19:29–19:38 | Self-use periodic ~40 W load episodes | −9.6 / −10.4 / −19.9 W mean | ~0 W | +41 / +43 / +42 W | ~41 / ~43 / ~42 W | 0 / 0 W | 681–685 V |
| Backup 17:30–17:31 / 18:33–18:34 / 19:38–19:39 | Load returns toward 0 | +16.3 / −8.6 (transition) / +7.7 W mean; peaks +50…+72 W | ~0 W | +18 / +34 / +19 W | ~23 / ~34 / ~21 W | 0 / 0 W | sparse |

The only sustained large discharge in retained Labor history is the backup
14:44–14:46 EPS/off-grid 90 W load event followed by fault state 4 and recovery;
it is not the described zero-load Self-use transition. The periodic and
current self-use episodes show battery discharge while a ~40 W AC load is
present and recharge after it disappears, with negligible PCC exchange and no
external generation. They are consistent with ordinary Self-use battery
support/recharge, not with AC retrofit external PV production.

## 5. Most likely documented function and implication for ARI

**Most likely documented match:** **Self-use AC-side charging in a system
without PV connection (manual §3.5.2), using the existing AC/PCC/load
measurement and internal AC-side charging path**, possibly including handling
of negative/reverse AC LOAD power (`0x0504/050C/0514/051C` signed definition).
It is **not** best explained by AC retrofit (§3.5.6): no external PV meter,
no second meter, and `0x04AE=0` in all retained ARI/Labor cycles. It is also
not consistent with Off-grid/DG charging (§7.3.6) or Manual Genset Mode
(§7.3.7), because both devices are in Self-use (`0x1110=0`) and retained
Labor states are grid-connected state 2 except the separate 14:44 EPS/fault
episode; ARI is also Self-use. ARI EPS is physically confirmed enabled by
operator LCD photographs dated 2026-12-19 (the earlier 2026-12-14 digital
`0x1029=0` reading is historical only and not current; exact enum pending
fresh read); Labor's 2026-12-14 digital read is `0x1029=1`, pending fresh
confirmation.

Confidence is limited: SOFAR does not document internal classification of
negative phase/load power as charging energy, and the exact reported Labor
delta-cap transition was not captured. Operator-supplied schematic (provided by the operator) places
Emonio upstream of the experimental DC circuit supply and the CHINT inverter
branch; this is operator-provided topology, not independently verified wiring. To reproduce the behavior at ARI
through the existing viewer, the next controlled test should use the already
restricted session/review/restore workflow, preserve the panel, and compare
matched Self-use conditions (same `0x1060`/EPS/Unbalanced Support/feed-in
settings and measured phase/PCC/AC LOAD/PV/DC/battery balance) before any
authorized physical change. No new interface or virtual-bench work is needed;
physical execution remains subject to the existing authorization, gateway,
firmware and electrical-safety prerequisites.
