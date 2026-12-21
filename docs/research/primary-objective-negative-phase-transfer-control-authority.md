# Primary objective — negative-phase active-power transfer control authority

Status: 2026-12-17, read-only research/analysis only. No physical Modbus write,
Passive activation, mode change, virtual-bench work or new EMS/workspace code
was performed. Evidence combines the fresh physical readbacks in
[phase7 review](phase7-extended-acquisition-and-sofar-modbus-review.md),
stored ARI/Labor monitoring data, manufacturer protocol/manual documents and
the `sofar-modbus` v0.34.0 source review.

## 1. Objective and acceptance boundary

The target is transfer of **negative active power occurring on individual AC
phases** of the experimental three-phase delta-capacitor arrangement into the
SOFAR battery via the internal DC bus, while compensating simultaneous positive
and negative phase powers and keeping grid import/export minimal. Battery
charging from the public grid is **not** a successful demonstration.

A future experiment must be judged on measured, time-aligned:

* PCC active power per phase L1/L2/L3 and total (independent Emonio P3 and SOFAR
  PCC registers reported separately);
* experimental load/converter DC input power (independent measurement is
  required; SOFAR PV1 `0x0586` is inverter PV-input telemetry, not an
  independent boundary measurement);
* inverter AC active power per phase L1/L2/L3 and total (`0x048F/049A/04A5`,
  `0x0485`, where supported; Labor phase-P mask caveat preserved);
* PV contribution (`0x0586/0589`, PV total) and
  battery DC power/current/voltage/SOC/temperature (`0x0604–0x0609`) plus
  internal DC bus (`0x06CC`).

Energy-balance acceptance requires the experimental input to account for
inverter AC output plus battery charging (within measured losses/uncertainty),
grid import not supplying the charge, negative-phase power visibly absorbed/
compensated, and no uncontrolled export/import. A Modbus acknowledgement or a
battery-power target alone is not acceptance.

## 2. Current autonomous observations (reference context, not proof of cause)

Stored ARI data over a recent 10-minute window (598 cycles) and Labor over the
same window (521 cycles), while both remain in self-use (`0x1110=0`):

| Observation (mean; range/counts where useful) | ARI (`V120005`, `0x1060=1`) | Labor (`V112351`, `0x1060=0`) |
|---|---|---|
| PCC active total W | `+0.12` (`−190…+130`) | `+0.04` (`−60…+30`) |
| PCC active L1/L2/L3 W | `−1.61 / +0.23 / +1.49` | `−0.04 / +0.86 / −0.79` |
| Inverter AC total W | `+76.09` (`−100…+210`) | `−9.46` (`−70…+30`) |
| Inverter AC L1/L2/L3 W | `+25.69 / −22.16 / +72.04`; L2 negative in 482/598 cycles | `−7.35 / −1.46 / +1.17` (mask-unsupported diagnostic words; no excitation) |
| Battery power W (protocol + charging) | `+108.54` mean (`0…420`; 579/597 positive) | `+40.92` mean (`0…170`; 465/521 positive) |
| PV1 / PV2 power W | `194.23 / 0` | `0 / 0` |
| DC bus V | `668.26` | `679.83` |
| `0x1038` Unbalanced Support / `0x1023` Feed-in Limit | `1` / `0` (disabled) | `1` / `0` (disabled) |
| `0x1035` Parallel control | `0` | `0` |

ARI's stored pattern (mixed-sign inverter phase powers, negative L2, PCC total
near zero, PV input ~194 W ≈ inverter AC ~76 W + battery ~108 W within
loss/sequential timing) is consistent with active per-phase compensation and
DC-bus absorption into the battery in **self-use**, with Unbalanced Support
enabled and PCC meter source `0x1060=1`. It does **not** prove which internal
algorithm produced it or that the same behavior survives in Passive Mode.
Labor is the autonomous reference installation, but in this window it has zero
PV/converter excitation, `0x1060=0` (meter not selected), and much smaller phase
asymmetry; it is not currently a matched negative-phase transfer reference.
Labor must be compared under matched converter excitation and with its PCC
source/CT boundary documented; its previously favourable behaviour is not
reproduced/proved by this window.

## 3. Interaction of existing Passive Mode parameters and Unbalanced Support

| Parameter | Documented authority | Does it provide independent per-phase active power? | Key limitation for the primary objective |
|---|---|---|---|
| `0x1187/2` Gdes | Scalar desired grid power, + import / − export, W | **No** — aggregate grid target only | A total setpoint cannot specify negative L2 vs positive L1/L3; with `Gdes=0` it may let a retained per-phase loop cancel phases, or may force a balanced/aggregate response depending on firmware. Tracking/ramp/accuracy unverified. |
| `0x1189/2`, `0x118B/2` Blo/Bup | Scalar battery min/max power, + charge / − discharge, W | **No** — total battery DC bound | Bounds only; not a dynamic measurement of available experimental power. Equal bounds force a target hypothesis but do not track available negative-phase power. At current zero values battery is bounded to zero. Public-grid charging risk must be ruled out by PCC measurements. |
| `0x118D/2`, `0x118F/2` Allowed feed-in / grid import power | Scalar signed grid bounds (V1.41/V1.43 wording conflicts with 2021/community upper/lower-bound use); actual physical values now read `0 W` each | **No** — aggregate grid exchange bounds | At zero these may clamp import/export or mean unseeded/inactive; semantics unresolved. They cannot select per-phase transfer. |
| `0x1038` Unbalanced Support | U16 0 disabled / 1 enabled; with three-phase smart meter and correct phase mapping, "per-phase output current of the inverter will respond independently"; parallel disabled prerequisite | Closest documented per-phase mechanism, but documented as per-phase **current response** for local loads/zero-export support, not a signed per-phase active-power target API | Both ARI and Labor read `1`; ARI `0x1060=1` meter selected; Labor `0x1060=0`. Not documented as Passive-mode-specific; no readable effective-status/algorithm register; whether Passive retains it is **not stated**. |
| `0x1023/0x1024` Feed-In Limit mode/power | Modes: 0 disabled, 1 default/feed-in limit, 2 total/three-phase limit, 3 "Phase power mode" (V1.41/V1.43); one scalar power limit | Not independent setpoints; possibly per-phase export regulation mode only | Both devices raw `0x1023=0`, `0x1024=0`; manual’s Feed-in Limit vs Three-phase limit descriptions do not define per-phase targets; exact mode-to-enum and interaction with Passive/Unbalanced Support unresolved. |
| `0x1060` PCC source | 0 disabled/not used, 1 power meter, 2 CT, 3 ARPC, 4 collector | **No** — selects measurement source feeding internal control | ARI `1`; Labor `0` is an unpopulated response word on `V112351` and does not establish meter disabled/unselected or absence. Actual Labor PCC source remains unresolved. |

Other documented registers checked for independent per-phase active targets:
`0x1105` remote control flags, `0x1106/0x1107` active export/import percentage
limits, `0x1108/0x1109` reactive/PF setpoints, `0x1069–0x106B` PCC bias/purchase
total controls, `0x113A` feed-in-priority power and scheduler blocks are all
aggregate/global settings or telemetry; `0x1069–0x106B` are additionally
mask-declared unsupported on both devices. **No manufacturer-documented
register provides independent per-phase active-power setpoints** in the
inspected V1.22, 2021-10-14, V1.41/V1.43, manual V13.2 or sofar-modbus v0.34.0
sources. Independent per-phase control, if present, is internal/undocumented
under `0x1038`/firmware control rather than a Modbus per-phase command API.

## 4. Does Passive Mode retain autonomous individual-phase regulation?

**Not determinable from current documentation or current evidence.** The HYD
manual says only that Passive Mode operation is controlled by an external
controller via Modbus RTU; it does not state whether `0x1038` Unbalanced Support
or the self-use per-phase algorithm remains active, whether Passive's aggregate
`Gdes`/battery commands override it, or how `0x1023` phase-power mode interacts.
V1.41/V1.43 and sofar-modbus v0.34.0 add no retained-algorithm statement (the
library only writes scalar six-register targets). There is no documented
readback for "per-phase algorithm active".

Therefore:

* **Can existing Passive parameters directly achieve independent negative-phase
  absorption?** Not by themselves: they expose only aggregate grid and battery
  targets/bounds. Direct per-phase authority is documented only through the
  global Unbalanced Support setting and is not a per-phase target command.
* **Could Passive retain the autonomous per-phase loop and thereby transfer
  negative phase power to the battery?** Plausible if `0x1038`/meter source
  remain effective in Passive and `Gdes`/battery bounds permit the resulting
  aggregate exchange; **unproven and unverified**. A controlled comparison in
  Passive is required, measuring per-phase PCC/inverter powers and DC battery
  power against self-use under matched experimental excitation.
* **Dynamic battery charging from actual available experimental power:** static
  Bloo/Bup bounds do not implement measured-power tracking; either the
  inverter's internal loop (if retained) must follow available DC/phase power
  within bounds, or an external controller must measure available power and
  update bounds/targets. That external loop is not implemented/authorized here
  and must not be assumed from a fixed target. Charging must be validated as
  non-grid-sourced from PCC/experimental-load energy balance.

## 5. Required electrical control authority / next evidence

1. Confirm through a bounded, separately authorized observation in Passive Mode
   whether per-phase PCC/inverter behavior and DC-battery transfer remain under
   the `0x1038`/meter-source mechanism, with self-use baseline and Labor
   reference under matched excitation.
2. Obtain manufacturer confirmation of `0x1038` behavior in Passive Mode, the
   meaning of `0x1023=3` phase power mode and `0x1024` (single scalar vs
   per-phase limits), and whether any undocumented per-phase active-power
   targets exist.
3. Confirm `0x118D`/`0x118F` semantics (especially with zero/high values) and
   the interaction of `Gdes`/`Blo`/`Bup` with retained per-phase regulation.
4. Keep existing physical command interlocks (`BLOCKED_BY_BMS`, disabled
   execution gate, no physical write path, BMS/fault/watchdog/restoration
   blockers). Do not treat battery charging from grid or a fixed target as
   success; acceptance remains measured PCC/load/inverter-AC/PV/DC-battery
   evidence with negative-phase transfer and minimal grid exchange.
