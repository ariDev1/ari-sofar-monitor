# ARI SOFAR physical control readiness (Phase 4)

> **Phase 2E reconciliation note:** This is a historical Phase 4 design/readiness
> record written before supervised physical commissioning. Current read-only
> acquisition/EMS research boundaries and the separate independently authorized
> physical-control workflow (with per-device commissioning status) are
> authoritative in [architecture](architecture.md),
> [interactive physical control](interactive-physical-control.md) and
> [control commissioning baseline](control-commissioning-baseline.md). Statements
> below such as "no write endpoint" describe the Phase 4 baseline at that date,
> not the later opt-in command-gateway mode.

Status: 2026-12-16. Branch `research/external-energy-management`. Application
version is `0.11.0`; production database schema remains v9; EMS research
schema remains v1. This phase implemented readiness, restricted command
preparation, ownership/state-machine/watchdog/reconciliation/restoration/audit
simulation and a read-only readiness view. Follow-up live read-only commissioning
is recorded in [Phase 4.1 live control commissioning](research/phase4.1-live-control-commissioning.md). **No physical Modbus write, Passive
Mode activation, inverter/battery/grid/firmware/allowlist change or production
database migration was performed.**

**Physical control remains locked.** Readiness is not authorization to write.
A successful simulated acknowledgement/readback is not proof of physical power
response or safe inverter behaviour.

Related documents:

* [Passive Mode register evidence](research/passive-mode-registers.md)
* [EMS architecture and safety design](ems-architecture.md)
* [EMS subsystem](ems.md)
* [Phase 3/3.1 live commissioning](research/ems-live-commissioning.md)
* [Battery/BMS coverage](battery-bms-coverage.md)
* [Diagnostics acquisition](diagnostics-acquisition.md)
* [Remote RS485 gateway](remote-rs485-gateway.md)

## 1. Initial operational inspection

Inspection was read-only and did not interrupt production acquisition:

| Item | Observed state |
|---|---|
| Branch / worktree | `research/external-energy-management`, clean at `1ee4223` before Phase 4 edits |
| Application version | `v0.11.0` |
| Production database | Local SQLite schema v9, ~3.4 GB, `PRAGMA quick_check` = `ok` |
| EMS research database | Separate schema v1 SQLite, ~267 MB, `PRAGMA quick_check` = `ok`, annotation preserved |
| Monitoring service | `ari-sofar-monitor.service` active/running; one Python process with both acquisition workers and one EMS shadow runner (`--ems-config config.ems.toml`) |
| Tunnel service | `ari-sofar-tunnel.service` active/running; not restarted and PID unchanged |
| ARI | `inverter_home`, `remote_rtu` through existing authenticated SSH tunnel/gateway; ARI preferred for first future physical experiment |
| Labor | `inverter_lab`, autonomous Self-use; current production active interface is its reviewed `remote_rtu` gateway (`V112351`/`01.08`), with SOLARMAN V5 retained as inactive read fallback; equal operator control is independently configurable per device (no SOLARMAN write support implemented) |
| EMS live runner | Enabled shadow mode, `shadow_only=true`, `physical_control=false`, `runner_running=true`, `runner_error=null` |
| Gateway authorization | Existing production gateway remains FC03 read-only with private owner-only Bearer token; no write endpoint, no allowlist change, no write credential |
| Logs/evidence | No service error/traceback; private config/token/database/evidence remained outside Git |

No monitoring, gateway or tunnel restart was performed for Phase 4. Static
frontend/backend code was tested against synthetic services; activation of new
API routes in the running monitoring process requires a separately reviewed
controlled restart when the operator chooses to deploy the read-only readiness
section live.

## 2. Reviewed register documentation

Reused documented manufacturer/read-only evidence from
[passive-mode-registers](research/passive-mode-registers.md) and
`registers/sofar_hyd_g3_ems_research.toml`; no speculative scanning or legacy
2021-only scheduler addresses were added.

| Register | Parameter | Type / unit | Documented meaning |
|---:|---|---|---|
| `0x1100–0x1103` | Remote1 mask | MASK64 | Gates `0x1100–0x113F`; both local devices returned `0x000FFFFFFFFF0FFF` |
| `0x1104` | Remote on/off | U16 mode | 0 power off / 1 power on; read-verified 1 |
| `0x1105` | Power control flags | U16 bitmask | Remote active/reactive/SVG flags; read-verified 0 |
| `0x1106–0x1107` | Active export/import limits | U16 × 0.1 % | Percentage limits; read-verified 100.0 % |
| `0x1110` | Energy storage mode | U16 enum | 0 self-use, 1 TOU, 2 timed, 3 Passive, 4 peak-shaving; read-verified 0 |
| `0x1180–0x1183` | Remote3 mask | MASK64 | Gates `0x1180–0x11BF`; both local devices returned `0x000003FFFFFFFFFF` |
| `0x1184` | Passive timeout | U16 s | 0 disables; documented `0..65535 s`; read-verified 0 |
| `0x1185` | Timeout fallback action | U16 enum | 0 force standby; 1 restore previous storage mode; read-verified 0 |
| `0x1187–0x1188` | Passive `Gdes` | I32 W high-word-first | Positive = grid import; negative = grid export; read-verified 0 W |
| `0x1189–0x118A` | Passive `Blo` | I32 W high-word-first | Positive = battery charge; negative = discharge; V1.22 sign; 2021 PDF conflict retained; read-verified 0 W |
| `0x118B–0x118C` | Passive `Bup` | I32 W high-word-first | Positive = charge; negative = discharge; bound-pair behavior unverified; read-verified 0 W |

Unknown values, unsupported mask bits and documentation conflicts remain
explicit. `RW` in manufacturer documentation is not application write
permission.

## 3. Dynamic BMS charging/discharging limit findings

### What is actually available

| Quantity | Current evidence | Classification |
|---|---|---|
| Inverter-held max charge/discharge current `0x104B/0x104C` | Persisted device metadata (synthetic/live read-only evidence); 35 A ARI vs 14 A Labor in prior evidence | Installer/inverter-held configuration; **not** dynamic BMS permission |
| Pack charge/discharge current limits `0x0644/0x0645` | Persisted `diagnostics_battery_limits` plan, interval 3600 s; latest stored evidence was stale for control | Documented pack current limit; dynamic BMS authority unverified |
| Dynamic BMS charge/discharge **power** limits | No verified register/evidence found | Missing/unavailable for control |
| BMS charge/discharge permission/enable | No validated register identified | Missing; unknown for control |
| BMS real-time voltage/current/SOC/SOH/temperature/protection | Firmware-specific scaling is verified from V120005/V112351 response builders (temperature/current/capacity); raw words preserved. BMS current sign/measurement point, capacity physical unit, low-side voltage boundary and protection bit meanings remain unresolved | Research/display only, not qualified BMS permission |
| BMS alarm words `0x9016/0x9017` | Raw words preserved; vendor bit meanings unpublished (ARI earlier bit 28 set, Labor zero) | Unresolved; zero not alarm-free |
| Battery voltage/current/power/SOC/temperature `0x0604–0x0609` | Live production telemetry (fast) | Actual measured battery quantities; not dynamic BMS limits |
| Static/nominal BTS 5K ratings | `2 × 5.12 kWh` calculated candidate from module string/layout | Nominal information only; never substituted for BMS permission |
| AC grid/inverter power limits | Configured research/control limits and inverter/BMS override behavior | Separate from DC battery limits; never assumed identical |

### Conservative current-to-power derivation

`control/bms.py` implements `derive_battery_power_limit()`:

```text
raw_product_w = U_battery × |I_limit|
conservative_power_limit_w = raw_product_w × safety_factor   (default 0.9)
```

The function records both timestamps, skew, ages, voltage/current provenance,
units, boundary and explicit verification flags. A candidate is **not**
control-usable unless current-limit semantics, voltage measurement boundary,
units, contemporaneous timestamps (skew ≤ configured bound, age ≤ limit) and
verification are all established. The current SOFAR evidence does not satisfy
those conditions; therefore `0x0644/0x0645` can only produce a labelled
`derived_candidate_semantics_unverified` candidate and cannot authorize
control. It is never written into the authoritative dynamic power-limit
fields.

## 4. Fault/alarm mapping and operating state findings

* Fault words: reviewed V1.22 map `sofar-g3-v1.22-faults/1`, 30 words (18 at
  `0x0405`, 12 at `0x0432`, up to 480 bits). Firmware applicability to ARI
  protocol 1.36 and Labor 1.08 remains unverified.
* Adapter mapping now preserves both block timestamps, active documented bits,
  unknown active bits, read-word count and `coverage_complete` (requires both
  reviewed blocks; partial coverage is never fault-free). In live evidence ARI
  fault evidence was stale/partial while Labor occasionally refreshed; neither
  is currently fresh enough for control.
* `control/faults.py` distinguishes: `confirmed_fault_free` (fresh complete
  reviewed coverage, no active/unknown bits), `confirmed_fault` (documented
  active bits), `unknown_fault_status` (missing/partial/unresolved active bits),
  `stale_fault_information`, and `unsupported_fault_information`.
* Raw BMS protection/alarm evidence is mapped without inventing bit meanings:
  `bms_protection_state` can be `confirmed_clear` only with explicit verified
  evidence; raw `0x9016/0x9017` words remain `bit_meanings_status=unresolved`
  and evaluate as unknown, blocking control.
* Operating state `0x0404` uses documented code 2 = on-grid; missing/stale or
  any other code blocks control readiness. Fault status, warning status,
  standby/grid status and BMS communication/protection state remain distinct
  fields; a missing/stale fault register is never interpreted as fault-free.

## 5. Measurement-specific freshness policy

`control/freshness.py` replaces the single global age idea with categories and
three purposes: display, research and fail-closed control.

| Category | Examples | Display max | Research max | Control max |
|---|---|---:|---:|---:|
| `fast_electrical` | PCC/inverter/PV/load power, DC bus | 300 s | 30 s | 5 s |
| `battery` | Battery V/I/P/SOC/SOH/temperature | 300 s | 30 s | 5 s |
| `operating_state` | `0x0404` operating state | 300 s | 30 s | 5 s |
| `fault_safety` | Reviewed fault words | 300 s | 120 s | 15 s |
| `bms_safety` | BMS comm/protection/alarm/permissions | 300 s | 120 s | 15 s |
| `dynamic_limit` | Dynamic BMS current/power limits | 600 s | 300 s | 10 s |
| `energy_management_mode` | `0x1110` and passive/watchdog config | 600 s | 300 s | 10 s |
| `static_configuration` | Firmware/identity/static held configuration | 30 d | 7 d | 7 d |

Classification outcomes are `control_usable`, `research_usable`,
`display_usable`, `stale`, `unknown`, `unsupported`, `invalid`. Missing/absent
timestamps, unsupported capability, stale values and missing permissions fail
closed for control. The policy is applied in validation/readiness without
changing existing EMS shadow validation defaults or historical evidence.

## 6. Remaining acquisition requirements and proposed read-only allowlist review

No production polling expansion or gateway allowlist change was authorized or
performed. Existing production blocks and opt-in diagnostics remain unchanged.
For a future **separately authorized read-only** freshness review, the exact
FC03 requests needed are:

| Purpose | Exact FC03 interval | Words | Suggested review interval | Current status / gateway allowlist review |
|---|---|---:|---:|---|
| Remote1 capability + mode | `0x1100/4`, `0x1110/1` | 4 + 1 | Startup/session preflight; mode ≤10 s during test | Remote1 mask exists in old bounded research snapshot; `0x1110` old/stale; exact read-only intervals required if not already allowed |
| Remote3 capability + passive config | `0x1180/4`, `0x1184/2`, `0x1187/6` | 4 + 2 + 6 | Session preflight and readback before/after commands | Remote3/passive reads were not present in production evidence; **new reviewed FC03 allowlist entries required** for ARI if authorized |
| Fault words | `0x0405/18`, `0x0432/12` | 18 + 12 | 10–15 s during control preflight/session; existing 60 s diagnostic is too slow for control | Existing reviewed diagnostics plan; higher cadence requires separate approval |
| Battery current limits | `0x0644/2` | 2 | 10 s during control preflight/session | Existing 3600 s diagnostic; current semantics still unverified |
| BMS real-time/protection/alarms | `0x9000/4` mask, `0x900E/8` realtime/protection, `0x9016/2` alarm words | 4 + 8 + 2 | 15 s during control preflight/session | `0x900E/8` existing diagnostics (300 s); `0x9016/2` raw unresolved; dynamic authority/bit meanings remain unresolved |
| Battery configuration context | `0x104B/2` | 2 | 3600 s/static | Existing metadata/configuration evidence; not dynamic permission |
| Operating state / DC bus alignment | `0x0404/1`, `0x06CC/1` | 1 + 1 | 5 s if existing acquisition cadence proves stale | Already acquired through existing production/internal channels; no new gateway write or extra master |

Rejected/not requested: legacy `0x118D–0x11A9` scheduler/manual fields, selector
writes (`0x1111`, `0x1120`, `0x1130`, `0x9020`), speculative scans, SolarMAN
writes, reactive/remote on-off controls, and any write allowlist. All proposed
requests remain FC03 read-only and require separate operator authorization and
gateway review. Even if fresh current limits are acquired, their dynamic BMS
authority/semantics remain unresolved until verified; a better source for BMS
power permission is still needed.

## 7. Control-readiness implementation

Package boundary: `src/ari_sofar/control/` (transport-free; no serial/socket/
acquisition/gateway imports and no physical write path). `ems/` remains
transport-free.

| Module | Responsibility |
|---|---|
| `models.py` | Status/freshness enums, readiness report, blocker and command-plan dataclasses |
| `freshness.py` | Measurement-specific categories and freshness evaluator |
| `bms.py` | BMS permissions, dynamic limit interpretation, conservative U×I candidate derivation |
| `faults.py` | Fault/BMS alarm status classification with unknown/stale/unsupported preservation |
| `registers.py` | Reviewed Passive Mode register metadata and strict address/width/function-code allowlist validation |
| `commands.py` | Typed restricted command plans and encoding validation |
| `readiness.py` | Fail-closed readiness evaluator producing structured report |
| `ownership.py` | Offline control ownership modes and conflict registry |
| `gateway_auth.py` | Future write-credential/grant/range/rate/nonce/ownership gateway authorization model + simulated gateway |
| `state_machine.py` | Transport-independent session state machine |
| `watchdog.py` | Simulated timeout/fallback watchdog |
| `simulated_transport.py` | In-memory register bank and fault injection only |
| `reconciliation.py` | Command lifecycle stages, readback/poll verification, timeout unknown-outcome handling |
| `rate_limit.py` | Change-only/duplicate suppression, minimum interval/rate/budget policy |
| `restoration.py` | Original configuration snapshot, restoration plan and simulated restoration |
| `audit.py` | Separate hash-chained simulated control audit SQLite store |
| `sandbox.py` | Complete simulated control-session orchestration |
| `evidence.py` | Read-only extraction of persisted capability/configuration evidence |
| `api.py` | GET-only control-readiness JSON endpoint |

Readiness report fields include device/firmware/transport identity, cycle and
measurement timestamps, capability-mask evidence, operating mode/state, BMS
permissions/dynamic limits, fault/BMS alarm status, communication health,
operator authorization status, ownership status, watchdog readiness,
restoration-plan readiness, measurement freshness and specific blockers. Status
classes include `READY`, `NOT_READY`, `UNKNOWN`, `STALE`, `UNSUPPORTED`,
`BLOCKED_BY_CONFIGURATION`, `BLOCKED_BY_FAULT`, `BLOCKED_BY_BMS`,
`BLOCKED_BY_OWNERSHIP` and `BLOCKED_BY_AUTHORIZATION`. `physical_control_locked`
is always true; `physical_write_authorized`/`physical_transmission` are always
false. Operator authorization is reported separately and never equated with
technical readiness.

GET-only routes (both aliases):

* `/api/v1/ems/devices/{device_id}/control-readiness`
* `/api/v1/control/readiness/{device_id}`

The workspace has a persistent read-only **Control readiness · read-only**
section after the electrical conditions section. It updates in place with the
same stale-while-revalidate architecture as Phase 3.1, displays `Physical
control locked`, shows readiness fields and blockers, includes no control
buttons/sliders and preserves the dark/light/instrument themes. The live
production service was not restarted in Phase 4; the new API route requires a
separately authorized controlled restart for live exposure.

## 8. Restricted command model and encoding

`prepare_command_plan()` supports only:

1. Read current control configuration (read-only FC03 plan).
2. Prepare desired grid power `Gdes`.
3. Prepare lower battery bound `Blo`.
4. Prepare upper battery bound `Bup`.
5. Prepare combined Passive Mode target (`Gdes/Blo/Bup` six-word block).
6. Prepare watchdog configuration (`0x1184/2` timeout + action group).
7. Prepare fallback configuration (`0x1184/2` timeout + action group).
8. Prepare operating-mode transition (`0x1110`, only self-use 0 or Passive 3 in initial scope).
9. Prepare restoration of original configuration (ordered three-step plan).

Every plan contains device/firmware identity, address/width, proposed value,
raw encoded words, unit, expected readback, required capability evidence,
preconditions, required authorization, expected state transition, timeout
policy, restoration action and audit metadata. There is no arbitrary
register/value write method or generic write endpoint. All write plans are
`prepared_only=true`, `physical_transmission=false`, and `executable=false`
in Phase 4 with explicit documentation/authorization/sequence reasons.

Encoding reuses tested signed-I32 high-word-first functions:

```text
+100 W = [0x0000, 0x0064]      -100 W = [0xFFFF, 0xFF9C]
+500 W = [0x0000, 0x01F4]      -500 W = [0xFFFF, 0xFE0C]
Gdes=0, Blo=+100, Bup=+100 -> [0x0000,0x0000, 0x0000,0x0064, 0x0000,0x0064]
```

Validation rejects non-integer/boolean/non-finite values, I32 overflow,
`Blo > Bup`, invalid addresses/widths/function codes, legacy 2021-only
addresses and arbitrary registers. `+` Gdes means import, `−` means export;
battery bounds `+` charge, `−` discharge (with the 2021 Blo documentation
conflict preserved as unresolved).

### Manufacturer write-function evidence

The inspected manufacturer documentation documents RW registers, write
grouping notes and signed-I32 word order, but does **not** explicitly state
whether FC06 is supported for individual U16 parameters or whether FC16 is
required for I32/grouped blocks. Community implementations corroborate FC16
block writes for `0x1187/6` and grouped timeout/action writes; this is not
manufacturer validation. The model therefore proposes FC16 for reviewed
grouped write plans, records `function_code_documented=false`, never assumes
FC06 support, and marks all write plans non-executable. Whether multiple
adjacent setpoints must be written atomically/complete-block, whether a
selector/control flag is necessary, the exact Passive activation sequence and
whether commands must be refreshed periodically remain unresolved.

## 9. Gateway authorization model and control ownership

`gateway_auth.py` models a future **separate** write gateway; it is not deployed
on Omarchy and the existing read gateway is unchanged. A read-only credential
is explicitly rejected for write authorization. A write request requires:

* separate `control_write` credential authentication;
* session-scoped grant matching device and slave;
* exact allowed function codes (`16` in the model) and exact register
  address/width ranges;
* permitted value ranges per field;
* grant validity window, revocation check, session command budget and max rate;
* unique replay-prevention nonce;
* active exclusive ownership lease in simulation mode (physical ownership is
  rejected in Phase 4);
* strict reviewed-target validation, no read plans and no arbitrary writes.

Rejected authorizations make no simulated-device changes.

`ControlOwnershipRegistry` models separate modes: `read_only_monitoring`,
`ems_shadow`, `diagnostic_read`, `physical_command`, `operator_authorization`,
`simulated_control`. Only one command controller may own a device; read-only
ownership cannot join an active controller; command modes reject normal
monitor channel ownership unless a coordinated handover occurs; physical
command ownership requires an operator authorization id. It is an offline
registry only; future execution must integrate with the real
`ServiceOwnership`/channel serialization and pause/handover of the normal
acquisition worker so no second Modbus master exists.

## 10. Control-session state machine and simulated outcomes

States: `DISABLED → PREFLIGHT → READY → ARMED → ACTIVATING → ACTIVE →
RESTORING → AUTONOMOUS`. Failure states: `FAULT`, `COMMUNICATION_LOST`,
`AUTHORIZATION_EXPIRED`, `READBACK_MISMATCH`, `WATCHDOG_TIMEOUT`,
`RESTORATION_FAILED`. Preflight blocks to `FAULT` for non-READY readiness;
arming requires active unexpired authorization and acquired exclusive
ownership; `ACTIVE` requires transmission result, matched readback and
independent operating-state confirmation; restoration requires verified
readback and independent autonomous-state confirmation. Successful Modbus
response alone never proves correct physical operation.

`SimulatedControlSession` runs the complete flow against an in-memory register
bank (readiness → ownership → arm → fallback config → combined setpoint →
Passive mode transition → active confirmation → restore original → audit).
Synthetic tests also exercise timeout/unknown execution outcome, communication
loss, Modbus exception, malformed response, readback mismatch (clamping),
unexpected operating state, expired authorization, watchdog timeout and
restoration failure. All results are `simulated_only=true` and
`physical_transmission=false`.

## 11. Watchdog semantics and simulation

Documented `0x1184`: U16 seconds, 0 disables, range 0..65535; timeout executes
`0x1185` action: 0 force standby, 1 restore energy-storage mode before entering
Passive. Both local devices read timeout 0 and action 0 (inert default).
Whether any Modbus traffic or only designated control commands reset the
watchdog, minimum practical timeout (community reports 300 s display option,
not protocol), actual standby/restored behaviour, interaction with EPS/grid/BMS
and restart persistence remain unverified. `SimulatedWatchdog` simulates
disabled timeout, heartbeat, timeout fallback destinations, controller loss and
disarm; every event carries `physical_behaviour_unverified=true`. It must not
be presented as a physically verified safety watchdog.

## 12. Command readback/reconciliation and unknown outcomes

Lifecycle stages are explicit: prepared, validated, authorized, transmitted,
Modbus response received, register readback matched, operating state confirmed,
physical response observed. `SimulatedCommandExecutor` models response
exception, malformed response, communication loss, timeout with unknown
execution outcome, delayed register updates (bounded readback polling),
clamped readback mismatch, unexpected state, inconsistent physical feedback and
missing independent state confirmation. A potentially executed timeout is
recorded as unknown outcome and **never retried blindly** (`retry_performed=false`,
`blind_retry_prohibited=true`). Even matched readback/confirmed state does not
guarantee that the inverter physically achieves the requested power target;
physical response observation is a distinct final stage and in simulation is
explicitly synthetic.

## 13. Register write endurance and rate limiting

Manufacturer V1.22 marks `0x1187/0x1189/0x118B` (and low words) volatile;
whether the block is RAM-volatile or EEPROM-backed is not publicly resolved.
Community evidence cautions about flash wear but is not manufacturer proof.
Conservative simulated policy (`WriteRatePolicy`): change-only generation,
duplicate/within-threshold suppression, default minimum command interval 5 s,
max 6 commands/minute, max 50 commands/session, default 10 W target-change
threshold, and refusal of high-frequency policies unless endurance is resolved.
The EMS 1 s decision interval remains independent of any future physical write
interval. High-frequency physical command authorization remains blocked while
endurance is unresolved.

## 14. Restoration and rollback

`capture_original_configuration()` captures energy storage mode, Passive
`Gdes/Blo/Bup`, timeout/action, power-control flags, active export/import
limits, remote on/off, operating state, device/firmware identity, timestamp and
raw register evidence. `build_restoration_plan()` lists changed/original
parameters, ordered restoration steps (timeout/action group → setpoint block →
mode), expected readback, expected restored operating state, communication-loss
and operator intervention procedures and explicit disclaimer that software
rollback is not a substitute for independent electrical shutdown or
manufacturer-approved recovery. `simulate_restoration()` tests verified
restoration to autonomous state and failure when communication is lost or state
confirmation is absent.

## 15. Simulated control audit trail

`ControlAuditStore` is a separate SQLite research store (schema version 1,
never the production or EMS DB) with hash-chained events and command rows.
Records include session/device/firmware/authorization (secrets redacted),
measurement/readiness evidence, prepared command, validation, encoded words,
simulated transmission/readback, state transitions, watchdog/abort events and
restoration outcome. Every record stores `physical_transmission=0/false` and
rejects attempts to record physical transmission; records are labelled
`simulated_control_audit`/`simulated_control_command`, distinguishable from EMS
shadow decisions. Credential/token/secret fields are redacted at write time.
Tampering with stored payload breaks chain verification.

## 16. Workspace verification and testing

Synthetic browser tests verify the persistent read-only Control Readiness
section: populated display, `Physical control locked`, no control buttons or
sliders, delayed response without blanking, temporary API failure retaining
last valid readiness, node identity across refreshes, all three themes and main
workspace persistence. API tests verify GET-only read-only readiness routes,
405 for POST/PUT, 404 for unknown devices and no write route. The offline test
suite (`tests/test_control_phase4.py`) covers readiness/freshness/BMS/fault
classification, derivation, encoding/allowlist/range validation, auth
expiration, ownership conflicts, state transitions, watchdog, communication
failure, readback mismatch, unknown outcome/no blind retry, duplicate/rate
limits, audit integrity, restoration simulation, disabled/read-only behavior,
separation from transports/acquisition and rejection of physical transmission.
No automated write test connects to either physical inverter.

## 17. First physical experiment proposal (not authorized)

ARI-only future hypothesis: can the SOFAR inverter accept a low-power Passive
Mode request and show the intended battery charging behaviour? Candidate target
previously discussed: `Gdes=0 W`, `Blo=+100 W`, `Bup=+100 W`. Equal lower and
upper bounds are an unverified research hypothesis and may be ambiguous under
PV/load/BMS/grid conditions. A more scientifically isolating staged plan is
preferred:

1. **E0 neutral Passive activation (recommended first physical test if/when
   authorized):** capture original configuration; verify preflight/readiness;
   enter Passive with `Gdes=0`, `Blo=0`, `Bup=0`, timeout/action configured
   under the approved plan; verify mode/readback, no unintended battery/grid
   power change, and restoration/autonomous confirmation. This isolates mode
   transition/readback/restoration from setpoint interpretation.
2. **E1 Gdes tracking only:** with a wide documented/safe battery window and
   zero/small battery request, apply a small bounded grid import target, then a
   small bounded export target, independently verify normalization against
   PCC/Emonio/CHINT evidence, then restore. This isolates Gdes sign/tracking.
3. **E2 battery bound behavior separately:** with a neutral/minimal Gdes target,
   test one symmetric/asymmetric battery bound window and observe actual battery
   charge/discharge versus BMS/SOC/temperature/PV/load; only optionally test the
   equal-bound `Blo=Bup=+100 W` hypothesis after E0–E2. Do not assume equal
   bounds act as a fixed battery setpoint.

For any experiment, operator-reviewed preconditions/evidence are mandatory:

* Written operator authorization scoped to device `inverter_home`, experiment
  ID, bounded time window, max command count, max Gdes/battery magnitude,
  rollback/restoration and independent shutdown arrangement; separate gateway
  write authorization is not part of this phase.
* Readiness report `READY` with fresh fast electrical/battery measurements,
  fresh fault words with complete coverage and confirmed fault-free or no
  active documented/unknown bits, fresh operating state code 2, fresh energy
  storage mode 0, verified Remote1/Remote3 capability evidence, fresh dynamic
  BMS permission/limits (or an explicitly approved safe envelope; missing BMS
  permission must not be assumed), fresh BMS protection/alarm interpretation
  or approved handling of unresolved bits, exclusive control ownership with
  coordinated acquisition pause/handover, watchdog fallback plan (physical
  verification still required), captured restoration snapshot and accepted
  restoration plan.
* Required measurements: three-phase PCC active power/voltage/current,
  aggregate PCC power, inverter AC total/phases, battery V/I/P/SOC/SOH/
  temperature, PV/load, DC bus, grid frequency, operating state, mode, fault
  words, BMS limits/protection, independent CHINT/Emonio reference where
  available; all with timestamps/ages and missingness preserved.
* Independent PCC sign validation completed before interpreting command
  response; initial autonomous baseline recorded under comparable conditions.
* Expected command readback `raw_words` and decoded `Gdes/Blo/Bup`; expected
  measurement observations: gradual bounded response (not instantaneous exact
  setpoint), no uncontrolled export/import, no battery operation outside
  approved envelope/BMS/SOC/temperature limits, stable operating state.
* Suggested maximum test duration: short supervised window (e.g. 5–10 min per
  stage) with periodic evidence capture; no indefinite closed-loop run.
* Approved envelope: ARI only, low power (e.g. initially ≤ ±100–200 W subject
  to operator/BMS/grid limits), battery interval within verified dynamic
  permissions and SOC/temperature bounds, no grid-profile/export-limit violation.
* Abort conditions: any active documented/unknown fault, stale required
  measurement, BMS restriction/unknown permission, unexpected mode/operating
  state, lost communication/timeout unknown outcome, unexpected export/import
  direction or magnitude outside envelope, readback mismatch, watchdog event,
  operator stop, independent meter divergence.
* Restoration verification: restore timeout/action, passive setpoints and
  original mode in recorded order; verify raw readback, mode 0/self-use and
  autonomous state with independent measurements; preserve audit/evidence.
* Independent shutdown: qualified operator/electrical isolation procedure
  external to the software controller; software rollback is not a substitute.
* Evidence recording: timestamped raw words/requests/responses (private),
  sanitized audit, independent meter alignment, state/fault/limits/measurements,
  operator log, no credentials in logs.

No physical actuation is authorized by this plan.

## 18. Independent measurement validation procedure (Emonio P3)

Before any physical write experiment, an operator manually performs the
following validation under ordinary known electrical conditions (no automatic
load switching or electrical equipment operation by this software):

1. Record Emonio P3 location/model/firmware, CT model/rating/orientation,
   phase mapping, voltage reference point, sample rate and timestamp source.
2. Confirm CT arrow orientation and phase association without moving wiring;
   document any uncertainty and verify voltage/current phase sequence.
3. Under a known unambiguous grid import condition (load on, no/local PV or
   battery export expected if applicable), record simultaneous Emonio P3 and
   SOFAR PCC aggregate/phase active powers, grid voltages/currents, battery
   current/power and SOC; verify sign of SOFAR raw `0x0488` versus normalized
   EMS PCC sign (positive normalized import) and document synchronization
   offset.
4. Under a known unambiguous grid export condition (or safe observed reverse
   flow if already occurring naturally), repeat and verify opposite sign.
5. Repeat with battery charging and discharging if ordinary conditions allow;
   verify battery current/power sign positive charge/negative discharge and
   quantify inverter-vs-Emonio difference, latency/filtering and phase angle.
6. Preserve timestamps, measurement location/boundary, CT/PT assumptions,
   uncertainty, raw evidence and operator notes privately; never copy private
   measurement values into Git. Record normalized sign verification status and
   remaining boundary caveats in the authorization checklist.

## 19. Authorization checklist for next physical commissioning phase

- [ ] Separate written operator/electrical-safety authorization for ARI-only
      bounded experiment, maintenance window, roles and stop authority.
- [ ] Firmware/protocol applicability confirmed for ARI `V120005`/`01.36` and
      register semantics accepted; manufacturer/vendor clarification obtained
      for volatile/EEPROM endurance, FC06 vs FC16, grouped/atomic writes and
      Passive activation/precedence.
- [ ] Reviewed gateway **write** protocol/credential/allowlist design approved
      separately; read credential and production read-only protocol unchanged;
      exact device/slave/FC/address/width/value/rate/session authorization tested
      on simulated/bench gateway; no Omarchy write deployment before approval.
- [ ] Fresh dynamic BMS charge/discharge permission/limits source verified;
      derived U×I candidate semantics/voltage boundary/timestamps validated or
      explicitly excluded by approved safety envelope. Nominal ratings never
      substituted.
- [ ] Fresh complete fault-word acquisition and confirmed fault-free (or
      documented unknown bits handled by fail-closed abort), fresh operating
      state 2/energy mode 0, fresh BMS protection status, all required
      measurement freshness verified.
- [ ] Read-only acquisition expansion (exact FC03 intervals above) separately
      approved and gateway read allowlist reviewed if used; no competing
      master; acquisition pause/handover for control ownership tested.
- [ ] Watchdog timeout/action semantics and physical fallback behavior verified
      on bench/approved safe test before relying on them; minimum timeout and
      reset trigger resolved; independent electrical shutdown available.
- [ ] Independent PCC sign/phase and battery sign validation completed with
      Emonio P3/CHINT and documented.
- [ ] Restoration snapshot captured and verified; restoration/rollback tested
      on synthetic/bench hardware; operator intervention/abort criteria signed.
- [ ] Command rate/endurance policy approved; change-only/duplicate suppression
      and audit chain validated; no blind retry after timeout.
- [ ] Evidence capture/private storage and post-test service recovery checked.

## 20. Remaining blockers and explicit answers

* **Can current RS485 infrastructure support the proposed future command
  architecture?** Not yet as an active write path: existing ARI `remote_rtu`
  through authenticated SSH tunnel/gateway and read-only monitor/ownership are
  suitable physical-layer/read foundations, but the gateway/transport are
  FC03-only, have no write endpoint/write credential/write allowlist and no
  coordinated acquisition-to-control handover. A separate authorized
  write-capable controller/gateway design and bench validation are required.
* **Which dynamic BMS limits are actually available?** Only inverter-held
  configured current limits (`0x104B/0x104C`) and documented pack
  charge/discharge current limits (`0x0644/0x0645`) in stored evidence; no
  verified dynamic BMS power limits or charge/discharge permission/enables.
  Pack current limits are stale and dynamic authority unverified; no nominal
  rating substitution is permitted.
* **Which safety measurements remain missing or stale?** Fresh dynamic BMS
  permissions/power limits, fresh complete fault words (live ARI stale/partial),
  fresh BMS protection/alarm interpretation, fresh energy storage mode
  (`0x1110` stored only in old research evidence), sometimes DC bus/operating
  state (especially Labor), and Remote3/passive capability/configuration
  evidence in production storage are missing/stale. BMS alarm bit meanings and
  BMS current/temperature semantics remain unresolved.
* **Which additional read-only register requests are required?** Exact FC03
  intervals in section 6: `0x1100/4`, `0x1110/1`, `0x1180/4`, `0x1184/2`,
  `0x1187/6`, `0x0405/18`, `0x0432/12`, `0x0644/2`, `0x9000/4`, `0x900E/8`,
  `0x9016/2`, `0x104B/2`, with `0x0404/1`/`0x06CC/1` cadence review. All require
  separate approval; none were requested/modified in Phase 4.
* **Which write functions and command sequences are documented?** Registers
  are documented RW with grouping notes (`0x1184` length 2, `0x1187` length 6
  / `0x1189` length 4) and signed-I32 high-word-first; FC06/FC16 support and
  Passive activation/reset/periodic-refresh sequences are **not explicitly
  documented**. Model proposes FC16 for reviewed groups but marks all write
  plans non-executable.
* **Which command semantics remain unresolved?** FC06 vs FC16, atomic grouping/
  complete block/selector requirements, Passive activation sequence, Gdes
  tracking/accuracy/action under PV/load/BMS/grid/EPS, Blo/Bup equal-bound/
  clamping/window semantics (and 2021 Blo sign conflict), timeout reset rule/
  physical fallback, EEPROM/volatile endurance, restoration order physical
  behavior, and BMS override behavior.
* **Can the complete control session be simulated successfully?** Yes in
  synthetic in-memory tests: readiness→ownership→arm→prepare/validate→gateway
  authorization→simulated transmission→readback→independent state→physical
  feedback simulation→restore→autonomous with audit chain valid. This does not
  demonstrate physical inverter behavior.
* **Can communication failure and restoration be simulated reliably?** Yes for
  timeout unknown outcome/no blind retry, communication loss, Modbus exception,
  malformed response, delayed/clamped readback mismatch, unexpected state,
  watchdog timeout and restoration success/failure against the simulated
  register bank; physical fallback/restoration remains unverified until bench/
  supervised validation.
* **What additional operator authorization is required?** Written ARI-only
  bounded experiment authorization, gateway write architecture/credential/
  allowlist approval, any read-only polling expansion/higher cadence approval,
  controlled monitoring restart approval for deploying new read-only readiness
  route, maintenance window, electrical safety/independent shutdown, and
  manufacturer clarification where documentation is ambiguous.
* **Are we technically ready for the first physical Passive Mode experiment?**
  **No.** Synthetic architecture/tests and read-only readiness UI are ready as
  a foundation, but physical control is intentionally locked by multiple
  fail-closed blockers: no fresh verified dynamic BMS permission/limits, no
  fresh complete fault/BMS alarm evidence, missing production Remote3/passive
  capability evidence, unresolved watchdog/physical fallback/restoration and
  sign validation, unresolved BMS alarm/limit semantics, no authorized
  write-capable gateway/ownership handover, and unresolved write function code/
  activation sequence/endurance.
* **What exact blockers remain?** The checklist in section 19 plus production
  measurement/acquisition gaps in sections 3–6; none should be waived merely
  because synthetic tests pass.

## 21. Documentation uncertainty summary

The inspected manufacturer documents (2021 PDF and V1.22 workbook) are
documented candidates for firmware V120005/protocol 01.36 and V112351/01.08,
not firmware-specific validated protocols. Local read-only evidence verifies
capability masks and current register values only. All physical control effects,
write-function details, BMS dynamic authority, alarm bit meanings, watchdog
fallback, endurance and restoration behavior remain explicitly unverified.
