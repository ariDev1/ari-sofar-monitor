# Comprehensive control-restriction audit — 2026-12-23

Status: read-only audit of repository baseline
`4fd87f7` on `research/external-energy-management`, plus one read-only `GET`
inspection of the local running service's control-state API on 2026-12-23.
No application code, configuration, gateway rule, service, database, firmware,
device, capacitor or load was modified. No physical command was transmitted.
No new experiment was run. Raw evidence, credentials and firmware binaries
remain outside Git.

Evidence classes follow [`research/METHODOLOGY.md`](../../research/METHODOLOGY.md):
manufacturer documents (**DOC**), static firmware analysis (**STAT**),
verified readback/measurement (**READ**), physical command/readback records
(**PHYSICAL**), deterministic offline models (**OFFLINE**), and source/git
inspection (**CODE**). A static path is not proof of physical electrical
effect; a missing commissioning record is not proof of unsupported firmware.

Machine-readable source-limit inventory and cross-layer checks:
`research/measurement/control_restriction_inventory.py`; synthetic checks:
`research/measurement/test_control_restriction_inventory.py`.

## 0. Executive summary

**1. How many restrictions did we introduce ourselves?**
The 38-row restriction matrix below has **26 entries whose primary
classification is self-introduced software/research policy or evidence gap**:
15 historical commissioning precautions/research-policy limits (**C**), 7
confirmed software defects/obsolete assumptions/contradictory validation
(**D**), and 4 insufficient-evidence fail-closed restrictions (**E**). The
other 12 entries are manufacturer/firmware requirements or genuine
measurement/electrical/restoration protections (**A/B**) that should remain.
Several of the 26 have an additional C or D co-classification (for example
the Passive envelope is primarily conservative C but also unnecessary D for
present-day research). The count is of restriction decisions, not source-code
locations or validation lines; the same limit appears in several layers.

**2. Which restrictions are unnecessarily limiting research?**
Highest-value self-imposed constraints are:

* the Passive `Gdes -500..400 W`, `Blo -200..400 W`, `Bup 0..400 W` envelope
  and the duplicate `±500 W` authorization/gateway cap;
* coupling manual control bounds to EMS shadow limits, including the
  **1 W `default_disabled_config` fallback**, which would silently reduce
  Passive bounds to `±1 W / 0..1 W` and feed-in to `0 W` whenever the service
  is started without an EMS config;
* applying AC `0x1105/5` Q/PF/active limits, feed-in limitation and remote
  on/off **only in Self-use**, although inspected firmware handlers have no
  such mode gate; this prevented zero-PV Passive+Q/PF and export-limit
  combinations that matter to the capacitor/reactive/charging investigation;
* hard-coding Peak Shaving Mode 4 to the literal ARI identity
  `inverter_home/V120005/01.36` in four layers and blocking Labor even though
  V112351 implements `0x1110=4`, the `0x1130/4` handler and the Mode-4 runtime
  builder;
* requiring stored thresholds inside `100..65535 W` before even selecting
  Mode 4, although firmware accepts Mode 4 with `[0,0]`/`[0,100]` and the
  operator already selected it on the Labor LCD;
* keeping the obsolete extended `0x1187/10` control path in firmware
  profiles/code despite static evidence that `0x118D/0x118F` have no readback
  handler, write handler or runtime consumer in either installed build;
* withholding firmware-present TOU/timed modes 1/2, watchdog `0x1184/2`,
  ramp/response `0x110A/0x110B`, feed-in mode 2 and Unbalanced Support
  `0x1038` because evidence/commissioning is incomplete.

**3. Which restrictions could explain previous experimental results?**

* **Demonstrated not causal for the ARI 320–350 W charging activation:** the
  historical commands used Blo 320/330/350, Bup 400 and Gdes 0/−100, all
  inside the software envelope. The activation threshold is firmware/DS
  state-dependent; no software bound blocked it.
* **Demonstrated not causal for the ~10 W pre-trigger ARI low-power state or
  its difference from Labor ~44–50 W:** software permits Blo 0..400, Gdes
  −500..400 and Bup 0..400, and physical readbacks match. The divergence is
  in V120/V112 DS helper/factor/channel-state behavior and hidden runtime
  state, plus 10 W telemetry quantisation/residual.
* **Demonstrated not causal for the null post-trigger Gdes sensitivity in
  the tested −500…+154 W range:** those points were inside the software
  envelope and verified writes. Software did, however, prevent testing
  post-trigger Bup above 400 W and charge above 400 W, and prevented Q/PF or
  feed-in controls while in Passive mode.
* **Possibly causal/limiting (hypotheses requiring commissioning):** Bup
  binding/activation above 400 W was never explored; high-Blo/high-charge
  above 400 W was never possible; Q/PF+Passive and export-limit+Passive were
  impossible through the Viewer; ARI/Labor Peak Shaving via the Viewer was
  blocked by the ARI identity/gateway/threshold gates; Labor's LCD-selected
  Mode 4 and its `[0,0]→[0,100]` conditional non-engaging state could not be
  compared with synchronized Viewer readback. The 1 W EMS fallback did not
  affect recorded 400 W experiments (proving a larger EMS config was
  loaded), but would severely constrain any deployment/restart that lost the
  EMS config.
* **Capacitive LOAD/Self-use reproduction:** not caused by a charging bound;
  Viewer has no capacitor/load switching, Self-use schedule write or
  per-phase active setpoint. Labor Phase C occurs in autonomous Self-use 0.

**4. Which restrictions should be addressed first?**

1. **P0 confirmed software defects:** decouple manual bounds from EMS shadow
   limits (remove the 1 W fallback trap); remove/mark unsupported the obsolete
   extended `0x1187/10` firmware-profile/UI path; eliminate hard-coded ARI
   identity from mode-4 capability/preflight/gateway validation in favour of
   generic per-device commissioning evidence; remove duplicate/contradictory
   validation (stale `-200 W` doc, extra `0x118D/4` mask requirement for
   six-word writes, legacy 50 vs active 30 command budgets, mode-4 UI ready
   vs backend-unavailable mismatch).
2. **P1 evidence-based reconsideration:** raise the Passive experimental
   envelope in stages with BMS current preflight retained; allow firmware-
   present `0x1105/5`, `0x1023/2`, `0x1104/1` in Passive/Peak under explicit
   per-combination commissioning/opt-in rather than blanket refusal; permit
   Mode 4 observation with observed `0/0` thresholds without NVM writes.
3. **P2 commissioning:** Labor Peak Shaving (synchronized FC03 readback,
   Labor gateway rules, Labor-specific commissioning evidence and restoration
   decision); AC-control-combination commissioning; Unbalanced Support
   exception-`0x04` root cause; watchdog timeout/action and ramp/response
   semantics; TOU/timed mode 1/2 rule-table acquisition.
4. **P3 retain:** exact FC16 allowlists, short-lived authorization/scope
   binding, fresh measurement/fault/BMS current preflight, immediate readback
   verification, no automatic retry, ordered exact restoration, Q/PF mutual
   exclusion, mode-3 schedule prerequisite, Peak atomic block/manufacturer
   range, EMS shadow-only separation and measurement integrity.

**5. What additional inverter capabilities have we overlooked or not yet
commissioned?**

* firmware-present **TOU mode 1 and timed mode 2** with `0x1111`/`0x1120` and
  rule tables `0x1113–0x112F`;
* firmware watchdog/fallback **`0x1184/2`** (persisted timeout/action);
* seven-word **`0x1105–0x110B`** block including active ramp `0x110A` and
  reactive response `0x110B` (ARM accepts widths 1..7; only five words used);
* feed-in **mode 2** (ARM accepts first word `≤2`; documentary semantics
  unresolved);
* **Unbalanced Support `0x1038`** (handler exists; one write got exception
  `0x04`, likely downstream handshake rather than missing handler);
* static ARM handlers **`0x113A/2`** (V120 only), **`0x1144/3`**,
  **`0x1146/1`** and firmware-accepted mode values **5–8** on V120 (V112
  rejects `>6`), documentary meanings unresolved;
* **Labor Peak Shaving Mode 4 and `0x1130/4`**, firmware-implemented on
  V112351 but software/gateway/commissioning-blocked;
* internal DM/PCC controls `0x1069` bias and `0x106A/0x106B` purchase limit
  (firmware-handled; mask-unsupported and not a verified DS battery-law
  axis — do not use as a substitute for measurement or charging control);
* the already-implemented `0x1189/4` overlapping Blo/Bup start (forces
  Gdes=0) is redundant with `0x1187/6`, not a missing capability.

## 1. Read-only production inspection (effective current state)

A read-only `GET` of `/api/v1/ems/devices/{inverter_home,inverter_lab}/control`
on 2026-12-23 produced the following effective configuration (no session, no
authorization file, no write):

| Field | ARI (`inverter_home`, V120005/01.36) | Labor (`inverter_lab`, V112351/01.08) |
|---|---|---|
| `control_allowed` / transport | true / `remote_rtu`, gateway channel `inverter_1` | true / `remote_rtu`, same gateway channel configuration |
| Effective commissioned commands | `operating_mode`, `passive_schedule`, `remote_power_block`, `feed_in_limit`, `remote_on_off` | same five; no ARI evidence inherited |
| Allowed operating modes | `[0, 3]` | `[0, 3]` |
| Public schedule bounds | `Gdes -500..400`, `Blo -200..400`, `Bup 0..400` W | same |
| Extended `0x1187/10` | `available=false`, `offered=false`, semantics false, gateway rule missing | same |
| Peak Shaving | `software_implemented=true`, gateway rule `0x1110 [0,3,4]` and `0x1130/4` present, but `peak_shaving_thresholds` not commissioned and class-B device acceptance absent → `peak_shaving_mode` offered=false, `writes_available=false` | gateway `0x1110 [0,3]`, no `0x1130/4` rule, peak command not commissioned → offered=false |
| Feed-in / remote on/off | gateway verified, gateway-capability available/offered true; not active authorized | same (physical verification absent, not inherited) |
| Peak actual/readback in that GET | missing/stale (`None`); preserved evidence documents persisted `[0,0,0,0]` | missing/stale (`None`); preserved evidence documents persisted `[0,0,0,0]` |

This confirms that the **current effective Passive envelope is the reviewed
one**, not the 500 W/2000 W example values; the 500 W local EMS config does
not tighten the reviewed `400/200` envelope, while the 1 W fallback would.
It also confirms that current production does not offer extended scheduling
or Peak Shaving writes/mode 4, and Labor lacks the mode-4/peak gateway rules.

## 2. Complete control chain

All physical writes pass through the same layered pipeline; no generic write
route exists.

1. **Viewer UI** (`web/frontend/js/inverter-control.js`):
   `computePendingPlan()` builds ordered local steps; `applyPendingChanges()`
   / `executeApplyPlan()` send them one at a time. Bounds are displayed from
   backend payloads with hardcoded fallbacks (`scheduleBoundsFromSetup`,
   `scheduleProposalBounds`, Peak `100..65535`).
2. **Frontend validation**: `scheduleApplyReason`, mode-dependent plan
   validation, integer/non-empty checks, `Blo ≤ Bup`, inactive Q/PF/limit
   checks, Peak `100..65535`, feed-in modes `0/1` and 100 W step, exact
   authorization/session/preflight state. No transfer occurs on selection or
   slider input.
3. **HTTP API** (`control/api.py`): thin pass-through to
   `InteractiveControlManager`; no extra numeric validation at route layer.
4. **Backend proposal** (`control/interactive.py:propose`): integer/known-key
   validation, reviewed/EMS-clipped proposal bounds, atomic block checks,
   `Blo ≤ Bup`; it does **not** enforce active authorization bounds for base
   schedule/remote/peak (left to review/preflight), so API clients can get a
   proposal accepted then a non-executable review.
5. **Backend review** (`_command_review`): builds prepared command plans and
   sets exactly one executable target only for exact reviewed scopes; rejects
   mixed/unreviewed/multi-family changes, missing authorization scopes,
   capability/gateway/commissioning mismatches, and mode/ordering violations.
6. **Authorization generation** (`create_physical_authorization`): owner-only
   short-lived file, exact device/firmware/protocol/channel/FC16 identity,
   scopes/bounds clipped by EMS max limits, optional opt-in scopes, explicit
   confirmations, 1..30 commands, 1..10800 s (180 min) session, ≤11700 s
   (195 min) validity; updated 2026-12-23 from 7200/8100 s;
   restoration-only grant bound to captured snapshot.
7. **Device capabilities/commissioning** (`control/capabilities.py`,
   `operating_modes.py`, `devices.py`): exact firmware profile key, explicit
   `control_commissioned_commands`, capability masks, gateway probe and
   explicit per-device Peak acceptance; no evidence inheritance between
   devices. Both V120005/01.36 and V112351/01.08 profiles list all seven
   command families (including obsolete extended and peak threshold paths).
8. **Command planning/encoding** (`command/unbalanced_support.py`):
   exact FC16 block plans; high-word-first signed I32 for Passive fields,
   signed I16 two's-complement for Q/PF, U16/100 W for feed-in power, high-
   word-first U32 pair for Peak thresholds, scalar U16 for mode/on-off.
9. **EMS configuration** (`ems/config.py`, `ems/constraints.py`): disabled-
   by-default shadow research engine, limits 1 W fallback or local/example
   values, SOC/temp advisory constraints. `_theme_limit_values()` exports only
   the four power limits into manual control authorization/proposal bounds;
   SOC/temp are **not** manual command gates.
10. **Electrical/BMS preflight** (`command/unbalanced_support.py`): fresh
    PCC/inverter/battery/PV/DC-bus/state/fault/BMS measurements, grid-connected
    state 2, no active/unknown faults, BMS protection bits clear, capability
    mask support, persisted readback consistency; Passive additionally checks
    both dynamic and configured BMS current limits against `P/(V)`; no
    SOC/temperature numeric threshold from EMS is enforced on manual commands.
11. **Gateway rules and server** (`gateway/config.py`, `server.py`,
    `channels.py`): exact FC16 only, exact register/width/value/field bounds,
    owner-only token, rate/concurrency/replay limits, channel ownership,
    RS485 20 ms gap, bounded timeout, immediate FC03 readback, no retry.
12. **Inverter firmware**: ARM accepts/validates handler-specific blocks
    (some with no numeric range check), persists or keeps RAM, builds `B2/00`
    frames for DS or proto-2 frames for DM; DM/DS regulation and electrical
    response remain distinct (Section 5).
13. **Readback/restoration**: exact immediate readback match; mismatch →
    uncertain write reconciliation; no automatic retry; ordered restoration
    with remote block → feed-in → remote on/off → Passive schedule/mode →
    Peak class-A thresholds if applicable; class-B retains thresholds and
    restores mode only.

## 3. Restriction matrix

Legend: **A** documented manufacturer/firmware requirement; **B** genuine
electrical/battery/equipment/operational protection; **C** historical
commissioning precaution/conservative research policy requiring reassessment;
**D** unnecessary software restriction/implementation error/obsolete
assumption/contradictory validation; **E** insufficient evidence. Multiple
classifications are noted in brackets after the primary class used for counts.

| ID | Command/parameter; current restriction | Device | Enforcement layer; original justification | Firmware / manufacturer evidence | Class (confidence) | Research impact | Recommended action; required validation |
|---|---|---|---|---|---|---|---|
| R01 | Passive `Gdes` limited `-500..400 W` | both | Viewer, propose, authorization, gateway, EMS clip; early charging experiments `2af6438`, export extension `f234304` | Handler accepts signed I32 with no range check; DS no Gdes clamp; no manufacturer numeric envelope (`passive-mode-registers.md:322`, §9.14.8); Gdes null in tested states | **C** [D] high | Prevents testing grid target outside `-500..+400`; tested null range inside bounds | Decouple from EMS; Stage 1 `-1000..+1000 W` with independent AC/PCC/grid metering and export/import authorization; validation: proposal/auth/gateway/bench + supervised sweep |
| R02 | Passive `Blo` limited `-200..400 W` | both | same; progressive windows `cc54f54`, `2af6438` | Handler no range/order check; DS clamps Blo/Bup to ±88000 W; BMS preflight uses actual current limits | **C** [D] high | Caps discharge >200 W and charge >400 W; exceeds BMS dynamic/configured current only if preflight bypassed | Stage 1 `-500..+1000 W`, Stage 2 `±2000 W` after BMS direction/limit confirmation; keep BMS current preflight authoritative; validation: synthetic + supervised BMS/metered test |
| R03 | Passive `Bup` limited `0..400 W`; `REVIEWED_BUP_MAX_CHARGE_W=400` | both | same; original 100/200/300/400 W charging windows | same; Bup nonbinding/unidentified in tested 200–400 W; no manufacturer/wire limit beyond I32/DS±88000 | **C** [D] high | Blocks Bup-binding test above 400 W and charging above 400 W; likely limited exploration of ARI trigger/Bup interaction | Stage 1 `0..1000 W` (≈2.47 A at 405 V, below observed 2.66 A dynamic limit if direction confirmed), Stage 2 `0..2000 W`; validation: zero-PV post-trigger Bup sweep with independent DC/AC meter |
| R04 | Passive schedule writes only in verified mode 3 | both | backend preflight, review; auth mode gating | Firmware handler requires stored mode byte `==3`, else exception 1 (A, verified static) | **A** high | Correct; prevents rejected writes; entering Passive activates stored schedule so must set/restore schedule explicitly | Keep; no change; already tested |
| R05 | Passive `Gdes/Blo/Bup` are RAM-only/volatile, stored record survives mode switch in RAM and re-applies on Passive entry | both | firmware behavior; View explicit restore writes zeros | Static: no NVM write for Gdes/Blo/Bup; mode 0 overrides runtime with symmetric ±Pmax; mode byte/Timeout persist NVM | **A** high | Explains state persistence and need ordered restoration; write-endurance concern is lower than old assumptions | Keep explicit schedule restoration and restart-warning; update docs/tests if assumed EEPROM |
| R06 | `Blo ≤ Bup` ordering enforced everywhere | both | Viewer/backend/auth/gateway; community convention | Firmware handler does **not** check ordering; ordering is logical battery-window sanity/electrical protection | **B** [C] high | Safe; prevents inverted lower/upper window; no research loss for valid windows | Keep; no change |
| R07 | EMS local limits 500 W charge/discharge and grid import/export | both | `ems/config.py` local ignored config → `_theme_limit_values` → `_schedule_bounds` / feed-in max | Software research limits, not manufacturer; tracked example uses 2000/5000 W | **C** high | Production currently not tighter than reviewed `400/200` envelope; constrains future expansion and feed-in to 500 W | Decouple manual experimental envelope from shadow EMS limits; make operator configured research envelope explicit; validate presets |
| R08 | Disabled/missing EMS config falls back to 1 W all limits | both | `default_disabled_config()` → `_theme_limit_values()` → `_schedule_bounds`; feed-in max 0 W | Software defect/coupling; no device evidence; fail-closed but mis-scoped | **D** high | If config omitted at start, Viewer becomes `±1 W / 0..1 W`; could silently cripple manual research and be misdiagnosed as firmware limit | P0: separate manual control envelope from EMS config or return explicit "not configured" block; tests for missing EMS config, 500 W and 2000/5000 W presets |
| R09 | Gateway/authorization absolute `±500 W` schedule cap, wider than reviewed UI; frontend fallback duplicates; stale doc `Gdes [-200,+400]` | both | scope parser + gateway config validation; viewer fallback; docs | Firmware I32/DS ±88000 W; no manufacturer `500 W`; doc inconsistency `-200` vs `-500` | **D** [C] high | Allows hand-authored auth/gateway bounds outside UI; duplicate literals can drift and block/confuse expansion | P0: single source of bounds or generated validation; fix stale docs/frontend fallbacks; validation: negative/positive scope parser and doc check |
| R10 | Extended ten-word `0x1187/10` path still listed implemented in firmware profiles and code/UI, though withheld by `EXTENDED_PASSIVE_SEMANTICS_RESOLVED=False` and gateway rule absent | both | capabilities profile, command parser/codec, gateway optional rule, UI hidden | Static: `0x118D/0x118F` absent readback/write/consumer in V120005/V112351; Remote3 mask bits are not handler proof; P4/P5 are unrelated DS fields | **D** high | No current operating point withheld (absent firmware), but obsolete capability/UI/code creates false expectation and future deployment risk | P0: mark extended unsupported for installed profiles / remove from `implemented_commands`; ensure capability false independent of probe; test both firmware profiles |
| R11 | Passive watchdog `0x1184/2` stored `0/0` required; no executable write/scope/gateway rule; action 1 conflict and cadence unverified | both | Passive schedule preflight, no `exact_timeout` plan/scope/gateway; UI read-only action | Firmware accepts/persists timeout/action, arms mode-3 watchdog; V1.22 action1 restore previous vs V1.41/1.43 hold last; hardware fallback unverified | **C** [E] high | Prevents enabling communication-loss fallback; zero timeout preserves Passive setpoint after comm loss | P2: resolve action1/tick/cadence with manufacturer/bench; implement guarded atomic `0x1184/2` scope only after evidence; keep stored 0/0 until then |
| R12 | Base operating modes only `{0,3}`; TOU mode 1 and timed mode 2 not offered; modes 5–8 not exposed | both | authorization, review, UI, gateway; modes 0/3 manually commissioned; rules not acquired | V120 mode handler accepts ≤8 (helper 0–7), V112 rejects >6; ARM implements mode1/2 rule handlers `0x1111`/`0x1120`; manual describes TOU/timed | **C** [E] high | Major missing scheduling capability (time windows, charge/discharge rules) relevant to energy management tasks | P2: acquire/read-only rule tables `0x1111/0x1113–0x112F/0x1120`, decode offline model, then gateway/UI commissioning; keep unexposed until validated |
| R13 | Peak Shaving Mode 4 hard-coded to `inverter_home/V120005/01.36` in capability, preflight, plan builder and gateway config; Labor mode 4 unavailable | ARI offered only if acceptance; Labor blocked | `operating_modes.py:299-332`, `unbalanced_support.py:2383-2394,3502-3509`, `gateway/config.py:783-794`; original ARI-only commissioning decision `f510c19` | Firmware V112351 implements mode handler accepts ≤6 and `0x1130/4` + Mode-4 builder (STAT); Labor LCD selected Mode4, no synchronized FC03 readback | **D** [C] high | Blocks Viewer Peak Shaving/Labor testing; confuses missing Labor commissioning with firmware support | P0: parameterize device identity from commissioned capability/evidence (not literal name); P2 Labor commissioning & gateway `[0,3,4]`/`0x1130` rules; tests synthetic Labor identity |
| R14 | Mode 4 activation requires stored thresholds within `100..65535 W` | both | review/preflight/UI; prevents entering mode with observed `[0,0]` or Labor `[0,100]` | Firmware mode-4 builder accepts recorded thresholds; strict DS branches need `P4>100`/`P5<-100`, so 0/0 or 0/100 simply do not engage those branches (STAT); LCD observation consistent with similar Self-use | **C** [D] medium | Prevents observing firmware default/non-engaging Mode4 behavior and comparing LCD; blocks ARI/Labor mode4 before threshold commissioning | P1: allow mode-only explicit warning/observation with observed original thresholds, guaranteeing no threshold/NVM write and exact mode restore; supervised test with synchronized readback |
| R15 | Peak threshold bounds `100..65535 W`; V112 firmware accepts 0–99; exact 100 W allowed but firmware strict branch does not engage (`>100`) | both | Viewer/backend/auth/gateway; manufacturer V1.41/V1.43 vs V120 minimum | V120 rejects <100 and >655000; V112 rejects >655000, no minimum; strict branches `P4>100`, `P5<-100`; observed originals `[0,0]` | **A** [C/E] high | `100 W` misleading boundary; V112 `<100` and restoration zeros unresolved; manufacturer safe range sound for writes | Keep 100..65535 for general writes; label 100 W non-engaging; separate documented V112 restore/engineering path only after manufacturer/handler confirmation |
| R16 | Peak threshold writes disabled by default / require class-B acceptance + commissioned command + gateway + explicit scope | both (ARI acceptance) | `interactive.py:3949-3981`, preflight, devices config; persistent NVM cannot write original 0 on V120, class C | Firmware persists NVM, ACK-failure partial state, mode0 does not clear thresholds; original `[0,0]` restoration class C; class B accepted mode-only restore | **C** [B] high | Research Peak Shaving requires per-device operator decision/config/deployment; prevents accidental persistent NVM change | Keep default off; document exact per-device decision procedure; gateway/device deployment only with operator approval; validation synthetic bench + restoration |
| R17 | Peak threshold writes require verified Self-use and are refused in Mode4; firmware handler itself accepts Mode4 writes but immediate frame conflicts (`P5=+thr1`, fixed ±10/15/20 kW) with Mode4 runtime builder (`P5=-thr1`, scaled Pmax) | both | preflight `unbalanced_support.py:4343-4350`, software mode matrix, UI step | Firmware mode-independent handler; immediate vs runtime conflict verified STAT; NVM partial-state hazard | **C** [A] high | Prevents conflicting runtime frame; stricter than firmware rejection but justified by real firmware hazard; mode4 write physics unmeasured | Keep Self-use ordering until supervised mode4-write experiment proves safe recovery; document as ordering safety not firmware reject; validation: bench mode4 write/restore with fresh readback and recovery |
| R18 | `0x1134` grid-charge enable and `0x1135` backup SOC are mask-unsupported and never requested/exposed | both | capabilities/UI/preflight | Remote1 mask declares offsets 52/53 unsupported on both builds; V1.41/V1.43 describe fields | **A** high | Genuine device capability limit for Peak Shaving extensions | Keep blocked/not offered; no action |
| R19 | `0x1105/5` Q/PF/active limits apply only in Self-use; Passive/Mode4 refused by applicability matrix/preflight | both | `operating_modes.py:168-212`, `unbalanced_support.py:5278-5285`, UI; original Self-use commissioning policy | ARM accepts/forwards 5–7 words with no mode gate; DM consumes bits0–2; manual describes independent real-time block without Passive prerequisite; Passive interaction unmeasured | **C** [D] high | Prevents Q/PF/active-limit experiments in Passive/Peak, including zero-PV Q+Passive and export-limit combinations relevant to capacitors/coupling | P1/P2: explicit-per-combination opt-in commissioning with warnings, fresh readback and independent metering; don't blanket refuse indefinitely; validation: gateway bench + supervised combo tests |
| R20 | Remote block documented bounds: flags `0..7` (bits0–2), active export/import `0..1000`(0–100%), Q `-1000..1000`(±100%), PF `-100..100`(±1.00); Q/PF mutually exclusive; inactive fields blocked | both | scope/gateway/propose/preflight; command physically verified ARI Self-use; V1.43 export 1100 extension not allowed | ARM signed I16 no bit/range validation; DM consumes bits0–2; manufacturer full documented range; Q sign/base and electrical clipping unresolved; V1.43 1100 discrepancy | **A** [D/E] high | Bounds are full documented engineering range; Q/PF coupling/semantics still unknown; 1100 cap excludes one V1.43 output range | Keep bounds; evaluate V1.43 1100 only with installed-firmware evidence; validate Q/PF with independent meter |
| R21 | Seven-word `0x1105–0x110B` write path/ramp `0x110A`/response `0x110B` excluded; five-word block only | both | command policy/profile/proposal read-only | ARM accepts contiguous start width 1..7, forwards 7 words to DM, no NVM; `0x110A` units conflict (% rate vs Pn/min), `0x110B` downstream/response semantics unresolved; no current readback fully verified | **E** [C] medium | Blocks ramp/response tuning and investigation of dynamic command response; may affect transient/ramp experiments | P2: verify readback/units/DM consumers, add controlled 7-word scope/commissioning if manufacturer confirms; keep read-only until then |
| R22 | Feed-in limitation modes only `{0,1}`; firmware accepts first word `≤2`; mode2 blocked, mode3 blocked by firmware/software; mode conflict docs | both | command validation/auth/gateway/UI; conservative cross-revision resolution `8745ad5` | ARM handler width2/first word≤2 persists two words; `0x1023` docs 2021/V1.22 vs V1.41/V1.43 conflict (average/total/phase power); mode1/100 W physically tested ARI | **C** [E] medium | Prevents testing firmware-accepted mode2 (possible total/average-power behavior) relevant to export limitation/PV interaction | P2: manufacturer clarification/firmware experiment for mode2 semantics; keep mode2 blocked until then; mode3 firmware/software unsupported |
| R23 | Feed-in `0x1024` restricted to non-negative multiples of 100 W raw `0..32767` (0..3,276,700 W) | both | validation/auth/gateway; cross-revision signedness resolution | 2021/V1.22 U16×100 W vs V1.41/V1.43 I16×0.1 kW; nonnegative raw0..32767 numerically identical; firmware handler accepts width2 | **A** high | Prevents negative/ambiguous raw writes; full documented safe range preserved | Keep; document 100 W step and 0 W in mode1 literal ceiling semantics |
| R24 | Feed-in authorization max clipped to max EMS grid limit (currently 500 W → 500 W max; 0 W if fallback 1 W) | both | `interactive.py:2356-2370,6363-6380`; EMS coupling | Software research limit only; firmware representation supports much larger raw; physical test at 100 W | **D** [C] high | Caps export-limit experiments at 500 W, far below 3.27 MW encoding range and independent of actual equipment; blocks grid-cap research | P0/P1: decouple feed-in experimental cap from EMS shadow limits; Stage 1 `0..1000 W` nonnegative 100 W steps, expand with grid/meter validation |
| R25 | Feed-in limitation apply only in Self-use; Passive refused (`applicability_not_verified`); restore 0/3 allowed | both | `operating_modes.py`, preflight `unbalanced_support.py:3857-3867`, UI | Firmware handler no mode gate found; manual describes feed-in limit generally, no Self-use-only statement; interaction with Passive/PV unmeasured | **C** [D] medium | Prevents export cap during Passive charging/PV experiments; could alter grid import/export balance | P1/P2: explicit opt-in combination commissioning with independent grid/PV measurement; keep warning/readback; validate in Passive/Peak |
| R26 | Remote on/off apply only Self-use; Passive/Peak refused; explicit opt-in + fault162 warning | both | matrix/preflight `unbalanced_support.py:4860-4872`, authorization/gateway/UI | Firmware handler mode-independent/persists; no mode prerequisite found; ARI Self-use physical 1→0→1 verified with expected fault162; other devices/modes unverified | **C** [D] medium | Prevents operational stop/start from Passive/Peak; affects remote shutdown tests in other modes | P1/P2: explicit opt-in per-mode commissioning with fault162/restore checks; never electrical isolation; validate fault state/readback in each mode |
| R27 | Remote on/off `{0,1}` enum exact; operational stop only; fault162 allowed only during intentional stop restore | both | preflight/restore; physically verified ARI Self-use | Firmware writes 0xAA/0x55 to remote record/persists; manufacturer 0 off/1 on, V1.22 0x10A5 note is typo; ARI fault162 observed only stopped | **A** [B] high | Genuine safety semantics; must remain not electrical isolation warning | Keep; no change; retain audit/readback/restoration |
| R28 | Unbalanced Support `0x1038/1` blocked/uncommissioned/no Viewer editable control; physical 1→0 rejected exception `0x04` on ARI; Parallel `0x1035=0` required | both (raw 1) | inventory/preflight/UI; exception history; no commissioned evidence | ARM handler exists; exception4 consistent with downstream `0x82` frame/handshake retry failure, cause unresolved; manual per-phase current response, not active setpoint; no verified DS active-power consumer | **E** [C/B] medium | Missing phase-current compensation capability; relevant to capacitive/LO/unbalanced load research; not shown to explain ARI/Labor difference | P2: read-only gateway/diagnostic investigation of 0x82 handshake/0x1035/exception cause; do not blind retry; then supervised phase-current/LO commissioning with per-phase meter |
| R29 | `0x1069` PCC bias and `0x106A/0x106B` purchase control read-only/masked; no write path | both | mask/registry/restrictions; calibration must not falsify measurements | Both ARM response builders populate/consume them; masks declare unsupported; 0x106B raw0 conflicts ARI LCD 3.0 kW; 0x1069 DM bias ±300 W affects reported PCC/DM limits, not DS battery law | **B** [A/E] high | Blocking bias prevents measurement falsification; not a missing battery-charge axis; purchase control internal limit semantics unresolved | Keep read-only; do not use calibration as control; P2 manufacturer/readback mapping inquiry only if purchase control is considered |
| R30 | `0x1060` PCC Meter Control/source read-only, mask unsupported | both | inventory/mask | V120 persisted boolean with no ARM consumer found; V112 unwritten placeholder; mask unsupported; not a mode selector | **E** [A] medium | Cannot infer Labor meter disabled from zero; no proven selectable source; possible uninvestigated DM/DS consumer | Keep read-only; no write; clarify docs; only revisit if manufacturer/consumer evidence found |
| R31 | SVG bits 3–5/8 and `0x110C` excluded; ARM accepts bits but DM consumes only 0–2; mask unsupported | both | flag validation 0..7, profile/mask | STAT DM path references only bits0–2; `0x110C` mask-unsupported; V1.22-only; no SVG consumer found | **A** high | Prevents writing unverified/unconsumed flags; no demonstrated missing control | Keep bits0–2 only; never write bits3+ |
| R32 | Interactive session budgets: 1..30 commands, 1..10800 s (180 min) session, ≤11700 s (195 min) validity incl. 900 s restoration allowance; restore-only 2+ dynamic commands/600 s/900 s | both | authorization/management budget; operational safety policy | No hardware/manufacturer basis; designed to bound manual experimentation/restoration | **C** low (updated 2026-12-23: operator-selectable 180 min implemented) | Previous 2 h limit blocked 180 min; session budget still bounded by 30 commands; restore reserve warns/denies near expiry | Keep safeguards; 180 min maximum aligned with gateway grants/hold; do not conflate with device limits; validate budget tests |
| R33 | Legacy `WriteRatePolicy`: 5 s min interval, 6/min, 50/session, duplicate 30 s, EEPROM caution; active interactive 30 commands; legacy Phase5/6 50/600/900/10000 values | both (legacy/bench only) | rate limiter used in sandbox/command bench, not direct Viewer path; docs/tests | Passive Gdes/Blo/Bup RAM-only (STAT) supersedes some EEPROM concern; other NVM fields still persist; duplicate limits conflict | **D** [C] medium | Not currently a live Viewer throttle, but confusing/stale contract; could be mistakenly applied later and cap long runs at 50 vs 30 | P0/P1: reconcile legacy/active budgets, remove or document dormant policy; align tests/docs; keep change-only writes/no retries |
| R34 | Preflight requires fresh control measurements, grid-connected state 2, no active/unknown faults, BMS protection clear, fresh BMS dynamic and configured current limits; no automatic retry | both | preflight/readiness/backend; genuine protection | Critical electrical/BMS/fault protection; missing/stale evidence must fail closed; no manufacturer SOC/temp numeric bound in this gate | **B** [A] high | Directly protects equipment/battery; not an artificial research cap; some stale telemetry gates can delay scripts | Keep unchanged; validate with synthetic fault/BMS/stale/current-exceedance tests; improve operator plain-language blockers only |
| R35 | EMS SOC default 0..100/temp unset; local 10–95%/0–45 °C and example 5–45 °C `soc_min/max`/temperature warnings | both | EMS shadow strategies/constraints only; not manual command gate | Research policy, not manufacturer BMS; manual preflight fresh measurement/fault/BMS checks separately | **C** high | Does not restrict Viewer manual charging; could restrict future EMS advisory proposals if enabled; documentation clarity needed | Keep as advisory research screening; label clearly not BMS protection/manufacturer limit; do not apply as hidden manual cap |
| R36 | No generic register/FC06/broadcast/scan route; writes only via single-owner remote_rtu gateway with exact rules; local modbus_rtu write path not implemented | both | API/gateway/capabilities architecture | Protocol safety/ownership; both current production devices `remote_rtu` and control_allowed true | **B** [A] high | Necessary safety/ownership boundary; not limiting current ARI/Labor research via gateway | Keep; no change; future local RTU commissioning would require separate reviewed design |
| R37 | Split validation/duplicated bounds: propose accepts EMS/reviewed bounds then review checks active auth; frontend fallbacks duplicate backend; preflight requires `remote3_mask 0x118D/4` for six-word write; mode4 UI/backend availability mismatch | both | frontend/backend/preflight | No firmware requirement for extra mask check; duplicate literals drift; backend remains authoritative | **D** high | Creates confusing errors, risks stale bounds/regression; extra mask requirement could block six-word schedule if mask differs | P0: centralize bounds/validation, remove unnecessary `0x118D/4` mask requirement for `0x1187/6`, align UI capability display (without hiding modes), add regression tests |
| R38 | Unexposed firmware-accepted modes 5–8 (V120 ≤8, V112 ≤6; documentary meanings 5 off-grid/6 generator/7 export priority/community) and unmapped ARM handlers `0x113A/2` (V120 only), `0x1144/3`, `0x1146/1` | ARI/Labor differ | mode allowlists/registry absence; no docs/commissioning | Static handlers exist; manufacturer mappings incomplete; V112 rejects >6; potential advanced inverter operating modes not reviewed | **E** high | Unknown additional inverter capabilities; cannot assess safety/energy authority; do not guess or write | Keep unexposed; P2 documentation/firmware/manufacturer identification only; no write until exact semantics/authorization/restoration evidence |

### Classification count (primary class)

| Primary class | Rows | Count |
|---|---|---:|
| A — manufacturer/firmware requirement | R04, R05, R15, R18, R20, R23, R27, R31 | 8 |
| B — genuine protection/measurement/architecture | R06, R29, R34, R36 | 4 |
| C — conservative policy/precaution/evidence-gated policy | R01, R02, R03, R07, R11, R12, R14, R16, R17, R19, R22, R25, R26, R32, R35 | 15 |
| D — unnecessary/obsolete/contradictory software | R08, R09, R10, R13, R24, R33, R37 | 7 |
| E — insufficient evidence fail-closed | R21, R28, R30, R38 | 4 |
| **Total** | | **38** |

Self-introduced below-confirmed-protection rows = **26** (C+D+E). Co-classified
D/C/E notes in other rows indicate additional self-introduced components.

## 4. Numerical limits — provenance, encoding and reassessment

### 4.1 Passive schedule `Gdes/Blo/Bup`

* **Current constants:** `control/interactive.py:359-367`
  (`REVIEWED_BUP_MAX_CHARGE_W = 400`, `REVIEWED_SCHEDULE_BOUNDS`);
  `_schedule_bounds()` at `:416-431` clips by EMS limits;
  `_proposal_bounds()` at `:3681-3693`; authorization scopes at
  `:5893-5912,6317-6341`; duplicate `REVIEWED_PASSIVE_LIMITS` in
  `ems/regulation.py:31-38`; frontend fallbacks in
  `inverter-control.js:791-818`. Gateway/authorization absolute cap
  `PASSIVE_SCHEDULE_MAX_ABS_W=500` and `PASSIVE_EXTENDED_MAX_ABS_W=500` in
  `command/unbalanced_support.py:105-113`; gateway copy in
  `gateway/config.py:491-498`.
* **History:** `REVIEWED_BUP_MAX_CHARGE_W=400` and progressive
  100/200/300/400 W windows introduced `cc54f54` (2026-12-17);
  `REVIEWED_SCHEDULE_BOUNDS` (`Gdes -200..400`, `Blo -200..400`, `Bup 0..400`)
  introduced `2af6438` (2026-12-17); Gdes export extended to `-500` in
  `f234304` (2026-12-20) with no new safety analysis; duplicate EMS advisory
  `REVIEWED_PASSIVE_LIMITS` in `77a327e` (2026-12-21).
* **Justification:** early delta-capacitor/LOAD manual charging experiments
  and conservative commissioning envelope; not manufacturer statements.
* **Firmware/manufacturer:** `0x1187/6` handler parses three high-word-first
  signed I32 fields, no range check and no `Blo≤Bup` check, requires stored
  mode byte `3`, writes RAM-only volatile record (`passive-mode-registers.md:
  320-326,398-402`); DS clamps Blo/Bup to ±88000 W and uses reset ramps
  ±22000 W (§9.14.8/§9.18). Register representation permits signed I32
  (`-2,147,483,648..2,147,483,647 W`); manufacturer documents provide no
  `±400/500 W` operating limit.
* **Hardware/battery:** both devices ~405 V battery; observed configured
  pack limits 35/35 A ARI (~14 kW) and 14/14 A Labor (~5.7 kW); dynamic pairs
  2.66/13.33 A (ARI) and 13.33/13.33 A (Labor), directions/usable semantics
  not fully verified. At 405 V, 400 W is ~0.99 A; 1000 W is ~2.47 A (below
  the lowest observed 2.66 A if that limit applies to charge); 2000 W is
  ~4.94 A. This is evidence for a staged experimental envelope, **not** a
  claim that nameplate ratings establish safe limits; inverter/BMS
  protections and the existing current-limit preflight remain authoritative.
* **Current effective restriction:** production GET confirms
  `Gdes -500..400`, `Blo -200..400`, `Bup 0..400`; EMS 500 W config does not
  tighten, but missing config fallback 1 W would produce `Gdes -1..1`,
  `Blo -1..1`, `Bup 0..1` and feed-in `0 W`.
* **Verdict:** conservative research envelope still defensible only as a
  small initial commissioning limit; as a lasting restriction on research it
  is unnecessarily limiting (C/D), especially `Bup 400` and charge `400`.
  Replace with explicit experimental-envelope configuration and current-based
  preflight, not hardware-nameplate guesses. Repair stale `-200` doc and
  duplicate constants.

### 4.2 Peak Shaving `100..65535 W`

* **Code:** `command/unbalanced_support.py:162-170,478-541,1060-1096`;
  `gateway/config.py:521-525,653-689`; frontend `100..65535` in tables and
  validation.
* **Firmware:** exact four-word atomic `0x1130/4`, high-word-first U32 pair;
  rejects non-4 width; both reject `>655000 W`; V120 additionally rejects
  `<100 W`; V112 accepts `0..`; NVM persists after ACK to `0xB30/0x2B30`;
  mode 0 clears runtime P4/P5 but not NVM. Strict DS branches use `P4>100`
  and `P5<-100` (so 100 W is allowed but non-engaging). Immediate handler
  frame uses positive P5 and fixed ±10/15/20 kW limits vs Mode4 runtime
  negative P5/scaled Pmax.
* **Manufacturer:** V1.41/V1.43 §5.10 U32 W `[100,65535]`;
  `0x1134/0x1135` grid-charge/backup SOC mask-unsupported on both.
* **History/current:** introduced `7c9d5dc`, refined by `92889d9`,
  `f510c19`, `4c8a63c`, `44b5629`, `19482b2`, `8fa76f9`, `4fd87f7`.
* **Verdict:** upper bound and V120 minimum are manufacturer/firmware A;
  applying 100 W to V112 is conservative and docs-based, not firmware
  enforced. Retain range for writes; explicitly warn that 100 W is strict
  non-engaging; resolve V112 `<100`/zero restoration semantics and 655000
  internal upper only with manufacturer/handler evidence. Do not broaden
  above 65535 without evidence.

### 4.3 AC remote block `0x1105/5`

* **Code:** `command/unbalanced_support.py:123-131,341-400`;
  `gateway/config.py:507-513,572-612`;
  `control/interactive.py:1020-1135` metadata; frontend `REMOTE_MODES`
  default bounds (`1021-1061,1069-1085`).
* **Firmware:** ARM accepts contiguous `0x1105..0x110B` width 1..7 with no
  bitmask/range check, forwards 7 words to DM, no NVM; DM consumes only flag
  bits 0–2; bits 3,4,5,8 not referenced in inspected path; `0x110C`
  mask-unsupported. No mode gate found. Q/PF raw values passed/read back.
* **Manufacturer:** V1.22/2021: flags bit0 active enable, bit1 reactive
  enable, bit2 Q/PF mode; export/import U16×0.1 % `0..1000` (V1.43 output
  `0..1100`), Q I16×0.1 % `-1000..1000`, PF I16×0.01 `-100..100`, ramp
  `0x110A` units conflict, response `0x110B` 0.1 s.
* **Observed/current:** Q commands read back exactly; reported reactive
  mapping ~10 var/raw with sign inversion and ~±9000 var clipping; active
  limits/Q/PF were command/readback verified on ARI within Self-use; active
  limits tested only 50–100% while output ≤170 W (not binding); no zero-PV Q
  test. Q/PF command bounds are full documented engineering range, not an
  artificial envelope. The limiting restriction is mode applicability (R19)
  and omitted ramp/response (R21), not Q/PF numeric range. Active 1100 V1.43
  difference is a minor conservative cap (R20).
* **Verdict:** keep documented ranges and Q/PF mutual exclusion; treat
  sign/base/scale and active authority as unresolved; test Q/PF in Passive and
  with independent meter; resolve 0x110A/B before adding writes.

### 4.4 Feed-in `0x1023/2`

* **Code:** `command/unbalanced_support.py:136-154,403-462`;
  `gateway/config.py:514-520,613-653`;
  `control/interactive.py:2356-2370,3026-3035,6363-6380`; frontend
  `0/1`, 100 W step.
* **Firmware:** handler width2, first word ≤2, persists two words; direct DS
  physical role unresolved. **Manufacturer:** modes 0 disabled / 1 default
  feed-in consistent; modes 2/3 conflict across revisions; power 2021/V1.22
  U16×100 W vs V1.41/V1.43 I16×0.1 kW; nonnegative raw 0..32767 is
  numerically identical in both encodings. Physical ARI Self-use `[1,1]`
  mode1/100 W apply + restore verified.
* **History:** `a6a4e83` implementation, `8745ad5` mode gating.
* **Current effective:** modes `{0,1}` only; power nonnegative multiples
  100 W up to 3,276,700 W encoding, but authorization clipped to EMS grid
  max (500 W production, 0 W fallback). Firmware accepts mode2 while software
  blocks due semantics conflict; mode3 rejected by firmware handler `>2` and
  software. Self-use-only apply restriction C/D.
* **Verdict:** keep mode0 shortcut/scale safety and 100 W step; decouple
  authorization cap from EMS (R24); investigate mode2/firmware semantics (P2);
  allow Passive under explicit opt-in commissioning; don't use negative raw
  semantics without manufacturer evidence.

### 4.5 SOC/temperature, ramp/timing, budgets, rate policy

* **SOC/temp:** `ems/config.py:53-62,205-218`; defaults 0–100% and `None`;
  local config documented 10–95% / 0–45 °C, example 10–95% / commented
  5–45 °C. `ems/constraints.py:148-185` clamps EM shadow proposals only.
  Manual preflight checks SOC/temp freshness, BMS protection/faults, not
  EMS numeric bounds. Classification C; keep as advisory, clarify.
* **Ramp/response:** `interactive.py:1082-1135` read-only; `profiles.py:46-51`
  blocked; `0x110A` unit conflict; `0x110B` 0.1 s; ARM accepts 7-word block.
  Classification E/C; investigate rather than expose.
* **Interactive timing:** `interactive.py:289-294` (`MAX_RECOVERY_WAIT_S=120`,
  `RESTORATION_TIME_RESERVE_S=60`, `RESTORATION_WARNING_S=600`,
  `DEFAULT_RESTORE_RECOVERY_WAIT_S=90`, `DEFAULT_APPLY_RECOVERY_WAIT_S=20`,
  `DEFAULT_POST_WRITE_REFRESH_WAIT_S=25`) and `acquisition_control.py:17-19`
  (`MAX_CONTROL_HOLD_DURATION_S=11700`); transport 20 ms gap, 1 s serial /
  4 s network timeouts, gateway 50/s burst100. Genuine operational safety;
  keep.
* **Budgets:** `unbalanced_support.py:261-275`: 30 commands max, 10800 s
  (180 min) max session, 11700 s (195 min) max validity, default
  20/3600/4500, restore-only 600 s / 900 s (aligned 2026-12-23; gateway grant
  max also 11700 s) and dynamic restoration command count; frontend mirrors defaults.
  Introduced `f66bea4`, `57c4df4`, `438818c`; operational policy C, no
  manufacturer basis; keep unless operator needs longer holds.
* **Legacy rate policy:** `control/rate_limit.py:14-22`: 5 s min interval,
  6/min, 50/session, duplicate 30 s, EEPROM caution; used in sandbox/bench,
  not direct interactive path. Static PASSIVE RAM-only finding partially
  supersedes the EEPROM premise; conflicting 50 vs active 30 and legacy
  Phase5/6 50/600/900 values create confusion (D/C). Reconcile docs/tests;
  keep duplicate suppression/no automatic retry.

### 4.6 Register capacity vs effective software limit

| Field/block | Wire encoding capacity | Firmware handler behavior | Current software limit |
|---|---|---|---|
| Gdes/Blo/Bup `0x1187/6` | 3× signed I32 W, high-word-first (±2.147e9) | no range/order check; DS clamps Blo/Bup ±88000 W | Gdes -500..400, Blo -200..400, Bup 0..400, Blo≤Bup |
| Peak thresholds `0x1130/4` | 2× U32 high-word-first (0..4.29e9 W) | rejects >655000 W; V120 min100; V112 min0; strict branch >100/<-100; NVM persists | 100..65535 W, default write gate off; mode4 ARI-only |
| Remote flags/limits/Q/PF `0x1105/5` | U16 flags; U16×0.1% active limits; I16±3276.8% Q; I16±327.67 PF | ARM accepts 1..7 words no range/bit check; DM consumes bits0–2 only | flags0..7; limits0..1000; Q±1000; PF±100; 5-word only |
| Ramp/response `0x110A/B` | U16 `1..65535` (unit conflict) / U16×0.1 s `0..6553.5 s` | contiguous 7-word write path; downstream consumption/units unresolved | read-only/unimplemented |
| Feed-in `0x1023/2` | U16 mode; U16×100 W or I16×0.1 kW | width2, first word≤2; persists; DS role unresolved | modes0/1 only; power nonneg 100 W multiples raw0..32767; auth max EMS-derived |
| Timeout/action `0x1184/2` | U16 s 0..65535; U16 action0/1 | accepts/persists; mode3 watchdog; action1 semantics conflict | read-only; stored0/0 required |

## 5. Operating-mode and device-specific restrictions

### 5.1 Mode/command availability matrix

Legend: **C** = physically command/readback commissioned evidence exists (ARN
specific modes/functions); **S** = software allows subject to
authorization/preflight/gateway/commissioning; **R** = software refuses;
**F** = firmware rejects/absent/ineffective or physical rejection; **U** =
unverified applicability/electrical effect; **N/C** = not commissioned /
ARI evidence not inherited. This matrix is based on code + preserved physical
evidence + static firmware; “S” is not a claim of electrical verification.

| Command/function | ARI Self-use 0 | Labor Self-use 0 | ARI Passive 3 | Labor Passive 3 | ARI Peak 4 | Labor Peak 4 |
|---|---|---|---|---|---|---|
| `0x1110` mode write | C 0/3; 0/3/4 S only with ARI mode4 gate | 0/3 S per-device; 4 R identity/gateway | C 3 | 3 S N/C | 4 S only exact ARI + acceptance + commissioned peak + gateway `[0,3,4]`; otherwise R | 4 R identity/gateway; firmware supports 4 |
| `0x1187/6` Gdes/Blo/Bup | R / F exception1 | R / F | C ARI; S | S N/C; same FW | R / F mode3 only | R / F |
| `0x1187/10` extended | R / F absent handlers | R / F absent | R | R | R / F absent | R / F |
| `0x1130/4` thresholds | C-ready only with classB acceptance/commissioned/gateway; default R | R default; profile supports; no acceptance; FW accepts | R ordering | R | R software despite FW accepting; ordering hazard | R / U |
| `0x1105/5` Q/PF/limits | C ARI Self-use; S | S profile N/C | R apply (`applicability_not_verified`); restore0/3 | R / U | R | R |
| `0x1023/2` feed-in | C ARI Self-use modes0/1; S | S N/C | R apply; restore0/3; FW no mode gate found | R / U | R | R |
| `0x1038` Unbalanced | F physical exception0x04; not commissioned; no Viewer editable | R N/C | R apply; F/U | R / U | R | R |
| `0x1104/1` remote on/off | C ARI Self-use; explicit opt-in; stop only | S N/C | R apply; restore0/3; FW no mode gate | R / U | R | R |
| `0x1184/2` watchdog | R read-only; FW accepts/persists | R | R; stored0/0 | R | R | R |
| `0x1134/0x1135` Peak ext | R mask unsupported | R | R mask | R | R mask | R |
| modes 1/2 TOU/timed | R unexposed; FW handlers exist | R/Labor FW accepts ≤6 | R | R | R | R |
| modes 5–8 | R unexposed; V120 accepts ≤8 | V112 rejects >6 | R | R | R | R |

### 5.2 Why Passive/AC/Peak restrictions exist (and what is real)

* **Passive schedule requires mode 3:** genuine firmware exception1; keep.
* **Peak thresholds “require Self-use”:** firmware does **not** reject writes
  in Mode4; the handler is mode-independent. The restriction is software
  ordering because the immediate handler sends `[+fixed, -fixed, 0, P4=thr2,
  P5=+thr1]`, conflicting with Mode4 runtime `[+Pmax, -Pmax, 0, P4=thr2,
  P5=-thr1]`; a Mode4 write can leave the conflicting frame until another
  handler re-dirties. This is a real firmware discrepancy and prudent safety
  ordering, but not a documented manufacturer prohibition; treat the
  prohibition as C with A evidence, and only revisit via supervised Mode4
  write/restore experiment.
* **Passive setting persistence:** Gdes/Blo/Bup are RAM-only volatile; stored
  record persists across mode switches while powered and is re-applied on
  entry to mode3; Self-use overrides runtime with symmetric ±Pmax; mode/timeout
  persist NVM. Restoration explicitly writes schedule/mode; power loss clears
  RAM schedule. This matters for experimental sequencing.
* **AC controls in Passive/Peak:** ARM handlers for `0x1105–0x110B`,
  `0x1023/2`, `0x1038`, `0x1104/1` have no inspected mode gate; software
  blocks because combination applicability/precedence is unverified. This is
  C/D (fail-closed missing commissioning), not demonstrated incompatibility.
  Q/PF has no traced DS active battery equation, but reactive/current
  interaction can confound active telemetry; independent metering is needed.
* **Labor Peak Shaving:** V112351 implements mode handler accept ≤6 and
  `0x1130/4` + Mode4 builder. Operator LCD selected Mode4 and showed
  `Priority Buy power 000.1 kW`; no synchronized FC03 readback of `0x1110` or
  `0x1130/4` accompanies the photo. LCD editor copies threshold1 and seeds
  threshold2=100 W; if stored was `[0,0]` and confirmed unchanged it becomes
  `[0,100]`, giving P4=100/P5=0, neither strict branch engages — consistent
  with “similar to Self-use” without proving unsupported firmware. Viewer
  support requires: synchronized Labor readback during/after LCD selection;
  Labor-specific gateway `0x1110 [0,3,4]` and `0x1130/4` rules; Labor
  commissioning evidence record and class-B/restoration decision; remove
  literal ARI identity from `operating_modes.py`, preflight, plan builder and
  gateway config; supervised electrical/transient verification with readback
  and exact mode restoration. Current production lacks Labor mode4/peak
  gateway rules and class-B acceptance/commissioned peak command.

### 5.3 Hardcoded identities / firmware profiles / gateway differences

* `operating_modes.peak_shaving_mode4_supported()` requires literal
  `device_id=="inverter_home"`, `V120005`, `01.36`, control enabled, persistent
  acceptance, decision reference, commissioned `peak_shaving_thresholds`
  (`operating_modes.py:285-310`).
* `evaluate_operating_mode_preflight` (`unbalanced_support.py:2383-2394`) and
  `build_physical_operating_mode_plan` (`:3502-3509`) independently repeat the
  literal ARI identity check; gateway config repeats it for `0x1110 [0,3,4]`
  (`gateway/config.py:783-794`). This is duplicated hardcoding (D) and causes
  Labor Mode4 software refusal even if Labor config/gateway were commissioned.
* Firmware profile keys are exact `(V120005,01.36)` and `(V112351,01.08)`;
  other firmware/protocol fail closed with no commands. Both profiles list
  `passive_schedule_extended` and `peak_shaving_thresholds` as implemented;
  the extended entry is stale relative to static evidence (D). ARI is marked
  `firmware_write_verified=True`, Labor `False` as metadata; neither inherits
  commissioning or authorization.
* Commissioning evidence only exists for ARI (`inverter_home`, V120005,
  modes 0/3, six-word schedule, Q/PF/active limits, feed-in mode1/100 W,
  remote on/off); Labor evidence list is empty. Labor production config
  commissions commands but has no physical verification record; that is
  commissioning policy, not firmware unsupported.
* Capability masks: Remote1 supports reviewed remote/peak/mode addresses;
  Remote3 supports Passive block including 0x118D–0x11A9 bits despite absent
  handlers; `0x110C`, `0x1134`, `0x1135`, `0x1060/1069/106A/B` mask
  unsupported. Mask support is not handler proof; mask unsupported blocks
  software even where ARM handler exists (PCC bias/purchase).

## 6. Firmware-level register/control distinction

| Register | ARM acceptance / persistence | Runtime / DM / DS / electrical boundary | Software restriction and gap |
|---|---|---|---|
| `0x1110` mode | V120 accepts ≤8/helper0–7, V112 rejects >6; persists NVM `0xB04/0x2B04` | mode dispatcher selects Passive/TOU/timed/Peak runtime builders; mode3 copies stored schedule to runtime and sends B2/00 | only 0/3 base + ARI-only 4 exposed; mode1/2 and 5–8 withheld |
| `0x1130/4` Peak | exact width4 only; V120 min100/max655000, V112 min0/max655000; RAM before ACK, NVM `0xB30/0x2B30` after ACK; ACK failure partial RAM/NVM | immediate frame fixed ±10/15/20 kW/P5+thr1; Mode4 builder scaled Pmax/P5−thr1 dirty dispatch; DS P4/P5 strict branches; 100 boundary non-engaging | software 100..65535, mode0-only ordering, ARI-only mode4 threshold gate, default write off; Labor blocked identity/gateway |
| `0x1184/2` timeout/action | handler width 2; action ≤1; persists NVM `0xB64/0x2B64`; mode3 watchdog arms mode3+nonzero timeout | mode3 checks timeout/action; action0 standby/action1 previous-mode per static vs hold-last in V1.41/1.43; physical timing unverified | no write path/scope/gateway; stored 0/0 mandatory |
| `0x1187/6` Passive | requires stored mode byte==3 else exception1; 3× signed I32 high-word; no range/order check; RAM-only/volatile; timeout/mode separate NVM | handler writes RAM record zeros P4/P5, sends B2/00 `[Bup,Blo,Gdes,0,0]`; DS parses and runs V120/V112 state-dependent equations (±88000 clamps, ramps, helper/factor/channel states) | bounds -500..400/-200..400/0..400 + Blo≤Bup; mode3 verified; schedule restoration explicit |
| `0x1187/10` extended | no readback fill beyond `0x118C`; no `0x118D/F` handler/consumer; generic V1.41/1.43 text only | returns zero-buffer residue; P4/P5 are unrelated DS payload from other handlers; no Gdz strings; scheduler 0x1191–0x11A9 absent | software implementation/profile stale; default semantics false/gateway missing; mark unsupported (D) |
| `0x1069` PCC bias | handler/readback exists both; mask unsupported; DM applies ±300 W offset to reported PCC/DM limits | affects PCC reporting/DM limit path, not DS battery capacity/law; calibration can falsify measurements | read-only; keep blocked (B/A), not a charging axis |
| `0x1038` Unbalanced | handler exists both; raw1 both; one ARI 1→0 rejected exception0x04; retries downstream 0x82 handshake; likely downstream failure not absent handler | no traced DM/DS active-power equation; manual describes per-phase output-current response for unbalanced load/zero-export, not per-phase active setpoint | Uncommissioned/no Viewer editable; mode0 apply only; Parallel=0; keep blocked until root cause/commissioning |
| `0x1060` PCC config | V120 persisted boolean `PCC Meter Control` default1/read 0/1; V112 placeholder zero no handler | no ARM consumer found for source selection/feedback; DM/DS consumer unproven; not proof meter disabled | read-only; mask unsupported; don't infer source |
| `0x1105/5` + `0x110A/B` | ARM accepts contiguous `0x1105..0x110B` width1..7, no bit/range check, no NVM, failure restores prior/exception4 | DM parses 7 words, consumes flag bits0–2; SVG bits3–5/8 unconsumed; ramp/response downstream/units unresolved; Q/PF reactive current/active telemetry coupling observed | 5-word block only, flags0..7, documented ranges; excludes ramp/response; Self-use only apply |
| `0x1023/2` feed-in | width2, first word≤2, persists two words; direct DS role unresolved | mode0/1/2 accepted by firmware; mode1/100 W physical ARI test; mode2/3 doc conflict; mode3 firmware rejects >2 | modes0/1 only; power nonneg 100 W raw0..32767; auth clipped by EMS; Self-use apply only |

## 7. Research impact assessment

| Observation / research objective | Causal status regarding software restrictions | Evidence |
|---|---|---|
| ARI charging activation around 320–350 W | **Software envelope not causal** for observed activation: Blo320/330/350/Bup400/Gdes0/-100 all allowed; state-dependent DS trigger (~pre-trigger low branch vs triggered 1:1 Blo tracking) | `preset-removal...md:69-120`; `ari-labor-internal...md` §9.18/§9.22-9.24; static DS model |
| Low-power Blo tracking ~10 W vs 50 W | **Not a software bound**: Blo50/100 allowed, actual DR/DS helper/factor/channel-state/hidden flags + 10 W telemetry bin + residual; ARI/Labor difference | §9.18, §9.22, `labor-sustained...md:824-940`; `ari-supported...` |
| Gdes sensitivity | Post-trigger Gdes null in tested `-500..+154 W` **inside software bounds**; DS equations show Gdes enters `Z=Gdes+H` but hidden state threshold/Bup cap; software prevents testing Bup>400 and Gdes outside bound | §9.22.3-9.22.4, `preset-removal...` §9.27 |
| Independent grid/battery regulation | **No software command provides separate signed per-phase active setpoint**; firmware DS couples Blo with inverter AC/PCC; Gdes/Bup state-gated; no reviewed per-phase register. Software does block Q/PF/active-limit/feed-in in Passive, which could test auxiliary axes but none traced to independent DS active law | §9.14, §9.16, §9.22; `labor-selfuse...md:310-410`; `ari-supported...` |
| Capacitive LOAD experiments | Not caused by charging bounds: no capacitor/load control, Self-use mode has no schedule/per-phase write; Labor Phase C autonomous Self-use 0 with connected capacitors; ARI zero-PV Self-use opposite signs | `labor-selfuse-phase...md:474-546`; `labor-selfuse-rc...md` |
| Reactive power regulation | Q/PF command/readback verified within documented full range in Self-use; no verified active DS path; Q strongly changes phase currents; zero-PV Q and Q in Passive unmeasured; software blocks Passive/Peak Q/PF and ramp/response; measured active coupling is not independent charging authority | `ari-supported...md:127-162`; `remote-power...md`; static DM only bits0–2 |
| DC input interaction | Software does not control PV/DC input excitation; preflight only requires fresh PV measurement. ARI near-zero-PCC charging during PV ~186 W vs zero-PV Passive imports; Labor zero-PV Self-use opposite behavior. Software cannot reproduce Labor Phase C at ARI | `labor-selfuse...`, `ari-supported...`, `labor-sustained...md` |
| Peak Shaving behavior / ARI–Labor | Firmware both implements mode4/threshold handler; ARI software/gateway/acceptance gate + default-off writes; Labor software identity/gateway/no Commissioning; observed LCD similar Self-use plausibly because `[0,0]→[0,100]` thresholds do not engage strict branches; software thresholds 100..65535 and Mode4 threshold prerequisite prevent directly reproducing/following LCD state with synchronized readback | `peak-shaving...md` §1-4, §13; code lines above |
| ARI vs Labor differences | Not caused by software bounds or command authority; differences are firmware DS laws (filter/state/counters, V112 absf32 P2, −10 W sentinel) plus hardware/battery/safety/PCC/capacitor boundary; software offers no firmware-law selector and same bounds/actions to both | §9.10-9.22, migration matrix; production GET confirms same reviewed bounds/actions |

**Previously unexplored regions caused by our own software restrictions:**
high-charge/high-Blo and Bup>400 zero-PV post-trigger behavior; Gdes outside
`-500..+400`; Passive+Q/PF; Passive+feed-in export cap; Passive/Peak remote
on/off; Mode4 threshold writes while Mode4; Mode4 with observed 0/0 or Labor
`[0,100]`; feed-in mode2; TOU/timed modes1/2; watchdog fallback; ramp/response
dynamics; `0x1105` 7-word writes; Unbalanced Support effective behavior;
extra unmapped handlers/modes. Not all are safe or useful, but they were
unavailable due to software policy/commissioning, not demonstrated firmware
prohibition.

## 8. Prioritized remediation plan and numerical recommendations

### P0 — confirmed software defects/obsolete assumptions (no physical write)

1. **Remove EMS-shadow→manual 1 W fallback coupling.** Manual control must
   either use an explicit reviewed manual experimental envelope independent
   of EMS shadow limits, or fail with a clear configuration error rather than
   silently clipping to ±1 W / feed-in 0 W. Tests: missing EMS config,
   500 W local config, 2000/5000 example, exact authorization/proposal/UI
   bounds.
2. **Retire obsolete extended `0x1187/10` from installed firmware profiles.**
   Remove `passive_schedule_extended` from ARI/Labor `implemented_commands`
   (or mark firmware-absent capability) and ensure no UI/probe combination can
   offer it for V120005/V112351; keep codec/evidence only as historical
   reference/tests if needed. Tests for both profiles with gateway probe true
   and authorization request true.
3. **Replace literal ARI identity hardcodes with per-device commissioning
   capability.** `peak_shaving_mode4_supported`, preflight, plan builder and
   gateway config must validate exact firmware/device identity through
   explicit configured capability/commissioning evidence rather than
   `device_id=="inverter_home"`; keep fail-closed default for uncommissioned
   devices. Tests: generic V120/V112 synthetic identity, Labor after
   commissioning, uncommissioned refusal.
4. **Remove duplicated/contradictory validation:** fix stale Gdes `-200` doc
   and duplicated frontend fallback literals; add single-source bounds or
   inventory check; remove extra `0x118D/4` mask requirement from six-word
   schedule preflight; reconcile legacy rate-policy 50 with active 30 or mark
   dormant; align UI mode-4 availability text with backend capability without
   hiding modes.
5. **Clarify/reassess Mode4 threshold prerequisite** (mode-only observation
   with observed thresholds without NVM write; see P1).

### P1 — reasonable reconsideration (evidence-based, guarded)

* **Decouple manual research envelope from EMS shadow limits** and adopt
  explicit configurable experimental bounds with BMS current preflight and
  independent metering. Suggested **Stage 1** limits (not equipment ratings,
  authorization envelope only): `Gdes -1000..+1000 W`,
  `Blo -500..+1000 W`, `Bup 0..1000 W`, `Blo ≤ Bup`; Stage 2 after BMS
  direction/current verification and independent DC/AC metering:
  `Gdes ±2000 W`, `Blo ±2000 W`, `Bup 0..2000 W` (or remain at 1000 W where
  fresh dynamic current limit is lower, e.g. 2.66 A ≈1.08 kW at 405 V).
  Retain existing dynamic+configured BMS current limit preflight as
  authoritative; do not infer equipment limits from 10K/8K nameplate.
* **Allow AC controls in Passive/Peak under explicit per-combination
  commissioning/opt-in.** Start with read-only/bench validation, then
  supervised Self-use→Passive checks for:
  * `0x1105/5` Q/PF/active limits in Passive with independent PCC/DC meters
    and observation of DS/AC interaction; include zero-PV Q baseline.
  * `0x1023/2` feed-in limitation in Passive with fresh meter/CT evidence and
    explicit modes0/1, nonnegative 100 W step; Stage 1 auth cap `0..1000 W`
    decoupled from EMS, Stage 2 up to `5000 W` only with grid/load/grid-code
    evidence (wire range remains `0..3276700 W`).
  * `0x1104/1` operational stop/start from Passive/Peak only after fault162
    and state/readback characterization in that mode; never electrical
    isolation.
* **Allow Mode4 observation with observed `[0,0]`/`[0,100]` thresholds** as
  explicit warning-only, mode-only action (no threshold/NVM write, verification
  of mode readback and exact mode restore). This enables comparing Labor LCD
  behavior and ARI default Mode4 without persistent changes. Keep threshold
  writes gated by class-B/per-device decision and 100..65535 W.
* **Keep manufacturer/engineering `100..65535 W` for Peak writes**, but
  explicitly label 100 W as strict-boundary non-engaging and document V112
  accepts 0 structurally; investigate V112 zero/disable restoration and
  internal 655000 upper only with manufacturer/handler evidence. Do not
  broaden above 65535 in normal UI.

### P2 — additional commissioning/evidence required

1. **Labor Peak Shaving Viewer support:** synchronized FC03 readback of
   `0x1110`/`0x1130/4` before/during/after LCD selection; Labor-specific
   gateway rule `0x1110 [0,3,4]` and `0x1130/4 [100,65535]`; Labor
   `CONTROL_COMMISSIONING_EVIDENCE` record; explicit class-B retention or
   exact restoration decision; parameterized identity; supervised mode4
   apply/readback/restore and electrical transient logging with independent
   metering. Do not confuse LCD display `000.1 kW` with stored `0x1130/4`.
2. **AC/Passive/Peak combinations** per R19/R25/R26: explicit opt-in
   commissioning with fresh readback, stop on fault/mismatch, independent
   AC/PCC/DC metering, and restoration validation.
3. **Unbalanced Support `0x1038`:** diagnose exception `0x04`/downstream
   `0x82` handshake and `0x1035` Parallel state in read-only/bench first; then
   supervised per-phase current/LO measurement; do not blind retry.
4. **Watchdog `0x1184/2`:** clarify timeout tick/cadence and action1
   semantics (V1.22 restore previous vs V1.41/1.43 hold last), physical
   communication-loss behavior and safe timeout before adding write scope;
   keep stored `0/0` until then.
5. **Ramp/response `0x110A/0x110B` and 7-word `0x1105–0x110B`:** confirm
   units/scaling, DM consumer and stored readback; only then add controlled
   scope; keep out of 5-word block until verified.
6. **TOU/timed modes 1/2:** acquire/read rule tables `0x1111`,
   `0x1113–0x112F`, `0x1120` (currently intentionally unacquired), decode
   offline, verify push/persistence semantics, then add reviewed gateway/UI
   scopes. This is the largest missing manufacturer-documented energy
   management functionality.
7. **Feed-in mode2 and negative raw semantics:** obtain manufacturer mapping
   and/or firmware experiment; keep blocked until resolved.
8. **Modes 5–8 and unmapped handlers `0x113A/2`, `0x1144/3`, `0x1146/1`:**
   identify documentary meaning, exact register encoding/width, safety
   implications and restoration; no write until complete.

### P3 — genuine protections that must remain

Keep exact FC16 allowlists, owner-only short-lived authorization/scope
binding, fresh electrical/fault/BMS current preflight, `Blo ≤ Bup`, mode-3
schedule prerequisite, Q/PF mutual exclusion and inactive-field checks,
Peak atomic four-word block and manufacturer range, immediate readback
verification/no automatic retry/uncertain-write reconciliation, ordered exact
restoration (class-B retention where explicitly accepted), remote on/off fault
162 warning/not-electrical-isolation, EMS shadow-only separation, and
read-only measurement/PCC integrity (including 0x1069/0x106A/B not used to
falsify measurement).

### P4 — specific numerical-range recommendation summary (separate layers)

| Layer | Recommendation | Basis |
|---|---|---|
| Equipment/firmware hard protection | Do not replace with software numbers; keep inverter/BMS protections and documented register ranges | No manufacturer numeric Gdes/Blo/Bup envelope found; DS clamps ±88000 W internally; no nameplate-derived safety assumption |
| Battery/current capability | Retain fresh dynamic+configured BMS current preflight; at ~405 V, 1000 W≈2.47 A, 2000 W≈4.94 A; observed configured 14 A Labor/35 A ARI and dynamic pair 2.66/13.33 A (ARI) vs13.33/13.33 A (Labor), directions unverified | Battery/BMS evidence; do not bypass with software envelope |
| Experimental authorization Stage 1 (software) | Gdes `-1000..+1000 W`; Blo `-500..+1000 W`; Bup `0..1000 W`; valid only with fresh preflight/independent metering | ~2.5× current 400 W upper, ≤~2.5 A at 405 V; keeps within lowest observed dynamic current candidate if confirmed; still far below configured pack limits |
| Experimental Stage 2 (after validation) | Gdes `±2000 W`; Blo `±2000 W`; Bup `0..2000 W` or lower if fresh BMS limit binds | ~4.9 A at 405 V; requires BMS limit-direction confirmation, independent calibrated AC/PCC/DC metering, no fault/derating |
| Peak Shaving writes | Keep `100..65535 W` manufacturer range; 100 W warning non-engaging; special V112 `<100`/zero restoration only after explicit evidence | Firmware V120 min100/max655000, V112 min0/max655000; docs V1.41/V1.43; NVM restoration class C |
| AC remote | Keep Q `-1000..1000` raw (±100%), PF `-100..100` (±1.00), active limits `0..1000` (0–100%); evaluate V1.43 1100 only on compatible firmware evidence; exclude bits3+ and 0x110A/B until commissioning | Manufacturer docs/firmware DM consumption/physical bounds |
| Feed-in | Keep modes0/1 and nonnegative 100 W step/raw0..32767; Stage 1 auth cap `0..1000 W`, Stage 2 up to `5000 W` with meter/grid validation; mode2 only after manufacturer/firmware semantics | Firmware first word≤2, scale conflict resolution, physical ARI 100 W proof |
| Session/timing | Current 30 commands/10800 s (180 min) session/11700 s validity/restoration reserve; reconcile legacy 50-command policy separately | Operational safety policy, not device limit; 180 min aligned 2026-12-23 |

## 9. Unresolved questions / decisive next evidence

1. Does ARI V120 DS trigger/Bup binding change above 400 W or with Bup=Blo
   above 400 W, and does post-trigger Gdes become effective outside
   `-500..+400`? Requires authorized sweep and independent calibrated AC/PCC +
   DC battery metering; do not infer from nameplate.
2. Does Q/PF or feed-in limitation in Passive alter ARI battery/PCC active
   response or only reactive/current/reporting path? Requires zero-PV Passive
   commissioning with independent meters and fresh readback.
3. What is the exact Labor LCD-selected mode/threshold state and Mode4
   behavior? Synchronized FC03 readback of `0x1110` and `0x1130/4` during
   LCD selection plus supervised transient/restoration test.
4. What causes Unbalanced Support exception `0x04` / downstream `0x82`
   handshake? Gateway/bench protocol tracing and `0x1035` state evidence.
5. What are exact watchdog action1/cadence, ramp/response scaling, feed-in
   mode2, TOU/timed rule layouts and modes5–8 semantics? Manufacturer
   documentation/static analysis before any write.
6. What are the true physical battery/PCC energy balances? Synchronized
   independent calibrated 3-phase AC/PCC (plus native CHINT) and DC battery
   metering during an already-authorized operating point; software restriction
   changes cannot replace this physical evidence.

## 10. Post-audit implementation, deployment and physical validation (2026-12-23)

This addendum records status after the initial audit; the audit matrix itself
is preserved as the baseline snapshot.

- **Deployed Software/config:** Viewer updated via official lifecycle to
  `3652833` (separate Mode 4 vs persistent-threshold authorization, mode-only
  restoration, independent threshold editing and review-refusal fixes). Labor
  gateway updated to `3652833`; only `0x1110/1` allowed values widened
  `[0,3] → [0,3,4]` after validation; no `0x1130/4` rule, no
  `peak_shaving_thresholds` commissioning and no classification-B acceptance
  was added. ARI gateway, private configs and EMS limits were preserved.
- **R13/R14 resolution status:** literal ARI-only Mode 4 identity hardcoding
  was parameterized for reviewed ARI/Labor identities, and mode-only
  restoration with unchanged observed thresholds was physically validated on
  Labor. Persistent `0x1130/4` threshold modification remains separately
  gated/not physically tested; class-C exact-threshold-restoration limitation
  is unchanged.
- **Physical follow-up evidence:** 9/9 Labor FC16 commands physically
  acknowledged with immediate FC03 readback match; session `0ff28218`
  performed Mode `4→3`, six-word `0x1187/6` schedule `0/0/0→0/63/400`,
  Mode `3→0`, Mode `0→3`, schedule `0/63/400→0/127/400`, then ordered restore
  schedule `0/0/0` then Mode `4`. No `0x1130` or ten-word write occurred.
  Reported telemetry at zero PV/low power showed Mode 4 and Self-use within
  ~1–2.4 W mean battery/inverter differences, while Passive `0/127/400`
  raised battery to `+117.75 W` mean and raw PCC to `−54.25 W` (import ~54 W).
  A short restoration transient (`14:11:39–14:11:48`, including one cycle
  battery `−220 W`/raw PCC `+220 W`) settled back to the low-power state.
  Details: [labor-mode4-physical-20261223](labor-mode4-physical-20261223.md).
- **What this does not resolve:** actual stored Labor `0x1130/4` thresholds
  were not read back (LCD `000.1 kW` is display-only; predicted `[0,100] W` is
  conditional); no independent calibrated AC/DC meter or energy balance;
  restoration-transient cause, brief `10:13:27–10:15:44` Mode-3 diagnostics
  readbacks and persistent threshold write/restoration remain unresolved.
  Earlier recommendations P1/P2 remain open except Mode 4 parameterization and
  mode-only physical path now evidenced.
