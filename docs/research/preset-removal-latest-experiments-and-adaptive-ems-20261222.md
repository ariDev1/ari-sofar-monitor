# §9.27 Preset removal, latest ARI/Labor experiments, Passive/SVG firmware authority and offline adaptive EMS design (2026-12-22)

**Status:** completed offline research/publication increment on branch
`research/external-energy-management`. **No physical command, automatic
experiment, production restart/deployment, firmware change/downgrade,
gateway/configuration change, capacitor/load change, authorization-file
creation or Emonio use occurred in §9.27.** Production was observed at
`edad8588d824d265959f113b2e0e25eddc1c2ba8` (deployment
`20261222T175311Z-edad8588d824-69c9eaf3bb33-e3aa2b`); the final commits from
this increment are research/application code publications only and were not
deployed. Raw/private evidence remains outside Git.

## 1. Preset removal and lean Inverter Control restoration

At the owner's direction both experimental charging presets
(`activate_100w_charging` and `historical_100w_charging`) were removed from
runtime code, state, API, UI and preset-exclusive tests:

* Deleted `src/ari_sofar/control/presets.py` (822 lines) and
  `src/ari_sofar/control/research_record.py` (859 lines); removed all preset
  imports, catalog/execution state, conflict/apply guards, activation/cancel
  orchestration, background runner/supervision thread and local
  `control-research-records/` writer from `control/interactive.py` (2,202
  lines removed from the file); removed the five preset HTTP routes and
  handlers from `control/api.py`; removed preset exports from `api.js`; removed
  the compact preset bar/preview/confirm/execution/outcome UI, state, listeners,
  handlers and 400 ms preset refresh timer from `inverter-control.js` (450
  lines removed) and its CSS (79 lines); deleted the four preset test suites
  and added focused removal/historical-audit regression tests. Net application
  code reduction is 4,463 lines (4,472 deleted / 9 added); preset-exclusive
  tests deleted 2,154 lines and 94 lines of removal regressions were added
  (combined net ~6,600 lines), with no new runtime dependency, polling loop or
  background task.
* The local `control-research-records/` directory was moved outside Git to
  `.private-evidence/preset-control-research-records-moved-20261222` before
  removal; all preserved evidence and offline research tools/reports remain.
* Preserved unchanged: manual Inverter Control (short-lived authorization,
  propose/review/apply, mode 0/3, six-word Passive Gdes/Blo/Bup, extended
  opt-in scope still hidden/not offered, AC regulation Q/PF/active limits,
  feed-in limitation, remote on/off, snapshots, preflight/BMS/fault/freshness
  checks, immediate readback verification, Restore & finish, audit chains,
  charts, monitoring/diagnostics, System/Activity Log, measurement history),
  general EMS shadow/research recording, offline measurement/firmware tools
  and immutable historical audit compatibility.
* Historical `interactive_control_preset_*` audit events remain readable
  through the retained Activity Log/System Log mappings; historical preset
  reports were annotated as preserved research records rather than active
  features. Backend/browser checks confirm no preset module/route/state field
  or UI element remains while manual workflow tests pass.

## 2. Evidence preservation and latest experiment reconstruction

Two SHA-256-verified private bundles now cover 2026-12-22 14:34–18:23 UTC for
both inverters (raw telemetry, audit/System Log SQLite copies, recovery/API
state and notes; no credentials/configs):
`latest-manual-experiments-20261222T20261222T175123Z` and
`latest-manual-experiments-20261222T20261222T182332Z-post-edad858`. ARI
preserved 15,366 unique cycles (14:34:27–18:23:32 UTC), Labor 13,189
(14:34:27–18:23:44 UTC). Audit snapshot: 100 sessions/560 physical command rows
overall; **2026-12-22 has 20 sessions (19 ARI, 1 Labor), 225 physical commands,
225/225 immediate readback matches; 19 sessions ended after physical
restoration and one ARI session remained `in_progress`** (`3e9180ff…`,
started 18:09:38; mode 3 / Gdes −100 / Blo 50 / Bup 400 persisted through the
18:23 auxiliary readback; restoration outstanding at the evidence cutoff). The
two earlier non-match rows are 2026-12-17 Modbus exceptions with no
transmission. No production/device session was touched; the ongoing session
was not investigated beyond the read-only preserved snapshot.

### 2.1 Sessions 15:37–17:49 UTC (pre-edad858 manual experiments)

All commands below were FC16 acknowledged and immediate-readback verified;
settled means from `analyze_ari_manual_dec22.py` (5 s guard where interval
≥12 s; short ramp stages flagged).

* **State-dependent Passive trigger and post-trigger 1:1 Blo tracking** were
  reproduced repeatedly. Direct high-Blo commands triggered at observed Blo
  240/250/300/320/321/323/350/400 depending session/state (pre-trigger
  low branch remained ~0–28 W battery, raw PCC ~−40…−60 W, independent of Blo
  50–209 and Gdes −200…+103). After trigger, battery tracked Blo to 10 W
  quantization: e.g. `ab565286` Blo250→350→150→100→0; `f6ba5c68` Blo321→100→180;
  `64353940` Blo350→150→100→50→0; `f0bbf6ca` Blo323→100; `8f3554d5` Blo350→150→100
  (with LOAD changing from ~180 to ~240 W mid-session); `59bdd153` Blo300→100;
  `15954eab` Blo250→100→110→50; `c1ccb248` Blo240→50→0→90; `94eafa36`
  Blo350→100→120→50.
* **Post-trigger zero-PV Gdes sweeps** (new decisive evidence; prior §9.22–§9.26
  left this unresolved): e.g. `ab565286` at Blo150 Gdes +154/−50/−150 gave
  battery 150 W, inverter −129/−124/−129 W, raw PCC −200 W exactly all three;
  `f6ba5c68` at Blo180 Gdes −65/+100 gave battery 180 W and PCC −228.8/−225.0;
  at Blo100 Gdes +100/+150 gave battery 100 W, PCC −148.7/−144.4;
  `64353940` Blo100 Gdes −100/−72/0 gave battery 100 W, PCC −150.4/−150.0/−150.0;
  `59bdd153` Blo300 Gdes 0/−100 gave 300 W, PCC −351.5/−345.7; `15954eab` Blo50
  Gdes −50/−100/−150 gave 50 W, PCC −102.7/−100.6/−100.7; `c1ccb248` Blo90
  Gdes −150/+150/0 gave 90 W, PCC −151.6/−147.7/−146.7; `94eafa36` Blo50
  Gdes 0/−412/−500 gave 50 W, PCC −104.4/−114.6/−111.0 (scatter within ~10 W
  quantization/residual scatter).
* **Labor Passive 50 W comparison** (`45dbaec1`, 17:38–17:40 UTC): mode 3,
  Gdes 0/Blo 50/Bup 400 held 65 s: reported battery mean 45.76 W (median 40 W;
  current 0.123 A × 405.2 V ≈49.8 W), inverter −31.97 W, raw PCC mean −6.06 W
  (median 0, range −20…0), LOAD 209.1 W, PV 0 W, residual ~13.7 W (last 30 s
  tail battery 43.7 W, inverter −30.0 W, raw PCC mean −2.67 W/median 0);
  Gdes −100/Blo 50 held 28 s: battery 46.8 W, inverter −30.8 W, raw PCC 0.0 W
  exactly, LOAD 205.8 W, residual ~15.7 W. This is a SOFAR-reported Labor
  near-zero-PCC ~46–50 W charging point (no independent meter), contrasting
  ARI triggered Blo50 raw PCC −104.5 W import.
* **Other controls:** negative Blo −151 (`ab565286`) produced a transient
  discharge (battery −150 W peak, inverter up to +180 W, raw PCC +90 W export)
  that decayed/oscillated within ~17 s, not a stable −151 W track. Remote
  on/off `[0]` (`ca9bd353`, 32 s) stopped battery/inverter operation (settled
  median 0 W, raw PCC ~−10 W; one transition cycle showed −340 W battery
  /+260 W inverter spikes), operational stop only, not isolation. Feed-in
  `[1,0]` (`b6ccf8b1`, PV 0) changed Self-use from battery ≈−50 W/inverter
  ≈+86 W/raw PCC ≈+9 W (after restore `[0,0]`) to battery ≈−4.7 W/inverter
  ≈+29.9 W/raw PCC ≈−40.6 W; mode-1/limit-0 and PV=0 effect semantics remain
  unresolved/confounded. Remote Q/PF (`df23f97a` flags 2/3 Q raw 11; `b6ccf8b1`
  flags 6 PF raw −50/50/1/−100; flags 7 active limit raw 0/10 + PF −100) were
  zero-PV reported Self-use: reported reactive ~+105 var (PF raw −50) / ~−108
  var (raw +50) / ~−123 var (raw 1) / ~0 var (raw −100) and reported PF
  ∓0.70/0.70/0.70; active limit raw 0/10 did not zero ~60–70 W inverter
  output (semantics/priority unresolved); no clean active-grid axis was shown.

### 2.2 Post-edad858 sessions (17:50–18:23 UTC cutoff)

| Session | Window UTC | Outcome | Key settled observations |
|---|---|---|---|
| `e1a69fb2` `activate_100w_charging` execution | 17:58:23–18:01:53 | ended after exact restoration | Mode3 (17:58:28), schedule −100/350/400 (17:58:30), 150 (17:58:35), 100 (17:58:40); 350/150 stages only ~5 s each (transition means battery 267.5/200 W; full settling not achieved), final Blo100 held 192 s: battery 100.0 W, inverter −75.26 W, raw PCC −152.21 W, LOAD 248.1 W, PV 0, residual +24.76 W. Schedule 0/0/0 18:01:52, mode0 18:01:53 |
| `586fe4c4` `historical_100w_charging` execution | 18:02:10–18:09:27 | cancelled in long 150 W hold; ended after exact restoration | Mode3 18:02:19; low-branch Gdes 0/+103/−63/−100 at Blo166 (battery 14.4–20.3 W, PCC −53…−58 W) and Blo200 (22.9 W); activation Blo350 18:04:21 (battery 350.0 W, inverter −317.3 W, PCC −400.0 W); Blo150 18:04:37 held 288.4 s (150.0 W, inverter −127.9 W, PCC −203.3 W, LOAD 241.3 W) until operator cancel 18:09:09/17; no final 100 W stage; restore schedule 18:09:25/mode0 18:09:27 |
| `3e9180ff` manual Passive/Gdes exploration | 18:09:38–active at cutoff | **in_progress**, restoration outstanding | Mode3 18:09:41; low-branch sweeps at Blo50/100/150/170/200 with Gdes 0/−50/−100/−200 and Bup100/400 (battery 15.7–21.6 W, PCC −55…−60 W); Blo300 18:14:35 triggered (ramp mean 286.7 W, PCC −309 W); Blo100 18:14:44 settled 100.0/−78.95/−152.63 W; Blo50 18:15:02 held 510 s settled 50.0 W, inverter −29.65 W, raw PCC −104.49 W (import ~104.5 W), LOAD 240.2 W, residual +20.35 W. Last audited state mode3 schedule −100/50/400 persisted through 18:23; no restoration in preserved evidence |

## 3. Extended Passive / scheduler / P4/P5 / SVG static firmware authority

Full addresses and negative findings are in
[passive-mode-registers](passive-mode-registers.md) §9.27,
[remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md)
§9.27 and `ari-labor-internal-power-regulation-dc-bus.md` §9.27. Summary:

| Question | V120005 2025-04-14 (2026-05 BDU identical hashes) | V112351 | Evidence class |
|---|---|---|---|
| Passive readback | `0x28cec` fills only `0x1180–0x118C`; `0x118D–0x11BF` zero-buffer residue | `0x2828e` same | Static read; extended fields **absent** |
| Accepted Passive writes | `0x1184/2` timeout/action (NVM), `0x1187/6` Gdes/Blo/Bup (mode byte=3, no range/`Blo≤Bup` check, RAM-only no NVM write), `0x1189/4` Blo/Bup forcing Gdes=0 | `0x21fb0` same starts/gate/precondition; RAM bases differ | Static write; physical effects unproven |
| `0x118D/F`, `0x1191–0x11A9` scheduler | No handler/readback/consumer; no `Gdz` strings; V120 `Scheduled` is EV-charger menu | Same absent; no `Scheduled` string | **Unsupported/absent** in these builds regardless of Remote3 mask or generic V1.41/1.43 text; `0x11A9` has no runtime authority |
| P4/P5 vs Gdzup/Gdzlo | P4/P5 = DS payload `0x3C6@06/@08` parsed by `0x8C5E8`, consumed by DS `0x87BA5`; populated by other ARM handlers (e.g. peak-shaving `0x1130`), Passive write sends zeros | Same DS consume (`0x8DC73`/`0x88507`), different addresses | **Internally consumed**, not Gdzup/Gdzlo; no `0x118D/F` link |
| Other ARM→DS/DM paths | B2/00 builder `0x37A54` sends `[Bup,Blo,Gdes,P4,P5]` from runtime record `0x4000C74`; `0x1130/4`, `0x113A/2` (V120 only), `0x1144/3`, `0x1146/1`, TOU/timed mode handlers populate control frames; proto-2 `0x20` builder `0x2966C` sends bias/purchase/meter to DM | V112 equivalents; no `0x113A` handler; mode handler rejects >6 vs V120 ≤8/helper 0–7 | Static write/consume; physical effect unresolved |
| Real TOU/timed rules | `0x1111` (width 1/15, 4-slot NVM table) and `0x1120` (width 1/16) handlers consumed by mode1/2 handlers | Same separate handlers | Internally consumed; distinct from absent Passive scheduler |
| Passive timeout/watchdog | `0x1184/2` action ≤1 persists timeout/action; mode3 `0x2730C` checks timeout/action; action1 restores previous mode, action0 clears record; `0x27710` watchdog arms only mode3 + nonzero expired timeout | `0x26968` equivalent | Static consume/write; seconds/tick/physical fallback unresolved; stored 0/0 disabled |
| Remote `0x1105–0x110B` | ARM `0x238FC` accepts contiguous start 0x1105–0x110B width 1–7, forwards 7 words to DM, no bitmask validation, no NVM write; DM `0x8FF66` consumes **flag bits 0–2 only**; bits 3/4/5/8 unreferenced | `0x22370` / `0x8F571` same bit processing | Bits 0–2 statically consumed; bits 3/4/5/8 **not consumed in inspected path**, physical effect unresolved |
| SVG (`0x1105` bits 3–5/8, `0x110C`) | No SVG consumer found in inspected path; `0x110C` mask-unsupported | Same | **Excluded/not confirmed**; generic G3 docs not proof; never write bits 3+ |
| `0x1038` exception 4 | Handler exists; retries downstream `0x82` handshake up to 3 times then maps failure to exception 4 | Equivalent wrapper | Consistent with handshake failure, exact hardware cause unresolved |
| `0x1023/2`, `0x1069`, `0x106A/2`, `0x1104/1` | Handlers exist/persist as documented; `0x1104` writes AA/55 into remote record; downstream behavior unresolved | Same handlers (V112 differences in helpers) | Static write; physical/active DS role unresolved except bias → DM reporting |

## 4. SVG investigation: confirmed vs excluded

* **Excluded from supported/commissioned control:** V120005/V112351 inspected
  firmware has no SVG handler/consumer for `0x1105` bits 3/4/5/8; `0x110C` is
  mask-unsupported; no zero-PV/battery/grid requirement, grid-code dependence
  or interaction with Passive/Self-use/Q/PF/per-phase/DC-bus can be established.
  ARM accepts/forwards raw words, and DM only consumes bits 0–2 in the inspected
  path; bits 3+ must never be physically written, and generic G3 docs are not
  V120005 proof. Existing reviewed `0x1105/5` bits 0–2 remain the only command
  surface; our manual PF/Q observations are reported telemetry only.
* **Confirmed consumer surface:** only flags bits 0 (active), 1 (reactive
  enable), 2 (Q vs PF mode) reach DM helpers/RAM fields in the inspected path;
  physical downstream control-loop effect remains partly unresolved.

## 5. Updated controllability and internal regulation model

* **Reported operating law (zero-PV post-trigger Passive):** battery ≈ Blo
  (slope 0.9996 ± 0.0007 over 67 intervals ≥12 s; exact to 10 W quantization),
  inverter ≈ −(slope ~0.99), raw PCC ≈ −(52–58 + ~1.0·Blo). State-dependent
  pre-trigger low branch (~0–28 W battery independent of Blo/Gdes) versus
  post-trigger tracking is confirmed across all manual sessions.
* **Post-trigger Gdes sensitivity now measured null:** 15 session/Blo/load-matched
  groups (36 intervals), 10 groups/25 intervals with span ≥100 W: battery
  slope exactly 0.0000; within-group inverter slope +0.0069 ± 0.0091 W/W; raw
  PCC slope +0.0044 ± 0.0096 W/W (no practical/statistically distinguishable
  effect; ≤~4 W typical, ≤~10 W at Gdes −500 W, all within quantization/residual
  scatter). Gdes did not lift output toward Bup. Bup was constant 400 in
  post-trigger intervals, so Bup post-trigger zero-PV remains unmeasured.
* **Q/PF/limits/feed-in/on-off:** zero-PV small-value Q/PF tests show reactive/
  current/PF changes without a clean active grid/charge decoupling; active
  limit raw 0/10 did not zero output in the tested state; feed-in mode 1/0
  changed dispatch with PV 0 but semantics/priority unresolved; remote on/off 0
  stops operation only; negative Blo is transient/not stable. No supported
  zero-PV two-axis (independent charge and grid exchange) authority exists at
  reported-telemetry level. With independent calibrated metering still absent,
  physical energy balance and any zero-grid claim remain unproven; classification
  for command authority remains insufficient/coupled (no independent axis), with
  physical-meter validation still open.
* Existing `simulate_ds_passive.py` equations remain applicable; P4/P5 are
  confirmed DS inputs from non-Passive ARM handlers, not Gdzup/Gdzlo, and
  passive `0x1187/6` writes zero P4/P5. Offline model and expected outputs were
  not altered; new evidence/model artifacts are the manual analyzer and
  adaptive EMS controller described below.

## 6. Professional EMS review and offline adaptive controller

Public review of evcc, OpenEMS, HA official SOFAR / ha-solarman / SolaX-modbus,
SofarSolar MQTT, Victron ESS, Loxone, Solar Manager and GbbOptimizer (details
and URLs in
[professional-ems-adaptive-controller-20261222](professional-ems-adaptive-controller-20261222.md))
shows that professional systems keep the inverter's internal fast loop, use
mode/window changes with change-only low-rate writes, enforce single-owner/
watchdog/lease and explicit fallback (including fail-to-zero/infeasible
handling), prioritize BMS/battery/manual protections above optimization, and
use deadbands/hysteresis/filters/ramps and write-endurance budgets. None of the
reviewed public systems demonstrates an independent SOFAR zero-PV two-axis
authority beyond Passive schedule/window behavior.

Offline model `research/models/adaptive_ems_controller.py` (not integrated in
Viewer/runtime; standard library only) implements freshness/quality observer,
safety/interlock/manual override, Passive branch classification, conservative
budget-constrained Pareto policy, deadband/hysteresis/slew/minimum-dwell/write
endurance and explicit safe-fallback/commissioning-probe gating. Synthetic
scenario results (SOFAR-reported profiles only; no Emonio):

* ARI-like budget 180 W: 2 writes, final Blo 100 W, sustained ~97.7 W,
  mean/max import 147.7/150 W, 0 over-budget cycles.
* Labor-like anchored profile budget 60 W: 2 writes, final Blo 90 W, sustained
  ~87.7 W, mean import 38.2 W (Pareto frontier shows observed Blo50 point at
  50 W charge / 0 W synthetic import; slope extension labelled synthetic).
* ARI-like budget 0 W: no writes, explicit positive-charge infeasibility
  (baseline ~52 W import); post-trigger low-branch scenario refuses automatic
  repeated trigger probes (mode write only); explicit operator-gated 300 W
  probe shows the unavoidable probe overshoot/ramp (6 writes, final 100 W,
  peak 350 W import) confirming activation must stay supervised/commissioned.
* Noise ±20 W over 3,600 s: 3 writes (≤6/h cap), 0 over-budget cycles; fault,
  communication loss and manual override produce immediate safe fallback/
  yield behavior. Offline parity: read-only shadow replay classified 175 ARI
  intervals (93 post-trigger tracking, 46 low branch, 7 transition, 4
  Self-use, 14 mode3 entry, 11 other interventions; observer agreement
  125/146 passive) with no action applied.

## 7. Recommended production architecture (design only)

Layered safety kernel (BMS/inverter/faults/independent electrical protection/
lease/watchdog/manual ownership) → local SOFAR read/command adapter
(single-owner, six-word atomic writes, readback/audit, capability probe per
firmware) → observer/normalizer (freshness, signs, branch estimation with
settle/dwell, bounded local slope/offset identification) → explicit Pareto/
budget policy (no false independent-axis claim; deadband/hysteresis/slew/dwell/
write budget; infeasible → conservative/stop) → observability/shadow validation
and independent calibrated metering before any physical energy-balance claim.
Not implemented or integrated in Viewer; any future physical control requires
separate explicit authorization, watchdog validation, gateway/configuration
work and deployment.

## 8. Single most promising next physical experiment (if separately authorized)

**Synchronized independent calibrated AC/PCC (including native CHINT on the
inverter GRID branch) and DC battery shunt/clamp metering during one already
supervised, authorized zero-PV ARI Passive charging hold** (e.g., Blo 50 or
100 W settled ≥5 min), optionally with one nested supervised Bup=Blo versus
Bup=400 comparison if the same authorization permits. This directly closes the
missing physical energy-balance/phase-angle boundary and tests the only
remaining zero-PV command-axis unknown (Bup) without a broad setting sweep.
No such experiment was performed or authorized in §9.27; no automatic
physical control, no Emonio data and no deployment are proposed.

## 9. Validation / publication

* Selected application tests (software cleanup): `tests/test_control_presets_removed.py`,
  `tests/test_interactive_control.py`, `tests/test_multidevice_control.py`,
  `tests/test_control_profiles.py`, targeted browser
  `tests/test_interactive_control_browser.py::test_integrated_control_quantitative_criteria_workflow_and_warning_hierarchy`
  (manual workflow preserved; preset modules/routes/state/UI absent; historical
  audit mapping readable). `compileall`, full compile checks and
  `git diff --check` run before publication.
* Focused research validation: `research/measurement/test_ari_manual_dec22.py`,
  `research/models/test_adaptive_ems_controller.py`,
  `research/verify_research.sh` (including preserved-evidence manual analyzer
  and shadow replay assertions), all passed offline; no physical command,
  restart or deployment.
* Commits: software preset cleanup and research/docs publication are separate
  logical commits pushed to `research/external-energy-management`; production
  remains at `edad858…` and was not deployed/restarted.
