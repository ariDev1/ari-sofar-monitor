# Professional EMS review and offline adaptive controller design (2026-12-22 / §9.27)

**Status:** offline research design only. **No physical command, automatic
experiment, gateway/service restart, firmware/configuration change, deployment
or Viewer integration was performed or is authorized by this document.** The
controller and simulator are research artifacts under `research/models/`; they
never open a transport or production database and are not imported by the
application, web API or frontend. Raw evidence remains outside Git.

## 1. Question and evidence boundary

Objective: investigate professional EMS architectures and design an offline
adaptive controller for the observed zero-PV, capacitive-LOAD case that
maximizes **sustained battery charging** while minimizing **grid import**, using
only SOFAR-reported measurements and reviewed/supported SOFAR manual commands
(`0x1110` Passive mode 3 and six-word `0x1187` Gdes/Blo/Bup, plus reviewed
remote/feed-in controls where documented). No Emonio data or other external
meter is used. The model must not pretend the supported commands provide an
independent two-axis charge and grid setpoint.

Evidence anchors:

* Latest preserved manual experiments and §9.27 analysis:
  [preset-removal-latest-experiments-and-adaptive-ems-20261222](preset-removal-latest-experiments-and-adaptive-ems-20261222.md),
  `research/measurement/analyze_ari_manual_dec22.py`.
* Zero-PV ARI post-trigger law measured from SOFAR-reported registers:
  battery power tracks Blo almost exactly (`slope 0.9996`, duration ≥12 s
  intervals; battery = Blo to 10 W quantisation), raw PCC slopes ≈
  `−0.9975` with intercept ≈ `−52 W` (normalized import ≈
  `52 + 1.0·Blo`), and post-trigger Gdes −500…+154 W does not move battery
  (slope 0) and has no robust PCC effect (within-group slope
  +0.0044 ± 0.0096 W/W).
* Labor 2026-12-22 Passive `Gdes 0/Blo 50/Bup 400` measured battery mean
  45.8 W (current 0.12 A, voltage 405.2 V), inverter −32.0 W and SOFAR raw PCC
  mean −6.1 W (median 0, range −20…0); with Gdes −100 the raw PCC was exactly
  0.0 W (battery 46.8 W, inverter −30.8 W, LOAD 205.8 W, PV 0). This is a
  SOFAR-reported near-zero-import 50 W charging point, not an independently
  metered energy balance.
* Firmware static boundary (see §9.14–§9.22 and §9.27): Passive `Gdes/Blo/Bup`
  reach the DS controller through a `B2/00` frame; `Z=Gdes+H` upstream of
  `clamp(arg,B_lo,B_up)` explains why the active Blo lower bound can pin
  output despite Gdes changes; hidden DS state/trigger history is not in
  Modbus telemetry; stored Passive timeout is `0/0` (disabled).

## 2. SOFAR HYD native control surface and safety boundaries

The public SOFAR HYD documentation and official Home Assistant integration
describe Passive mode as the external-EMS interface: a desired grid power
`Gdes` (positive import, negative export) plus a battery window `Blo/Bup`
(positive charge, negative discharge), written as one high-word-first signed
I32 six-register FC16 block at `0x1187`. The inverter closes the fast loop
using its own PCC measurement inside the window and BMS/inverter limits. A
Passive timeout (`0x1184` seconds, `0x1185` action 0 standby or 1 restore
previous mode) defaults to 0 = disabled and must be written together; whether
ordinary polling reads reset it is not established publicly. Native feed-in
limitation (100 W granularity, requires CT/meter) and active-power percentage
limiting are separate handles, not W-level battery/grid setpoints.

Public sources accessed 2026-12-22:

* SOFAR HYD manual / protocol mirrors and official HA actions:
  `https://www.home-assistant.io/actions/sofar.set_passive_mode_power/`,
  `https://www.home-assistant.io/actions/sofar.set_feed_in_limit/`,
  `https://www.home-assistant.io/actions/sofar.set_active_power_limit/`,
  `https://www.home-assistant.io/actions/sofar.set_battery_cutoffs/`,
  `https://www.home-assistant.io/actions/sofar.set_passive_mode_timeout/`,
  `https://community.jeedom.com/uploads/short-url/o5VUvB6D5zoXoEDVhUSLbyitrbx.pdf`,
  `https://github.com/darkrain-nl/sofar-modbus`,
  `https://homeassistant-solax-modbus.readthedocs.io/en/latest/sofar-energy-storage-modes`.
* Community SOFAR MQTT firmware (`https://github.com/vbartusevicius/sofarsolar-mqtt`)
  warns passive/settings may be NVM-backed with limited write endurance and
  recommends change-only writes, deadbands and idle lapse.
* Local evidence remains authoritative for V120005/V112351: firmware-specific
  register support is not inferred from generic G3 documents or masks, and
  write grouping/semantics require separate commissioning.

**Hard safety invariants for any future deployment** (all implemented as
proposals/checks only in the offline model):

1. Inverter/BMS remains the physical safety authority; unknown/missing BMS
   permission, faults, BMS protection, high SOC/temperature or missing critical
   telemetry stops forcing/charging and requests safe fallback.
2. Never rely on stored Passive timeout `0/0`; a controller-side lease plus
   independent electrical protection and explicit restoration are required.
3. One owner/writer per device; manual operator control and any control session
   take priority over the EMS; no concurrent writes or automatic experiments.
4. Six-word atomic `0x1187/6` writes only, change-only, bounded slew/minimum
   dwell/write endurance; no periodic identical rewrites as keep-alive; no
   automatic retries; readback verification and uncertain-write lockout.
5. Keep raw/decoded/calculated layers distinct; never fabricate missing or
   stale values; treat 10 W register quantisation and ~17–25 W DC residual as
   measurement uncertainty, not energy-balance proof.
6. Any future physical characterization/activation probe requires explicit
   operator/owner authorization and on-site supervision; it is not automatic.

## 3. Public professional EMS implementations — comparison

All URLs were read on 2026-12-22 from public documentation/source:

| System | Main control pattern | Priority/limits/saturation | Watchdog/ownership/battery protection | Lesson for SOFAR HYD |
|---|---|---|---|---|
| **SOFAR HYD native** | Passive mode + `Gdes` + `Blo/Bup`; inverter internal fast loop; self-use ΔP<100 W deadband; optional TOU/timing/peak-shaving | BMS/inverter limits bound response; BMS overrides near full/empty; feed-in limit 100 W requires meter; active limit is % rated | Timeout default 0 disabled, action standby/restore; no ownership arbitration; stored SOC cutoffs/BMS faults | Use inverter's internal loop, not high-rate external PID; respect disabled timeout and possibly NVM-backed writes |
| **evcc** (`https://docs.evcc.io/en/meters/sofarsolar-hyd-5-20k-3ph`, `templates/definition/meter/sofarsolar-g3.yaml`, `core/site_battery.go`) | SOFAR discrete modes `normal/holddischarge/charge/holdcharge/discharge` mapped to Passive `Gdes=0` + `Blo/Bup` windows; EV loop closed externally, battery usually mode-based | Site priority: external mode → optimizer/unmodelled-charge protection → optimizer → grid charge (charge wins over simultaneous grid discharge) → hold-discharge/fast-charge → grid discharge → normal; circuit headroom blocks grid charge; unsupported-mode fallback order; SOC reserve/max hold | External mode API TTL ~1 min; optimizer suspended if stale >30 min; unsupported modes fallback; SOFAR template does not set timeout; change-only mode application in current master (community report of repeated 5-min writes in specific version) | Window collapse (`Blo=Bup`) for forced charge; mode change-only; explicit fallback order; don't rely on 1-min external API without own lease; avoid repeated writes |
| **OpenEMS** (`https://openems.github.io/openems.io/openems/latest/edge/device_service.d/io.openems.edge.ess.core.html`, ESS/nature/controller docs) | Generic ESS exact/upper/lower setpoint constraints solved each ~1 s; single controller mode; SOC-weighted distribution | Infeasible constraints → all ESS zero + `NotSolved`; hardware allowed/apparent-power limits; saturation redistributes remaining power; 100-cycle direction hysteresis; PID/PT1 output filters | `ManagedSymmetricEss` single active setpoint; REST API timeout (60 s default in evcc integration, re-write at 30 s); battery protection voltage/temp/current/force; emergency SOC reserve; manual channel writes | Explicit constraint solver and fail-to-zero on infeasibility; single owner; filters/hysteresis; saturation redistribution; current SOFAR has no verified per-phase/instant constraint solver, so keep conservative |
| **HA official `sofar`** (`https://github.com/home-assistant/core/tree/dev/components/sofar`) | Polls Modbus; admin actions for passive setpoints, timeout/action, active/feed-in limit, battery cutoffs, mode select; no client loop | Validates cutoff ordering/ranges; action fails if registers unsupported; unchanged values skipped; no arbitration between automations | Inverter timeout only if configured; no heartbeat; atomic cutoff writes; fault sensors | Probe served registers on each site; atomic validation; never assume one action's parser equals firmware; no internal arbitration → external ownership needed |
| **HA `ha-solarman` / SolaX-modbus SOFAR** (`https://github.com/davidrapan/ha-solarman`, `https://github.com/wills106/homeassistant-solax-modbus`) | Solarman logger/Modbus TCP raw registers; explicit Passive six-register writes; mode/feed-in/cutoffs entities | Requires Passive mode precondition; firmware exceptions reported; no arbitration | Timeout default 0/standby; explicit commit buttons; EEPROM warning (~100k cycles); battery management overrides min power near full | Raw writes need explicit supervision/debounce; EEPROM wear warning; commit/readback discipline; don't compete with other polling |
| **SofarSolar MQTT community firmware** (`https://github.com/vbartusevicius/sofarsolar-mqtt`) | RS485→MQTT modes auto/charge/standby/battery saver; native charge-only passive window preferred, fallback software loop after 10 failed samples | Command clamps; 100 W deadband; unchanged commands not re-sent; 10 min zero-target idle lapse; no explicit SOC interlock documented in review | Reads `0x1184`; re-sends at half timeout if nonzero else no keepalive; 120 s loop watchdog; Wi-Fi/heap supervisors; persists mode across reboot | Change-only + deadband + idle lapse; explicit fallback after repeated failures; be careful that fallback software loop adds unverified authority |
| **Victron ESS** (Victron ESS/DVCC docs, public) | Mode 1/2 internal grid-following; Mode 3 external AC-input setpoint; DVCC BMS CVL/CCL/DCL; up to 5 scheduled-charge windows | Mode 2 charge/inverter flags override setpoint; battery safety/sustain override all; Mode 3 ignores BMS discharge limit (external loop must enforce); BMS charge limit always heeded; DVCC solar priority | Mode 3 no write for 60 s → Passthru; missing required grid meter → pass-through; BMS loss stops MPPT chargers; BatteryLife disabled under external control; manual modes/flags dominate | Explicit lease/pass-through, BMS limits always authoritative, scheduled charge bounded, manual override; separate setpoint register logging/flash wear concern |
| **Loxone Energy Manager** (public docs) | Prioritizes 12 loads and outputs storage/storage-power/SOC limits; SOFAR templates read-only | Storage below MinSoc highest priority; loads priority 1–12 analog between switch-on/rated; minimum runtimes; manual Off lock dominates | No documented SOFAR write watchdog/timeout; MinSoc/max storage power; BMS/inverter remains safety authority | Load priority and manual lock model; not a SOFAR setpoint writer in published templates; don't invent authority |
| **Solar Manager** (public docs) | SOFAR HYD Active Control (`ActCtrl`) via LSE-3/Ethernet: Standard passive/active, Eco, Peak-Shaving, Manual, Tariff, Aria; SOC/power/feed-in limits | Consumer priority list; SOC/power limits; peak-shaving reserve/max grid power; inverter feed-in 0–100% | Cloud outage local sensors continue but controls fail (community docs); no public gateway/inverter watchdog fallback documented | Cloud/protocol internals show value of local fallback/ownership; no public HYD register-level guarantee → need own evidence |
| **GbbOptimizer** (public SOFAR docs) | Cloud hourly/15-min scheduling; SOFAR Passive mode 3; Gdes/Blo/Bup + optional grid limits; Normal/Charge/Discharge/DisableCharge; inverter internal loop between cloud commands | MinSOC hard reserve, MaxSOC typically 90%, max charge/discharge power, grid/export limits; restores defaults after discharge; stretches to full hour | Connection-loss notifications; legacy GbbConnect cached/re-applied schedules hourly; current SOFAR path no documented watchdog; test mode sends nothing | Low-rate scheduled writes, SOC limits, explicit test/dry-run mode, restore defaults; warns against competing Solarman/HA polling <20 s |

Key synthesis (inferences labelled as design recommendations):

1. **The inverter should own the fast loop**; use supervisory setpoint/window
   changes and monitor aggregate error/SOC rather than streaming commands.
2. **Treat writes as wearing**: change-only, 50–100 W deadband, minimum dwell
   (model default 60 s), slew limit, hourly write budget, no periodic identical
   writes as keep-alive.
3. **Configure and test watchdog/ownership**: controller-side lease/fallback
   plus optional `0x1184/0x1185` only after timeout semantics and NVM behavior
   are verified on V120005/V112351; single writer; manual override dominates.
4. **Separate three SOFAR limits** (Passive schedule, feed-in/anti-reflux,
   active-power percentage) and use only reviewed measurements with freshness
   and sign checks.
5. **No on-grid frequency shift** for this SOFAR controller; reviewed public
   integrations use Modbus mode/window/limits.
6. **Recognize saturation/conflict explicitly**: if constraints are infeasible,
   fail conservative/hold/stop forcing, never fabricate a feasible result.

## 4. Offline adaptive controller design

Implementation: `research/models/adaptive_ems_controller.py` (pure standard
library, deterministic, no I/O to device/service/database). It is explicitly
**not** integrated into Viewer, `control/interactive.py`, APIs or workers.

### 4.1 Layered architecture

| Layer | Responsibility | Safety/contract details |
|---|---|---|
| Measurement qualification | Accept only fresh, complete SOFAR fields (state, battery P/V/I/SOC/temp, inverter, PCC raw, PV, LOAD, faults/BMS); normalize PCC import sign once (`import = -raw_pcc`) | Stale >5 s or comm loss → `HOLD_DEGRADED`, then `REQUEST_SAFE_FALLBACK` after configurable loss lease (model 60 s); missing values never fabricated; `pcc_import_w` is explicit |
| Safety/interlock | Faults, BMS protection/denial/unknown permission, SOC ≥ max, temperature ≥ limit, voltage limits, manual override | Highest priority; immediate safe-fallback proposal (mode 0/schedule 0/0) and lockout; no further schedule writes until operator resets; controller never assumes independent electrical shutdown |
| Observer/state estimator | Classify Self-use, Passive pre-trigger low branch, Passive post-trigger Blo tracking, transition/unknown; track command age/settling | Low branch recognized only after settle (20 s default) when battery stays ≤35 W and far below Blo; no automatic repeated trigger probes; history-gated trigger state is never inferred purely from register readback |
| Policy/optimizer | Choose max battery charge ≤ caps subject to predicted SOFAR-reported grid import ≤ budget minus uncertainty margin; expose infeasible result explicitly; provide Pareto frontier offline | With no prior identified plant slope, uses conservative unit coupling (`import_slope=1`) from measured point; only candidate setpoints within budget are proposed; if no positive charge is feasible, return `0` with explicit infeasibility reason (no hidden search/probe) |
| Actuation adapter (offline only) | Emits `PROPOSE_SCHEDULE` (`Gdes=0`, `Blo=target`, `Bup=400`) or explicit operator-gated commands; change-only; deadband/hysteresis; 50 W max step; 60 s min dwell; 6 writes/h default; no retries | `HOLD` when within deadband/dwell/budget/quantization; identical schedule not rewritten; every proposal carries `requires_operator_authorization: true`; simulator applies only in synthetic plant |
| Watchdog/ownership | Single-owner assumption; manual override yields immediately; optional device timeout treated as secondary and unverified | Stored Passive timeout 0/0 disabled in current devices; external lease/operator restoration + independent protection required; communication-loss fallback is a proposal, not an automatic write in Viewer |
| Battery protection | SOC/temperature/voltage/current/BMS permission checks before any proposal; BMS limit overrides policy charge target | Offline model does not claim BMS permission from passive bounds alone; unknown permission blocks forcing |

### 4.2 Why the policy is Pareto/constrained rather than a two-axis tracker

Measured SOFAR-reported authority under zero PV is scalar and coupled:
battery charge ≈ Blo (history-gated, post-trigger 1:1), inverter AC and raw PCC
move oppositely with comparable slope, and post-trigger Gdes has no robust
active effect (battery slope 0; PCC within-group slope +0.0044 ± 0.0096 W/W).
There is no measured independent grid-import actuator at zero PV. Therefore:

* On the **ARI-like triggered** reported profile, import ≈ 52 + 1.0·Blo W;
  increasing charge necessarily increases reported import. With an import
  budget, the controller chooses the highest Blo whose predicted import fits
  the budget minus margin; with budget 0, positive charging is infeasible and
  the controller holds 0 with an explicit infeasibility reason.
* On the **Labor-like** observed point, Blo=50 gives ~46 W reported charging
  with raw PCC ≈0 W; the synthetic surrogate anchored to that point shows a
  Pareto frontier where charge up to ~50 W has zero synthetic import and higher
  charge increases import. A conservative controller without an identified
  offset model cannot assume hidden zero-import headroom and needs budget
  headroom or a separately commissioned characterization to identify it.
* Because the controller starts with unit-slope coupling from the measured
  operating point, it ramps within the deadband/dwell and updates a bounded
  slope estimate only after settled verified steps; this avoids pretending
  online adaptation magically identifies the plant from one sample.

## 5. Offline replay/simulation results (2026-12-22)

Run: `python3 research/models/adaptive_ems_controller.py --scenarios` (and
`--replay-evidence` for read-only shadow replay of the two preserved manual
bundles). All results are synthetic-model outputs, not physical measurements.

| Scenario (synthetic profile) | Budget W | Writes | Final Blo W | Final state | Sustained charge W (tail mean) | Mean/max reported import W | Over-budget cycles | Notes |
|---|---:|---:|---:|---|---:|---|---:|---|
| `labor_like_budget_60w` | 60 | 2 | 90 | tracking | 87.7 | 38.2 / 40 | 0 | Synthetic Labor-anchored profile; Pareto Blo=50 point has 50 W charge / 0 W synthetic import; controller chooses higher charge/import within budget |
| `ari_like_budget_180w` | 180 | 2 | 100 | tracking | 97.7 | 147.7 / 150 | 0 | Conservative margin + quantisation selects 100 W (100 W charge, ~152 W predicted import); 2 writes, no chatter |
| `ari_like_budget_0w_infeasible` | 0 | 0 | 0 | tracking | 0 | 50.0 / 50 | 271 | Baseline ~52 W import cannot be removed by Blo; controller explicitly reports no feasible positive charge and sends no writes |
| `ari_low_branch_activation_required` | 150 | 1 (mode only) | 0 | low branch | 0 (actual low branch ~20 W) | 60.0 / 60 | 0 | Stuck pre-trigger branch; controller holds/refuses automatic repeated probe, reason `state_dependent_authority_unconfirmed_no_repeated_probe` |
| `ari_low_branch_explicit_probe` | 150 | 6 | 100 | tracking | 131.5 (includes probe overshoot) | 181.1 / 350 | 240 | Operator-gated one-shot synthetic 300 W trigger probe; then 50 W steps down every 60 s to 100 W; demonstrates why activation must remain supervised/commissioned, not automated |
| `ari_noisy_write_endurance` | 180 | 3 over 3600 s | 120 | tracking | 102.8 | 154.6 / 190 | 0 | ±20 W noise, 5-sample filter + 30 W hysteresis + 60 s dwell + 6 writes/h cap; no chatter |
| `ari_fault_fallback` | 180 | 3 | 0 | safe fallback | 78.3 (pre-fault tail) | 142.6 / 150 | 0 | Immediate `REQUEST_SAFE_FALLBACK` at fault; lockout until operator reset |
| `ari_comm_loss_fallback` | 180 | 3 | 0 | safe fallback | 86.8 (pre-loss tail) | 142.6 / 150 | 0 | Stale/comm loss → degraded hold then safe fallback after lease; works because controller lease, not stored timeout 0/0 |
| `ari_manual_override` | 180 | 2 before event | 100 | tracking/manual yield | 92.6 | 142.6 / 150 | 0 | `YIELD_MANUAL` once event active; no writes during manual ownership |

Pareto frontiers (synthetic): ARI-like `Blo=0 → 0 W charge / 52.1 W import`,
`Blo=100 → 100 W charge / 151.85 W import`; Labor-like anchor `Blo=50 → 50 W
charge / 0 W synthetic import` (only Blo=50 is empirically anchored, slope
extension labelled synthetic).

Read-only shadow replay of preserved bundles (`--replay-evidence`) over 14:34–
18:23 UTC: 175 preserved ARI intervals classified from observed data —
93 post-trigger Passive, 46 pre-trigger low-branch, 7 transition, 4 Self-use
mode 0, 14 mode 3 entry, 11 other manual interventions — with simple observer
agreement 125/146 passive intervals (mismatches occur near low-branch/short
transitions; confirms need for settle/confirmation rather than one-sample
state assumptions). It applied no action and claims no counterfactual effect.

## 6. Recommended production architecture (design only, not implemented)

1. **Safety kernel / interlock:** BMS/inverter protections, independent
   electrical protection, watchdog lease, fault/BMS/stale lockout, manual
   ownership arbitration; no automatic retries.
2. **Local SOFAR I/O adapter:** read-only acquisition + authenticated,
   single-owner, reviewed six-word `0x1187/6`/mode writes with readback and
   audit; no cloud dependency; separate configuration/authorization from
   Viewer; capability probe per device/firmware.
3. **State/observer:** sign/unit normalizer, freshness/qualification, branch
   estimator with settle/dwell, bounded local plant slope/offset identification
   from `sofar`-reported data; report uncertainty and infeasibility.
4. **Policy:** explicit user policy (import budget/min charge/Pareto choice),
   no false independent-axis claim; deadband/hysteresis/slew/dwell/write
   endurance; safe fallback on constraints/saturation/fault/comm loss.
5. **Supervision/observability:** shadow mode first, audit/readback history,
   drift/energy-residual diagnostics, manual override, operator alerts;
   independent calibrated AC/PCC + DC metering required before any physical
   energy-balance/zero-grid acceptance claim.

Open physical blockers remain: Bup post-trigger zero-PV behavior, zero-PV
Q/PF active coupling (only small PF/Q commands tested), V120/V112 extended
Passive/P4/P5/scheduler/SVG firmware authority (see §9.27 static report),
whether `0x1184` reads reset timeout, NVM wear of Passive registers, and
independent metering.

## 7. Validation

```bash
python3 research/models/adaptive_ems_controller.py --scenarios
python3 research/models/test_adaptive_ems_controller.py
python3 research/measurement/analyze_ari_manual_dec22.py --help
python3 research/measurement/test_ari_manual_dec22.py
bash research/verify_research.sh --all
```
