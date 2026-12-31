# Interactive physical inverter control (restricted preparation/review)

> **Current status note (2026-12-31 reconciliation):** Direct acquisition,
> diagnostics, queries, CHINT capture and the EMS research runtime remain
> read-only FC03-only. The interactive workflow below is a separate, explicitly
> enabled and independently authorized physical-control path; a subset of
> reviewed commands is physically commissioned per device as recorded in
> [control commissioning baseline](control-commissioning-baseline.md). The
> autonomous EMS controller is a separate explicitly deployed service (not a
> generic write path) and the unified Local/Manual/EMS operator workspace,
> terminology, confirmation dialogs, restoration transitions and remaining
> physical acceptance requirements are recorded in
> [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md).
> Earlier sections of this document preserve their original dated introduction
> and phase status (including "no physical write" statements that were true
> when written); treat the current commissioning baseline, capability matrix,
> authorization records, milestone record and tests as authoritative for what
> is currently enabled. No generic register write or automatic retry is
> introduced.

Status: 2026-12-17 (historical introduction), updated 2026-12-21 for equal
operator access. Branch `research/external-energy-management`. The interactive
panel is integrated into the existing EMS workspace. ARI (`V120005`/`01.36`)
and Labor (`V112351`/`01.08`) are both independently operator-configurable from
the 2026-12-21 correction: each requires explicit per-device enablement,
commissioned command list, active verified `remote_rtu` transport and
device-specific authorization/gateway rules. Historical introduction text
below records the initial implementation phase, before later supervised physical
commissioning.

## Viewer command progress and timing (v0.9.2.2, 2026-12-20)

The existing read-only `/ws/v1/measurements` stream also carries
`type: "control_progress"` messages. Each session-bound proposal, review,
Apply, Restore, reconciliation or session end has a server `operation_id`,
`device_id`, `session_id`, increasing `sequence`, `action`, `stage`,
`elapsed_s` and `finished`. Restore adds `kind`, `step` (one-based) and
`steps` from the actual plan. The optional `X-Control-Trace` request header
is a per-request display correlation value; it grants no permissions.
Messages are transient, coalesced per device and replayed on connect only
while active. The socket ignores inbound commands. A lost display connection
does not cancel a running worker. A browser that closes between HTTP requests
does not issue the remaining requests; check current session state before
taking further action. Never resend an uncertain write automatically.

The initiating browser measures the entire workflow with `performance.now()`
through receipt and parsing of the final response. Other tabs show elapsed
backend time for the current request. The 100 ms display tick is local.
The five-second advisory changes no deadline or outcome. Measurement events
still refresh live readings during execution; progress messages do not
trigger a state fetch. The gateway combines transmission, acknowledgement
and immediate FC03 readback. Local verification checks the returned words.
Neither verification nor the subsequent stored snapshot proves electrical
response.

Timing scopes (seconds unless marked):

* Physical audit `timing.total_s` is one execution body. It excludes
  `request_preparation_s` and final verification-event persistence.
  `review_s` can refer to an earlier POST. Activity and System Log show
  execution duration on physical rows. Restore sequence duration through
  the last attempted step is its cumulative `request_preparation_s` plus
  its `total_s`. It excludes final bookkeeping, state generation and
  the separate session-end request.
* `preflight_waits` are included in `preflight_s`. `gateway_timing` (ms)
  is inside `write_s`; `readback_verification_s` aliases local `readback_s`.
  `post_write_cycle_wait_s` measures a persisted snapshot lookup after
  queuing asynchronous refresh. It does not await a new electrical cycle.
* New `through_execution_s` spans the POST after body parsing through that
  step, including executor and lock waits. `inclusive_s` includes nested
  durations to that point. `Server-Timing` (ms) additionally covers worker
  completion, control state and response JSON generation. `session_wait`
  includes `command_lock`; `state` may include gateway probes and live
  snapshots. Do not sum nested totals. Browser duration and HTTP headers
  are not persisted.
* Each failed preflight attempt records fresh `freshness_blockers` details
  (measurement, source, observed time, stored IDs, age at attempt start and at
  the frame reference, classification and control threshold), split timings
  for frame assembly, persisted evidence and validation, plus bounded
  diagnostic block observations. When every remaining blocker is solely
  essential electrical/optional telemetry freshness, the retry requests a
  fresh cycle without repeating diagnostic plans that just completed; any
  diagnostic-derived or non-freshness blocker retains the full plan.
* Durable hash-chained evidence is written before live System Log projection.
  With live subscribers, projection is coalesced per device onto one bounded
  background worker and limited to the control request interval; absent
  subscribers it is skipped. Shutdown stops queued live work and joins the
  worker. Full history, reconnect catch-up and exports still query stored
  evidence. No progress ticks enter the measurement, audit or System Log stores.
* The session state label reads `Active · N min remaining`; its value still
  comes from `auth.session_remaining_s`, with no change to session logic.

### Integrated electrical response chart

The right-hand Inverter Control column below Experiment observation and
Commissioning contains a collapsible, compact **Electrical response** chart.
It reuses the shared SVG time-series renderer, stored history API, channel
mapping, qualification indicators and trend geometry; it adds no acquisition
path or storage. Available points cover Inverter AC, Grid (PCC), AC LOAD / EPS,
Battery, PV/DC input and Internal live channels with compatible units on shared
axes and separate synchronized plots for different units. Per-device browser
preferences retain channels, default 2-minute (or selected) time range, live
follow/pause, sample/step/trend layers, trend settings, axis bounds and
collapse state. Sample click inspection shows stored provenance and raw words.
Vertical markers come from persisted control audit evidence: verified readback
parameter changes carry concise labels (for example `Mode 0 → 3`,
`Bup 100 → 350 W`), while refused, failed, uncertain and unverified outcomes use
distinct marker classes and never appear as verified parameter changes. The
existing bottom Measurement history panel is unchanged.

## 1. Implemented operator controls and workflow

Opening the viewer → selecting ARI (`inverter_home`) → opening the EMS workspace
shows **Interactive physical control · ARI only · restricted**:

* **Request control session** creates a short-lived in-memory preparation
  session, captures an immutable original configuration snapshot (verified
  SHA-256) from persisted physical FC03 readbacks, records the live baseline,
  and opens a hash-chained control-audit session.
* **Proposed operator values** for the eight reviewed Passive/mode parameters
  plus preparation-only AC Power Regulation proposals (`0x1023`, `0x1024`,
  `0x1038`). Editing calls a validation endpoint only; it never transmits a
  physical command.
* **AC Power Regulation** compact section shows actual ARI/Labor readbacks,
  documented meanings/ranges/evidence, masks, firmware applicability and
  command availability for feed-in limitation/regulation method (`0x1023`),
  feed-in power limit (`0x1024`), Unbalanced Support (`0x1038`), PCC Purchase
  Control (`0x106A/0x106B`), PCC Power Bias (`0x1069`, strictly read-only),
  Peak Shaving mode/parameters (`0x1110=4`, `0x1130–0x1135`) and the documented
  self-use ΔP < 100 W deadband (no register). The mode selector enables 0
  Self-use and 3 Passive; Peak Shaving 4, TOU 1 and timed 2 are shown disabled
  as unavailable because their parameter blocks/firmware applicability are not
  established.
* **Command-specific physical readiness matrix** separates unresolved
  prerequisites for operating-mode selection, Passive scheduling/watchdog, AC
  power regulation and configuration restoration instead of applying one
  identical blocker list to every operation. All categories remain physically
  non-executable.
* **Review proposed command** validates changes and produces exact FC16
  candidate encodings, expected readbacks, changed values and the ordered
  restoration preview. Passive scheduling changes show *both* the legacy
  six-word `0x1187/6` and the V1.41/V1.43 ten-word `0x1187/10` candidates,
  both explicitly marked `firmware_write_applicability = unverified for
  V120005/01.36`; neither width is assumed executable. AC-regulation changes
  show grouped `0x1023/2` and single-word `0x1038` candidates.
* **Apply authorized settings** re-runs readiness/restriction evaluation and
  records the request in the audit chain. Because the exact unresolved
  prerequisites below are not satisfied, it returns `REFUSED_PRECONDITIONS_
  NOT_SATISFIED` with `executed=false`, `physical_transmission=false` and the
  full categorised blocker list; no transport/coordinator call is made.
* **Restore original configuration** prepares the ordered restoration plan
  (timeout/action → Passive scheduling block → energy-storage mode, plus the
  ten-word extended-schedule candidate and AC Power Regulation original
  candidates with a separate SHA-256 digest) from the captured snapshot and
  returns `PREPARED_RESTORATION_NOT_EXECUTED`; it never writes.
* **End control session** closes the session, finishes the audit session and
  releases session state.

A proposal is rejected for unknown fields, non-integers, out-of-range values,
`Blo > Bup`, or edits to read-only parameters.

## 2. Parameters, evidence and editability

| Parameter | Register | Type / unit / sign | Proposal | Current physical readback |
|---|---:|---|---|---|
| Energy storage operating mode | `0x1110/1` | U16 enum 0 self-use, 1 TOU, 2 timed, 3 Passive, 4 Peak Shaving | Editable proposal 0, 3 or 4 | 0 self-use |
| Communication timeout | `0x1184/1` | U16 s, 0 disables timeout | Editable proposal 0..65535 | 0 s |
| Timeout fallback action | `0x1185/1` | U16 enum; 0 Standby, 1 conflicts V1.22 restore previous vs V1.41/V1.43 Hold last state | **Read-only** (conflicting semantics) | 0 |
| Desired grid power — Gdes | `0x1187/2` | I32 W, high-word-first, + import / − export | Editable proposal within configured EMS research envelope | 0 W raw `[0,0]` |
| Lower battery power bound — Blo | `0x1189/2` | I32 W, + charging / − discharging; 2021 row conflict preserved | Editable proposal; `Blo <= Bup` | 0 W raw `[0,0]` |
| Upper battery power bound — Bup | `0x118B/2` | I32 W, + charging / − discharging | Editable proposal | 0 W raw `[0,0]` |
| Allowed feed-in power | `0x118D/2` | I32 W; V1.41/V1.43 labels/sign conflict with 2021/community | **Explicit ten-word extended scope only**; default read-only; not physically commissioned | 0 W raw `[0,0]` |
| Allowed grid import power | `0x118F/2` | I32 W; V1.41/V1.43 labels/sign conflict with 2021/community | **Explicit ten-word extended scope only**; default read-only; not physically commissioned | 0 W raw `[0,0]` |

Each row displays the actual physical register value/raw hex/timestamp, proposed
operator value, unit/sign convention, documented range and evidence source,
command availability, latest verified persisted readback, and its specific
restriction. Only parameters with established semantics for the reviewed field
are editable proposals; all physical execution remains restricted.

## 3. Live electrical response and history correlation

The panel places live measurements directly next to the controls and shows
normalized values, delta versus the session baseline, and separate raw words/
address/timestamp sources for: PCC L1/L2/L3 and total active power, inverter L1/
L2/L3 and total active power, battery voltage/current/active power, PV active
power, internal DC bus voltage, opposing phase power, total negative phase
power, operating state and actual energy storage mode.

Normalized values and raw original words are returned in separate
`live.normalized` and `live.raw` objects; no source value is silently replaced.
The panel confirmation states that negative phase power is descriptive, that
energy origin must be evaluated from the complete measured balance (PCC,
experimental load/DC input, inverter AC, PV and battery DC), and that ordinary
grid-powered battery charging is not a successful experimental energy-transfer
result.

Session/command events are persisted in the separate hash-chained control audit
store (never production measurements) and exposed as non-measurement vertical
markers in the existing Measurement history chart through
`GET /api/v1/devices/{device_id}/control-events`. The chart, sample/trace/trend
layers and raw evidence remain unchanged; no database schema migration was
required.

## 4. Physical communication and safety boundary

The physical architecture remains single-owner per inverter:

`viewer → EMS control controller → authenticated SSH tunnel → gateway →
FTDI RS485 → selected ARI or Labor`.

No second Modbus master, serial port open, shared write credential or
unrestricted gateway write endpoint is introduced. Each inverter has its own
device-bound authorization, gateway channel, owner-only command token and
exact command rules. ARI and Labor production acquisition both use their own
reviewed `remote_rtu` interfaces; SOLARMAN V5 is never a write transport.
Delta capacitors remain permanently connected; no configuration is offered to
disconnect them.

## 5. Exact unresolved restrictions and physical executability

The panel returns granular blocker codes grouped by category rather than a
generic `physical_execution_disabled` or `BLOCKED_BY_BMS` message:

* **Confirmed electrical restrictions:** none confirmed in the latest physical
  snapshot (24/24 mask-supported fault words read zero, state on-grid `2`);
  unresolved BMS alarm bit 28 is preserved as unknown and is **not** treated as
  an established unconditional charging prohibition because +90…+140 W charging
  is observed while it is set.
* **Missing firmware/protocol documentation:** V120005/01.36 applicability of
  six-word vs ten-word Passive write width/FC16 grouping/order; timeout action
  1 conflict; `0x118D`/`0x118F` naming/sign/order conflict.
* **Unverified command semantics:** watchdog reset/fallback physical behavior,
  Passive retention of Unbalanced Support individual-phase behavior, register
  persistence/write endurance, restoration order physical verification.
* **Unverified battery permission:** no validated BMS charge/discharge
  permission/enable register; dynamic `0x0644/0x0645` authority/units/boundary
  and configured limits are not verified external-control permission.
* **Missing diagnostic documentation:** `0x9016` bit 28/BMS protection bit
  meanings, V1.22 fault-map applicability to V120005/01.36 and mask-unsupported
  fault words.
* **Missing implementation:** write-capable physical command gateway endpoint/
  credential and integrated single-owner coordinator handover are not deployed;
  interactive apply/restore has no physical transport path.
* **Missing operator authorization / validation:** no short-lived ARI-only
  operator authorization/grant, approved power envelope, independent shutdown
  confirmation or completed Emonio PCC sign/phase/CT validation.

**Which controls are physically executable now: none.** Session request,
proposal editing, review, audit and restoration preview are functional.
`Apply authorized settings` and `Restore original configuration` are
deliberately restricted and return exact blocker codes; no physical write is
sent. No battery/grid protection setting is exposed or changed.

## 5a. AC Power Regulation and separate prerequisites

See [AC power regulation and command readiness](research/ac-power-regulation-and-command-readiness.md)
for manual V13.2 findings, actual ARI/Labor register comparison, command-specific
readiness matrix and ranked experiments. Physical execution remains unavailable
for every category; no allowlist or gateway change was made for this update.

The compact AC Power Regulation evidence table also exposes the seven
highest-priority remote power-scheduling candidates as **read-only research
inventory**: `0x1105` enable flags, `0x1106` active output percentage limit,
`0x1107` active input percentage limit, `0x1108` reactive-Q target, `0x1109`
PF target, `0x110A` active limit change rate and `0x110B` reactive response
time. Persisted targeted-research readbacks are shown for ARI and Labor
alongside documented revision conflicts, mask evidence, grouping notes and
restoration cautions; none has an editable proposal or physical command path.
Any future commissioning remains separately authorized and must first resolve
firmware-dependent flag bits, paired/block grouping, percentage versus power
semantics, priority versus Self-use/Passive/feed-in/PCC controls, electrical
effect and exact original-word restoration.

## 6. API routes

* `GET /api/v1/ems/devices/{device_id}/control` — panel state, parameters,
  live normalized/raw measurements, restrictions, session, and newest-first
  recent events (bounded newest 20 across control/physical audit chains using
  bounded metadata SQL before decoding only selected payloads; all existing
  fields, readiness, telemetry, authorization and restoration checks remain
  unchanged).
* `POST /api/v1/ems/devices/{device_id}/control/session` — request session.
* `POST /api/v1/ems/devices/{device_id}/control/propose` — validate/store
  proposed values only.
* `POST /api/v1/ems/devices/{device_id}/control/review` — exact candidate review.
* `POST /api/v1/ems/devices/{device_id}/control/apply` — restricted apply
  request with structured refusal/blockers and audit.
* `POST /api/v1/ems/devices/{device_id}/control/restore` — restoration preview
  with structured refusal/audit.
* `POST /api/v1/ems/devices/{device_id}/control/session/end` — end session.
* `GET /api/v1/devices/{device_id}/control-events` — bounded command/session
  event markers for measurement history (`view=activity` returns the read-only
  canonical Activity Log for the device).
* `GET /api/v1/activity` and `GET /api/v1/devices/{device_id}/activity` —
  read-only canonical Activity Log over completed sessions, preserved
  control/physical audit chains, physical commands and independently observed
  state/fault evidence, with filters, pagination, facts/facets, measurement
  history links and CSV/JSONL export. See [activity-log](activity-log.md).
* `GET /api/v1/system-log` and `WS /ws/v1/system-log` — persistent real-time
  System Log consolidating audit/control, communication, inverter, BMS, meter,
  fault/protection, acquisition, gateway/transport and storage events, with
  filters, historical pagination, safe exports and read-only live streaming.
  See [system-log](system-log.md).
* Existing readiness routes remain GET-only; no generic raw-register or `/write`
  endpoint exists.

## 7. Deployment and verification

The updated monitor service was restarted in a controlled way (only the
monitor service; tunnel/gateway unchanged) and the panel is live at the local
viewer. Production read-only acquisition remained successful for ARI and
Labor. Private browser evidence was captured outside Git
(`/tmp/opencode/arisoft-interactive-control-live.png` and the synthetic
workflow screenshot from tests).

Automated coverage added:
* `tests/test_interactive_control.py`: session/snapshot/audit, proposal
  validation and read-only rejection, exact six/ten-word review candidates,
  firmware-unverified labels, structured apply/restore refusal, independent
  per-device Labor capability state, event markers, audit-chain/physical-
  transmission invariants.
* `tests/test_interactive_control_browser.py`: real browser session request,
  proposed edit without transmission, review, refused apply, restoration
  preview, end session and history command markers.
* Existing control/EMS/command/history/browser tests updated only for the new
  section/buttons and route contract, with no physical write tests against
  hardware.

## 8. Operator next steps

1. Inspect the deployed restricted panel and use session/review to prepare
   bounded parameter investigations; use exact blocker codes to drive the
   remaining work.
2. Obtain manufacturer confirmation for V120005/01.36 write width/grouping/
   order, fallback/watchdog semantics, `0x118D`/`0x118F` signs, BMS permission/
   alarm definitions and fault-map applicability.
3. Complete independent Emonio PCC sign/phase/CT validation and an approved
   ARI-only operating envelope with independent electrical shutdown.
4. Only after those prerequisites, separately authorize and deploy the guarded
   single-owner physical command gateway path; then enable physical apply/
   restore and test restoration under supervision. Until then all controls
   remain review/preparation-only.


## 9. Restricted authorized execution for exact 0x1038 (deployed 2026-12-17)

The physical command gateway is deployed on Omarchy and the viewer apply/
restore path is wired only for the exact reviewed Unbalanced Support command
`0x1038/1` FC16 `{0, 1}` on ARI (`inverter_home`, `V120005`, protocol `01.36`,
channel `inverter_1`, slave 1). A short-lived owner-only authorization file
(default `~/.config/ari-sofar-monitor/physical-command-authorization.json`,
`0600`, absent unless explicitly confirmed) must contain exact scope,
timestamps, separate command-token path, max commands/session duration and
`explicit_write_authorization`, `operator_on_site`,
`independent_shutdown_ready` all true. Without it, apply/restore remain
restricted preparation/refusal only.

Authorized execution is command-specific: other proposed changes are refused;
preflight requires fresh electrical telemetry including signed AC LOAD, grid
state 2, mode self-use/Passive, mask-supported `0x1038`, Parallel Control
`0x1035=0`, complete supported fault words with no active/unmapped bits and
zero BMS protection-word bits. Unresolved BMS alarm bit 28 is preserved as a
warning, not an unconditional charging prohibition; Passive/watchdog, Emonio
validation and unknown BMS charge-permission registers are not unrelated
prerequisites for this command. Acquisition is briefly paused/drained before
fresh pre-write readback and write+readback, then resumed; readback must match
the proposed value. Other commands remain prepared-only/refused. Physical
audit/command evidence is hash-chained separately with truthful
`physical_transmission` flags; software restoration is the exact inverse
`0x1038` write and is not an independent electrical shutdown. The first
supervised physical sequence was subsequently authorized and executed: the
single FC16 `0x1038: 1 -> 0` request transmitted once was rejected by the device
with Modbus exception 0x04 (server device failure); fresh readback remained `1`,
restore returned `ALREADY_ORIGINAL_NO_WRITE` without transmitting, the session
ended, and the temporary authorization was removed. No retry or additional
register write occurred.

## 10. Remote on/off 0x1104/1 — implemented, gated and commissioned (ARI Self-use 2026-12-19)

Status 2026-12-19: the exact single-word FC16 `0x1104/1` `{0 power off, 1 power
on}` control is software-implemented behind an explicit `remote_on_off`
authorization opt-in and exact deployed gateway rule verification. It was
physically commissioned for ARI `inverter_home` `V120005`/`01.36` Self-use on
2026-12-19 and is exposed with normal **Inverter AC** controls in that mode;
uncommissioned, mode-limited or gateway-unavailable states remain in the
Commissioning section. It is never presented as electrical isolation or
independent shutdown. See section 31 for the persisted commissioning evidence.

The original 2026-12-18 implementation baseline is retained below:

* Scope kind `remote_on_off`, register `0x1104`, width `1`, allowed values
  `{0, 1}`; explicit opt-in field `remote_on_off` adds only this scope.
* Capability resolution exposes software implementation, firmware registration,
  gateway rule availability, operating-mode applicability, physical
  commissioning and active authorization separately. Self-use/on-grid
  applicability is verified; Passive/other modes fail closed; physical
  commissioning remains false.
* `gateway/config.py` and capability matching know the exact `0x1104/1` rule
  shape. On 2026-12-18 the reviewed read-only `0x1104/1` FC03 interval was
  deployed (gateway read intervals `34 → 35`) and production monitor
  candidate10 acquisition was deployed, followed by the exact
  `0x1104/1 {0,1}` FC16 write rule and matching gateway source patch at
  `18:22:24Z` (exactly 6 command rules preserving all five prior rules, 35
  read intervals, unchanged serial/auth/channel ownership, no quarantine).
  Fresh post-deployment ARI readback `[1]` (power on) was verified at
  `18:23:28Z` with `remote1_mask 0x000FFFFFFFFF0FFF` supporting offset 4.
  Production capability reports `gateway_capability_available=true`,
  `verified_supported`; explicit `remote_on_off` opt-in is
  `available=true`/`offered=true` and included in `request_fields`. Backups,
  diffs, checksums, staged validation and `rollback.sh` are retained in the
  owner-only `remote-on-off-write-deploy-20261218T182224Z` directory.
* Preflight requires exact scope, only the `remote_on_off` change, remote1 mask
  support, persisted/fresh `0x1104` readback, fresh electrical/fault/BMS
  evidence, on-grid state 2 and verified Self-use mode for apply. Restoring
  captured original `[1]` from a verified operational stop `[0]` does not
  require on-grid state 2, but still requires verified mode readback, all
  other authorization/mask/readback/freshness/fault/BMS protections, and fails
  closed if mandatory evidence is unavailable; only documented
  `RemoteShutdown` fault 162 is excluded for that specific restore. It warns
  that the V1.22 write-address note `0x10A5` is an apparent typo, that
  power-off is operational only, and that interactions/power-off recovery are
  unverified; manufacturer docs do not guarantee RS485/remote restart while
  stopped, so local LCD Switch On recovery and independent electrical shutdown
  remain required.
* Verified execution requires FC16 acknowledgment plus exact immediate FC03
  readback; readback is persisted as auxiliary evidence and audit/verification
  records. Restoration uses exact captured original `[0]`/`[1]`; ordered
  restoration places it after remote power block/feed-in and before
  schedule/mode where present. Standalone recovery skips unchanged
  schedule/mode preflights only when restoring `0→1` power-on from verified
  operational stop. Uncertain-write reconciliation and standalone recovery
  support `0x1104` synthetically. No automatic retries.
* Browser tests confirm collapsed Commissioning placement, missing-gateway
  disabled state and a synthetic gateway-supported apply/restore flow.
  Detailed evidence/blockers: [remote on/off 0x1104 control](research/remote-on-off-0x1104-control.md).


## 10. Restricted authorized execution for exact 0x1110 operating mode

The same deployed physical gateway/authorization/readback/restoration/audit
path now supports the exact single-register FC16 command `0x1110/1` with values
`{0, 3}` (0 Self-use, 3 Passive), in addition to the exact `0x1038/1` `{0, 1}`
command. Gateway config accepts exact reviewed single-word rules only; the
viewer authorization file scope is either `0x1038`/`[0,1]` or `0x1110`/`[0,3]`
and cannot cross-execute the other command. The operator selects `3 · Passive`
or `0 · Self-use` in the existing viewer, reviews the exact FC16 candidate,
applies once with fresh pre-write readback, immediate post-write readback and
audit, and restores the captured original mode through the same path.

Mode preflight requires masks supporting `0x1110` and the stored Passive
schedule, fresh stored schedule/timeout readbacks, captured original mode,
operating state 2, fresh electrical telemetry, complete supported fault words
with no active/unknown bits, and zero BMS protection bits. Stored zero
schedule parameters are explicitly reported as active non-neutral setpoints
(zero grid target, zero battery power window, ambiguous zero grid bounds);
`timeout=0` means no automatic fallback; restoration is an explicit inverse
`0x1110=0` write and not an independent electrical shutdown. Unresolved BMS
alarm bit 28 is preserved as a warning. The unrelated rejected `0x1038`
installer-configuration write is not a prerequisite. No physical write or
authorization file exists yet; see
[operating-mode-0x1110-commissioning](research/operating-mode-0x1110-commissioning.md)
for exact deployment and operator authorization prerequisites.


## 11. Restricted six-word Passive scheduling path and recovery

The same physical command path now supports exact six-word FC16 `0x1187/6`
Gdes/Blo/Bup scheduling within explicit per-field authorization bounds
(`Blo <= Bup`) **only after Passive Mode `0x1110=3` is activated and verified**;
Self-use scheduling attempts are refused before transmission. The ten-word
`0x1187/10` / `0x118D–0x1190` path is implemented as a separate explicit
`passive_schedule_extended` scope (default six-word behavior unchanged),
including exact ten-word restoration and recovery; its unresolved 0x118D/0x118F
sign/scope conflict is preserved as a warning and it is not physically
commissioned. Watchdog `0x1184/0x1185` remains stored `0/0` disabled/inert; no
automatic fallback is assumed. The viewer uses existing
Gdes/Blo/Bup inputs to review/apply the six-word block and mode as separate
commands, preserves the immutable captured original snapshot, tracks
`current_verified` after each readback-verified write, and restores original
schedule then original mode in order. For the stale-telemetry restoration
problem, restore polls fresh acquisition for a bounded period only when all
blockers are transient freshness blockers; any fault/BMS/authorization/protection
blocker refuses immediately. See
[passive-scheduling-0x1187-commissioning](research/passive-scheduling-0x1187-commissioning.md).


## 12. Deterministic on-demand control acquisition and restoration state tracking

The production operating-state starvation root cause was adaptive latency-window
deferral: one slow `0x0404` read (389 ms at 10:30:53 UTC) raised the state
scheduler's estimate above the remaining cycle margin; because deferred
measurements make no new latency samples, the slow sample stayed in the 120 s
window and the state read was deferred for the exact 119.8 s window duration.
The previous priority-refresh path was only triggered after a physical write,
so it was never activated before the first preflight/readiness evaluation.

The viewer now actively requests fresh acquisition through the existing
single-owner worker **inside each physical preflight evaluation**, scoped to
the minimum reviewed evidence the command requires. The worker forces optional
`state` (`inverter_operating_state`) and `dc_bus_voltage` reads regardless of
adaptive deferral, skips metadata reserve for the bounded on-demand interval,
and executes only the command-specific reviewed diagnostics plans/blocks:
schedule `0x1187/6` preflight refreshes `fault_status`, `bms` and
`passive_configuration` (`passive_timeout_group` + `passive_setpoints` for
0x1184/2 and 0x1187/6); mode `0x1110` preflight refreshes `fault_status`, `bms`,
`energy_storage_mode`, `passive_configuration.passive_timeout_group` and
`passive_scheduling.passive_scheduling_block` (0x1187/10 already carries
Gdes/Blo/Bup and the preserved read-only 0x118D/0x118F fields, avoiding
duplicate reads); Unbalanced Support refreshes `fault_status`, `bms` and
`energy_storage_mode`. During an explicit on-demand priority request the
worker drains that bounded requested block subset in the same electrical cycle
through the same serialized mask/allowlist transport path (a newer priority
generation, pause, or serial/transport error stops the drain); periodic and
continuous-hold diagnostics still execute at most one reviewed request per
cycle. No redundant full-plan `command_request` refresh runs
before preflight, and a previous asynchronous `post_write` priority request is
cleared before the next command's narrower preflight so it cannot inflate or
delay that wait. Freshness thresholds, gateway bounds, exact pre-write gateway
readback and electrical/protection checks are unchanged; stale values still
refuse fail-closed rather than being skipped. An inactive/operator-paused gate
is never resumed silently. Apply keeps its bounded freshness-only recovery wait
(default 20 s); restore keeps the default 90 s bounded freshness-only wait
(maximum 120 s). Any non-freshness blocker still refuses immediately without
transmission.

After a verified physical write the immediate gateway FC16+FC03 readback is
verified in the command response, and the full post-write telemetry refresh is
requested asynchronously through the same single-owner worker (never awaited by
apply/restore). The apply/mode-change response also returns a
`timing` (`physical_command_timing_v1`) breakdown: review time, preparation
time, each preflight acquisition wait (requested plans/blocks, waited seconds,
evaluation seconds, blockers), pre-write readback, write call (FC16 plus
immediate gateway FC03 readback), readback verification, asynchronous
post-write refresh request and total time. The same breakdown is shown per
command/restoration step in the workspace Advanced diagnostics view.

For production verification without physical writes, the read-only endpoint
`POST /api/v1/ems/devices/{device_id}/control/preflight-verification` actively
requests the same on-demand control acquisition and evaluates the operating-mode
apply/restoration preflight functions without creating an authorization file or
opening a physical command client. Its response reports per-evaluation and
per-measurement acquisition timestamps, ages, thresholds, acquisition duration
and preflight result, and confirms normal adaptive acquisition resumes.

The viewer keeps four explicit states separate: immutable captured `original`
configuration, last readback-verified applied `current_verified` configuration,
current persisted/fresh physical readback, and `proposed` values. Apply and
restore preflight report them in `state_tracking`. Restoration compares current
physical readback against the last verified applied value (or the restoration
target for an already-restored device), not against the immutable original, so
restoration proceeds inside the original authorized session after successful
parameter changes. An unexpected physical value blocks restore; exact pre-write
gateway readback remains mandatory before any restoration write.


## 13. Prepared adjustable battery charging windows and observation hold

The existing viewer control panel now offers a prepared Passive charging-window
selector for `0/0/100 W`, `0/0/200 W`, `0/0/300 W` and `0/0/400 W` (Gdes=0 W,
Blo=0 W; reviewed Bup upper bound 400 W) and constrains the Bup proposal range
accordingly; the gateway rule expansion from `bup_max_w = 100` to `400` is
prepared but not deployed until separately authorized.

For bounded electrical observations, the existing on-demand acquisition
mechanism supports a read-only sustained control hold
(`POST /api/v1/ems/devices/{device_id}/control/observation-acquisition`) that
forces `state`/`dc_bus_voltage` and keeps reviewed control diagnostics plans
non-deferred until the bounded expiry or explicit stop, then resumes normal
adaptive acquisition. Freshness thresholds and protections are unchanged. See
[adjustable-charging-windows-0x1187](research/adjustable-charging-windows-0x1187.md)
for the prepared sequence, recording plan, measured grid-import abort criteria
and authorization scope.


## 14. Manual Research Control panel

The existing EMS workspace now includes an ARI-only **Manual Research Control**
section for interactive authorized experiments without OpenCode executing each
step:

- Interactive Bup slider (`0–400 W`, 1 W steps) synchronized with a precise
  integer number input; Gdes=0 W and Blo=0 W are fixed for manual Passive
  charging experiments. Explicit **Apply Bup** proposes, reviews and executes
  only the exact six-word `0x1187/6` command and displays the verified immediate
  gateway readback.
- Manual Self-use (`0`) / Passive (`3`) selector with explicit **Apply mode**
  through the exact authorized `0x1110/1` command and readback.
- Starting an authorized session automatically starts one continuous bounded
  deadline-aware control acquisition hold (`reason=research_session`) through
  the same single-owner worker; ending the session stops it. The panel displays
  hold state and remaining duration.
- Live individual inverter and PCC L1/L2/L3 phase powers, battery charging,
  PV input, DC bus voltage and signed LOAD are displayed with existing
  normalization; server-side trapezoidal sample integration reports session
  and current-setting energy in Wh with gap exclusion (never fabrication) and
  resets the current-setting window after each verified physical write.
- Parameter-change markers include explicit `parameter_changes` and change
  labels (e.g. `Bup 100 → 110 W`) in the existing hash-chained physical audit
  events consumed by the historical trace marker overlay.
- Remaining authorization time, session time, command budget (used/remaining
  including restoration reserve), restoration-required differences and an
  explicit **Restore verified original configuration** button are shown.
- Experimental grid-import abort criteria are configurable only inside an
  active session within bounded hard limits (total/phase/rolling margins and
  window energy margin) and can recapture the live PCC baseline. Browser
  evaluation reports OK/BREACH with thresholds and current values and blocks
  increasing Bup while breached; the warning explicitly states these are
  experimental abort criteria relative to the captured baseline, not an
  inverter protection or fault, and can be adjusted within the bounded envelope
  in Advanced before the next session if the experiment intentionally imports
  from the grid; mandatory electrical, BMS, freshness and preflight protections
  are unchanged.
- Read-only/control API additions: `POST .../control/research-envelope` and the
  existing `POST .../control/observation-acquisition` endpoint; no new physical
  register writes or gateway changes were introduced during development.


## 15. Dedicated Inverter Control workspace redesign (2026-12-17)

The operator control workflow now lives in a dedicated full-width **Inverter
Control** workspace opened from the main viewer button (`#control-open`). The
EMS shadow research workspace, its navigation button, duplicated panels and
frontend module were removed from the viewer UI; EMS backend/history data
remain intact for retained historical evidence. The viewer now exposes
electrical monitoring and physical inverter control as its two primary
functions.

- Primary controls: operating-mode selector with explicit Apply and compact
  Gdes/Blo/Bup controls (slider + precise integer input each) showing actual,
  proposed and verified readback for every schedule word. One explicit **Apply
  schedule** sends only the exact six-word FC16 `0x1187/6` block in verified
  Passive Mode. Reviewed manual bounds are Gdes `-500..+400 W`
  (`+` grid import / `−` export), Blo `-200..+400 W` (`+` battery charging /
  `−` discharging) and Bup `0..400 W` (positive maximum charging), clipped by
  configured EMS limits with `Blo <= Bup` enforced and updated in both the
  authorization envelope and restoration tracking. Apply is gated on the
  verified actual operating mode from the control-state endpoint
  (`mode_control.current_verified_mode`, with `actual_physical_mode`/readback
  fallback), never on the UI selection or an un-applied draft; Self-use
  disables Apply with an explicit Passive Mode (mode 3) readback-verification
  message while the backend Passive preflight refusal remains intact. Every
  other disable reason (missing/expired authorization, bounds/Blo-Bup
  validation, or a grid-import-criteria breach blocking an increase) is named
  in the visible schedule hint, never a silent disable.
- Unbalanced Support (`0x1038`) remains grid-current imbalance compensation,
  not a per-phase active-power setpoint; `0x10EB–0x10EE` calibration registers
  are never exposed or written. No verified per-phase active-power setpoint
  register exists for V120005/01.36 in the reviewed evidence, so per-phase
  active-power control is unavailable; only the aggregate three-phase Passive
  Gdes/Blo/Bup targets are exposed.
- Live electrical measurements (battery, PV, DC bus, PCC, inverter AC phases/
  total and signed LOAD) and two live SVG trend graphs (power and PCC phases)
  are shown beside the controls, with session/current-setting integrated
  energy from the existing sample integration. The compact controls,
  measurements and graphs fit together at the operator's ~1024 px screen.
  Graphs use the shared gap-aware measurement chart renderer (same proven tick/
  step-trace geometry as measurement history), readable axes and units,
  consistent series colours, an always-visible zero reference, and labelled
  markers from verified physical-change audit events; series are unfilled line
  traces, never filled polygons.
- Experimental grid-import criteria are evaluated only during the verified
  experimental interval (after a readback-verified physical setting differs
  from the captured original baseline), relative to the captured baseline;
  Self-use/baseline acquisition never reports an experimental breach, mandatory
  electrical/BMS/freshness protections remain separate and unchanged, and a
  baseline is recaptured only by explicit operator action, never automatically.
- The control-state endpoint reads persisted/cached worker evidence only and
  never triggers fresh acquisition; each request deduplicates per-device
  evidence reads and uses the additive `auxiliary_blocks_control_latest`
  index. Session-mutating commands serialise on a separate command lock while
  the short session lock is held only for in-memory snapshot/mutation and is
  not held across serial/gateway waits or DB evidence reads. The workspace
  updates chart paths/axes and audit event rows in place and coalesces poll
  renders, while preserving freshness, preflight, readback verification,
  counters, session limits, restoration reserve and authorised write scope.
- The obsolete pre-deployment placeholder restrictions
  (`physical_command_gateway_not_deployed`,
  `interactive_transport_execution_not_implemented`) are no longer emitted;
  with a valid short-lived owner authorization present the
  `operator_authorization_not_granted` restriction is also suppressed so an
  exact authorized six-word schedule review is `authorized_review_available`;
  any remaining
  non-executable reason (for example values outside the active authorization
  bounds) is returned in `non_executable_reasons` and shown in the UI instead
  of a bare `prepared_review_only`. BMS charge/discharge permission and
  dynamic-limit uncertainty remain explicit diagnostics; passive schedule
  preflight still enforces BMS protection words/bits, alarm warnings, fault,
  electrical and freshness protections. Command preflight first evaluates the
  already persisted telemetry through the same fail-closed freshness and
  protection policy; only missing or stale required evidence triggers a
  bounded priority refresh through the existing single-owner worker. A stale
  or missing numerical battery pack/configured current limit is treated as a
  freshness blocker and retried only within the bounded window; a real safety
  blocker stops without waiting or bypassing. Passive schedule preflight
  requests both `battery_limits` and `battery_configured_limits` (and
  restoration excludes both so restoration remains available if limits change
  or become stale). Post-write telemetry refresh is requested asynchronously
  through the single-owner worker so the apply response does not block waiting
  for every diagnostics plan; the next preflight/restore still requires fresh
  telemetry with unchanged thresholds. The viewer subscribes to the existing
  measurement WebSocket cycle events so live electrical cards refresh while a
  command is in flight, without a second acquisition worker; chart redraws are
  skipped when the sample/event signature is unchanged.
- Authorization is a compact dialog opened from the workspace status strip when
  needed. The single visible acknowledgment checkbox (unchecked by default)
  covers on-site presence, independent-shutdown readiness and bounded physical
  write permission; no affirmative safety assertion is auto-populated. The
  dialog shows experiment name, session duration in minutes, maximum physical
  commands, the concise authorized control scope and **Authorize & start
  session**; the existing operator identity is reused and detailed technical
  scopes/validity are behind an expandable section. The action calls
  `POST .../control/authorization`, which validates all three explicit
  server-side confirmations and writes the existing owner-only short-lived
  authorization file atomically using a local owner-only workstation template
  (serial/token paths are not committed or returned in public payloads).
  `POST .../control/authorization/revoke` removes an unused authorization. When
  a session is active the dialog stays out of the control/measurement flow.
- **Restore original configuration & finish** is the single completion action:
  it verifies restoration, ends the session, stops the continuous acquisition
  hold and removes the authorization file (`revoke_authorization=true`).
  Backend `end_session` refuses `unrestored_settings` while verified current
  values differ from the captured original, and keeps the session/hold active.

The reviewed experimental authorization bounds are up to **30 commands**,
**180 minutes (10800 s) session duration** and **195 minutes (11700 s)
authorization validity**: validity is the selected session duration plus a
bounded **15-minute (900 s) restoration allowance**. The viewer validates the
whole-number minute range before enabling authorization and shows the derived
validity/limit message before a request is sent. The viewer pre-fills
practical defaults (20 commands, 60-minute session, 75-minute validity) and
shows session/authorization time in minutes and hours; explicit requests above
the reviewed maxima or with validity shorter than the selected duration plus
allowance are rejected. Restoration-only authorization remains separately
bounded at 600 s session / 900 s validity: two commands for legacy mode+schedule
sessions, or three commands when a complete captured `0x1105/5` remote block
is also present (remote block restored first, then schedule, then mode). The
selected session duration stops experimental Apply (with a reserved restoration
window and a 10-minute advance expiry warning), while restoration remains
available through the authorization's bounded restoration allowance and, after
authorization expiry, through an explicit restoration-only grant. Longer
sessions do not relax owner authorization, exact command scopes,
electrical/protection/freshness requirements, physical readback verification,
restoration reserve or independent shutdown readiness. The continuous read-only
control hold is bounded to at most 11700 s and remains limited by the active
authorization; mandatory electrical protections and freshness thresholds are
unchanged.

### Expired-grant and exhausted-budget recovery (physical commissioning)

Never restart the production monitor while a physical original is unresolved.
Experimental authorization and restoration authorization are separate. When the
original experimental grant is missing, expired, has exceeded its session
duration, or no longer has enough experimental command budget/time to restore,
an on-site operator can explicitly create a **restoration-only** grant bound to
the immutable session ID, original snapshot digest and exact captured original
values. It allows **only Restore**, never experimental Apply, and has its own
fresh two-command / ten-minute / fifteen-minute-validity budget. Normal Apply
reserves the commands and time needed to restore, stops experimental Apply
before a short restoration window, and shows remaining session time and an
early plain-language warning.

In the viewer, **Restore original configuration & finish** is the single
operator workflow. If experimental authorization has expired or been exhausted,
that action explains in plain language that the inverter still differs from the
captured original, opens the existing authorization dialog in restoration-only
mode, and requires the explicit on-site, independent-shutdown and restoration
authorization confirmations. After confirmation it creates the restoration-only
grant, restores the captured original, verifies every readback, closes the
session and removes the authorization. No experimental controls are enabled by
this path. If restoration is partial or a physical readback fails, the session
and audit remain active and no automatic retry occurs; the operator can
explicitly request a fresh restoration-only grant after confirming the fault or
communication issue is resolved.

If the currently running service predates the restoration-only endpoint, use
the separately tested `tools/recover_active_session.py` with an owner-only
immutable capture and the workstation's existing owner-only gateway template.
Preparation does **not** transmit a command; execution requires separate,
explicit on-site authorization and independent shutdown readiness. The tool
requests fresh worker telemetry, evaluates the existing command-specific
preflights, pauses and drains only the existing worker, performs FC03 pre-write
readback, sends exact FC16 `0x1187/6` original words **while Passive**, requires
immediate gateway FC03 verification, resumes acquisition, refreshes preflight,
then sends FC16 `0x1110/1` captured Self-use and verifies both mode and schedule
readbacks. For captures with a complete remote-power original block it restores
the exact `0x1105/5` original words first, using the same preflight/readback/
audit/journal rules; older captures without remote fields remain unchanged. It writes append-only recovery attempt/audit evidence, computes
current verified state from persisted physical audit when needed, stops without
automatic retries on failed/uncertain outcomes, and revokes its separate grant
after both final readbacks match. A later attempt requires a new explicit grant
and journal path; earlier evidence is never overwritten. It never opens a serial
port or starts a worker. Do not run it if another controller is writing.

The original session must remain available until reconciliation. New sessions
persist an owner-only original snapshot and record its digest in the hash
chain before any write. On service interruption, the saved original and verified
command audit are loaded into a **recovery-only** session: Apply and End remain
disabled. If persisted physical changes exist, the same restoration-only
workflow restores and verifies the exact original first; if the hardware already
matches the original, `POST .../control/reconcile` requests fresh read-only FC03
worker observations of mode, timeout/action, all three original schedule values
and (when captured) the exact original five-word remote-power block, records
reconciliation in the audit, and then the operator ends the original session. Never equate an expired grant or a browser restart with
physical restoration. Recovery is blocked if the audit chain or original
snapshot is invalid.
- Diagnostics, raw parameter readbacks, protocol/authorization/session details,
  restrictions, review/restoration evidence and hash-chained audit events are
  collapsed into one separate **Advanced** view. Advanced parameter/AC/event
  tables are built from real DOM `<tr>`/`<td>` rows (never row-object strings)
  with normal cell wrapping and horizontal containment. Existing electrical
  protections, BMS/freshness preflight, exact reviewed scopes, gateway
  restrictions, no-retry behavior and per-device capability gating are unchanged.
- Verified with synthetic/simulated hardware in backend and browser tests,
  including operator authorization, Passive mode apply, Bup apply, refused
  unrestored termination, ordered restore verification, session end and
  authorization cleanup. No physical writes were transmitted during development
  or deployment.


## 16. Real-time AC power regulation 0x1105/5 — prepared commissioning scope

The same restricted physical-command framework now implements the exact
contiguous five-word FC16 block `0x1105/5` covering `0x1105` power-control
flags, `0x1106` active export limit, `0x1107` active import limit, `0x1108`
signed reactive-Q target and `0x1109` signed PF target. `0x110A/0x110B` remain
read-only/out of scope. Reviewed flags are bits 0 active limits, 1 reactive
enable and 2 reactive mode (0 Q / 1 PF; bit 2 requires bit 1); higher bits are
excluded. Raw bounds are flags `0..7`, limits `0..1000` (×0.1 %), Q
`-1000..1000` (signed I16 ×0.1 %), PF `-100..100` (signed I16 ×0.01 p.u.).
Inactive-field changes, mixed non-remote proposals, mode outside verified
Self-use `0` for apply, missing remote readback/mask, authorization mismatch
and all existing electrical/fault/BMS protections block before transmission.

The existing Inverter Control workspace exposes one compact AC regulation
function selector with Reactive Q / Power factor / Active output limit /
Active input limit controls using the existing propose → review → apply →
readback → restore path; one Apply derives the selected target flags while
preserving unrelated enable bits and verified unchanged setpoints in one
atomic five-word block (Q is physically commissioned; PF/output/input are
implemented and ready for supervised commissioning, not physically
commissioned). Each session captures immutable original remote
values/raw words and a separate remote snapshot SHA-256, tracks
`current_verified`, and restores the exact original five-word block first
(disabling remote control before any schedule/mode restoration). Gateway
config accepts an exact five-word `remote_power_block` rule with per-field
bounds and independently checks signed words/flags before serial transmission;
deployment of that private rule and monitor code remains separately
authorized. Restoration-only renewal and standalone recovery include the remote
block when captured (three-command restoration budget: remote, schedule, mode)
while old captures remain compatible. No physical write was transmitted during
development; see
[remote-power-block-0x1105-commissioning](research/remote-power-block-0x1105-commissioning.md)
for the exact supervised first-command procedure and evidence gaps.

## 17. Integrated instrument control panel (unified workspace)

The separate full-screen Inverter Control drawer is removed. The existing
**Inverter Control** button now toggles a compact, collapsible control panel
inside the main electrical instrument; closing it restores the unchanged
monitoring view. The main instrument's animated AC bars, phase/PCC/DC/battery
measurements, internal measurements, four-quadrant diagram and history charts
remain visible and are reused without duplicated measurement cards or charts.

Controls are grouped by electrical function: operating mode (commissioned
Self-use/Passive); Passive battery/grid scheduling (Gdes/Blo/Bup with Blo≤Bup,
shown only when Passive is verified); and AC power regulation. Reactive power
target is the physically commissioned `0x1105/5` command; Power factor and
active input/output limits are implemented through the same authorized
`0x1105/5` command and marked ready for supervised commissioning / not
physically commissioned. The panel exposes only functions authorized by the
current scope; inactive/unavailable functions remain clearly identified.
Reactive command values (percent/raw), measured inverter Q, baseline Q and Δ
from baseline are visually distinct; command sign and measured reported sign
are labelled separately and no power base or %→var conversion is claimed.
Self-use collapses the entire Passive scheduling group without reserving an
empty grid column and without warning banners. A compact session toolbar keeps
session state, remaining time/commands, Restore & finish and a compact
authorization dialog; neutral experimental states are separated from
actionable warnings and critical alerts (see section 18).

Measurement History includes an optional, collapsed **Baseline comparison**
feature with concise Capture/Recapture and Clear actions and an immediately
visible active/inactive state. It compares a captured recent window of
persisted snapshots (baseline mean, current, observation mean and Δ for
battery, PV, inverter P/Q, phase powers, PCC P/Q, signed LOAD and DC bus);
comparison cards and horizontal scrolling appear only when a comparison is
active and expanded. Baselines persist locally until explicitly recalculated
or cleared and are never silently recaptured or tied to measurement
acquisition/persistence. The existing history
chart adds a Signed AC LOAD group, baseline reference markers and uses existing
gap-aware samples, auto/manual scaling, zero reference, event markers and
30 s/1 min/5 min windows. Technical control diagnostics, timing and audit
details are rendered only in the existing Diagnostics utility. No gateway
permission, physical command scope, acquisition owner or backend control contract
was changed.


## 18. Repeated 0x1105/5 reactive-Q corrections, quantitative criteria and workflow states

**Root cause of repeated Q refusals.** Production audit rows showed two
verified `0x1105/5` FC16 writes and readbacks (`-10 -> 0`, `-23 -> 0` restored)
while the persisted auxiliary diagnostics for `0x1105-0x1109` still carried
old `2026-12-14` timestamps with the original block. Subsequent applies
compared those stale persisted words with the session's verified applied block
and refused with `persisted_remote_power_mismatch` before reaching the fresh
gateway FC03 pre-write readback. The correction keeps the mandatory immediate
gateway pre-write readback, immediate post-write readback match, configuration
consistency checks, electrical/BMS/freshness protections and exact restoration.
After a verified `0x1105/5` apply/restore, the immediate gateway FC03 readback
words are persisted (raw words first, then decoded values) via the existing
additive auxiliary-evidence tables so the next preflight sees current evidence.
In addition, a persisted block that is demonstrably older than
`session.current_verified_at` is treated as stale evidence with an explicit
warning (`persisted_remote_power_evidence_stale`) rather than blocking an
apply/restore; fresh gateway FC03 pre-write readback still verifies the live
device matches the last verified state (or original restoration target).
Genuinely newer/fresh persisted external configuration differences still block
(`persisted_remote_power_mismatch` / `unexpected_physical_remote_power_difference`).
Repeated Q adjustments require no session restart.

**Panel states and alert hierarchy.** Verified differences from the captured
original are normal neutral session state ("Session experiment active —
original configuration differs ...; Restore & finish returns exact original"),
never a permanent yellow/red restoration warning. Yellow actionable warnings
are reserved for conditions requiring action: grid-import criteria breach,
authorization/session time or restoration-only authorization needed. Prominent
critical alerts are shown for confirmed active faults/BMS protection,
uncertain/readback-mismatched physical writes and failed restoration. The
mandatory electrical/BMS/freshness readiness summary is shown separately from
the experimental grid-import criteria.

**Reactive presentation and fine resolution.** The panel shows proposed
(requested command %) Q target with raw value, verified command target, measured
inverter Q total (reported register sign), instrument baseline Q and Δ from
baseline (observation mean). Command sign (`+` inverter-end leading / `−`
lagging) and measured reported sign are explicitly separate; the power base is
not claimed and no `% → var` conversion is inferred. Slider and numeric entry
use authorized bounds with 0.1 % (one raw step) resolution and client/server
validation; no authorization scope was expanded.

**Baseline/observation workflow.** The integrated panel contains a compact
five-phase workflow: baseline acquisition → verified application → settling
(10 s after verified change) → observation → restoration, with baseline/
observation durations and sample counts and the last verified timestamp.
Research baseline capture/recapture is available beside the workflow (bounded
criteria margins remain in the collapsible criteria config), and the existing
instrument timestamped baseline strip remains available for measurement
baseline Q/Δ. Experimental criteria rows show criterion, actual, threshold,
baseline, interval, first-exceeded time and current vs historical-only
violation status. Evaluation tracks first/last exceeded and cleared timestamps
per criterion for the current observation window, persists across refreshes,
and resets when a new verified setting or criteria/baseline recapture starts.
Instantaneous PCC import/export, 3-sample rolling mean, window gross import/
export energy, net energy (import − export), baseline-equivalent import and
additional import relative to baseline are distinguished; session-wide
integrated energy remains separate from the current-setting window.

**Panel cleanup and verification.** The restored `0x1105` readback response and
diagnostics stay out of the primary panel as raw JSON; the primary panel shows
plain-language verified readback summaries while Diagnostics retains exact
proposed/readback/preflight/persisted evidence. A DOM child-append bug that
produced `[object HTMLSpanElement]` in the energy row is fixed by appending
elements (not string-coercing them). Unavailable Passive scheduling is collapsed
in Self-use so the adaptive grid uses two balanced columns. Existing WebSocket
stream, single-owner acquisition, themes, short/long history windows and gap
handling are unchanged; no gateway permission, command scope or new UI framework
was added. Focused synthetic tests cover repeated Q applies with delayed
diagnostics, persisted immediate readback evidence, fresh external mismatch
blocking, quantitative current/historical criterion tracking, workflow phases,
neutral/actionable/critical alert separation, 0.1 % validation, baseline Q
presentation and DOM cleanup.

## 19. Readable professional instrument pass

The existing integrated instrument (no new workspace, overlay, dashboard or
parallel measurement system) was audited at computed-style level and updated
to a readable operator scale while preserving the three themes and their
semantic palette:

* Ordinary text uses sans-serif at 14–16 px where appropriate; secondary text
  is at least 12–13 px; section headings are 16–18 px; important electrical
  measurements, reactive setpoints, baseline values and control summaries use
  20–26 px; inputs and buttons are 14–16 px with approximately 36–44 px
  operator control heights. Monospace is retained for numerical measurements,
  register values and technical data. No visible text remains below 12 px at
  100% zoom.
* The integrated panel separates Authorization, Active session, Electrical
  readiness, Command permission and Restoration status. Broad readiness is
  shown as limited when BMS diagnostics are unverified, with the explicit
  operator clarification that this is not a confirmed active fault; command
  permission remains conditional on fresh electrical/protection preflight for
  every Apply. Raw readiness codes, blockers and authorization metadata remain
  in Diagnostics. A green/ready claim is never shown while protection evidence
  is limited.
* Layout removes duplicated descriptions and nested card borders. In Self-use
  the compact operating-mode card no longer consumes half the panel width;
  Passive scheduling collapses completely when inactive. The reactive control
  card and experiment observation column are arranged side by side on desktop
  so requested/verified/measured reactive values, grid import/export, battery
  power/change, DC input power, signed LOAD, additional import vs baseline,
  observation duration and criterion status remain visible during adjustment.
* Reactive power adjustment adds minus/plus 0.1 % step buttons, keyboard
  ArrowUp/ArrowDown (0.1 %) and PageUp/PageDown (1 %) support, a large 0.1 %
  numeric input, and a fine-adjustment slider window around the verified
  setpoint clamped to the existing authorized bounds. Changes never transmit a
  physical command automatically; the explicit Apply button remains mandatory.
  Requested/verified command percent, measured inverter Q in var, baseline Q
  and Δ from baseline remain distinct; the power base is not assumed.
* Experiment observation now shows a compact readable summary (grid now,
  rolling mean, additional import vs baseline, battery/change, observation
  duration/samples, DC input power, signed LOAD and criteria status). The full
  quantitative criteria table, raw energy breakdown, protections note and
  criteria margins are available in an expandable section; actual violations
  remain visible in the prominent yellow breach banner and auto-expand the
  detailed table. Session-wide energy and current-setting energy remain
  separate.
* The authorization dialog is larger (up to 900 px wide at desktop), with
  20 px title, 14–15 px fields/check text, 40–44 px inputs/buttons and 18 px
  checkboxes. All existing consent confirmations and restrictions are
  preserved.
* Verification covers 100 % browser zoom at 1024×1024, 1280×800 and 1920×1080
  in Dark, Light and Instrument themes, with screenshots captured outside Git
  in `/tmp/opencode/readability-*.png`. Affected control/browser regression
  checks validate changes; full regression follows
  [testing-workflow](testing-workflow.md) triggers. No physical writes are performed during interface
  verification; Labor and delta capacitors remain untouched.


## 20. Restored instrument proportions and explicit experimental policies

The section 19 global readability expansion was reverted for the measurement
instrument. `base.css`, `layout.css`, `measurements.css` and `science.css` are
back to the established `963c0b2` instrument proportions (header/navigation,
device selection, AC/PCC tables, animated bars, DC/battery/internal panels,
four-quadrant plot, history, row heights and the three theme token palettes).
No global minimum font sizes or minimum control heights are imposed. The
integrated Inverter Control panel was restyled to reuse the same compact mono/
instrument typography, palette, border and spacing language; the five status
states remain distinct but are consolidated into one inline status strip
instead of five bordered cards. The live AC keys and measurement tables remain
immediately visible below the panel at 1024×1024, and Self-use still collapses
Passive scheduling without reserving an unused column.

### Experimental policies (historical compatibility)

New manual research sessions no longer present a policy selector and always use
the characterization observation behavior (`inverter_characterization`). The
strict baseline-relative policy remains supported for previously authorized
sessions, persisted recovery captures and explicit legacy API requests so
historical evidence and active-session semantics are never silently
reclassified:

* `battery_charging_no_additional_grid_import` (**Battery charging without
  additional grid consumption**, strict legacy): preserves the existing
  baseline-relative quantitative criteria defaults (60 W total, 40 W per-phase,
  30 W rolling total, 20 W rolling per-phase, 0.25 Wh additional imported
  energy; editable within the reviewed 200 W / 2 Wh envelope). An already
  strict-authorized session keeps blocking increases in Gdes/Blo/Bup while a
  criterion is breached; reductions and restoration remain available. Criteria
  remain experimental acceptance/abort criteria, never electrical protections.
* `inverter_characterization` (**Inverter characterization**, default for new
  manual sessions): records all active/reactive power, phase, PCC, signed
  LOAD, battery, PV, DC bus and grid import/export energy flows and displays
  the strict baseline-relative grid-import criteria as quantitative
  observational rows only. Reference margins never report a blocking breach or
  prevent intentional setting changes; physical command bounds, session
  duration/command budgets, BMS/electrical/freshness protections, gateway
  validation, readback verification and restoration remain unchanged. Actual
  physical command ranges are not expanded by either policy.

The stored policy remains bound to the authorization/session and cannot be
silently changed inside an active session; POST `.../control/research-envelope`
rejects an `experimental_policy` change with `experimental_policy_fixed`. A
session request whose policy differs from the active authorization is refused
with `experimental_policy_mismatch`; physical apply/restore also rechecks policy
binding. Authorization files/recovery captures without an `experimental_policy`
field keep the legacy strict semantics. Baseline recapture remains an explicit
operator action and never occurs automatically. Resetting an active criteria
window archives recorded violation entries in session `research_violation_history`
(and audit evidence) rather than silently erasing them. No physical write path,
gateway scope, acquisition owner or restoration contract was changed by the
policy/interface work.

## 21. Operator layout, PCC sign presentation and baseline clarity (2026-12-18)

The original measurement instrument proportions remain authoritative:
`base.css`, `layout.css`, `measurements.css` and `science.css` measurement
presentation were not changed. This pass is confined to the integrated
Inverter Control panel (`inverter-control.js`, `control.css`) and the
instrument baseline toolbar labels/presentation.

* **Compact control groups.** Passive scheduling uses one aligned row per
  Gdes/Blo/Bup field (label and command semantics, actual/proposed/verified
  values, slider, numeric input, unit); requested and verified values remain
  visually distinct. The reactive block keeps its 0.1 % step buttons, numeric
  input, fine slider, explicit Apply, three distinct proposed/verified/measured
  KPIs and commissioned/prepared separation. Operating mode, scheduling,
  reactive regulation and experiment observation are arranged without excessive
  nested cards; lengthy policy, raw energy, criteria formulas and historical
  violation detail remain behind the existing expandable section. Current
  violations and critical warnings stay prominent without auto-expanding the
  large detail table. Restore & finish is shown during an active session.
* **Consistent signed PCC presentation.** The instrument continues to display
  original signed SOFAR PCC telemetry. The control panel's Grid now summary now
  displays that same stored signed value from
  `manual_research.live.normalized[...].raw_value` instead of the inverted
  normalized value, and uses the instrument's arithmetic-sign colour class.
  Backend normalization, criteria inputs, energy integration and reported
  measurement values are unchanged. Normalized import/export criteria
  calculations (rolling mean, additional import, criteria details) are
  explicitly labelled as normalized backend values, and physical import/export
  direction is still marked unvalidated. Gdes command semantics remain labelled
  separately as command input semantics (`+ import / − export`).
* **Simplified experiment observation.** The summary presents Grid now
  (original SOFAR sign, unvalidated), Battery charging (signed battery power and
  charge/discharge state), Additional import (normalized vs baseline),
  DC input power, Signed LOAD, Duration, Criterion status and normalized rolling
  mean. Policy/energy/criteria prose is behind the existing expandable details
  section; detailed rows are unchanged.
* **Distinct baselines.** The main measurement instrument no longer carries a
  permanent baseline panel. Measurement History contains the optional,
  collapsed, display-only **Baseline comparison** (timestamped comparison;
  concise Capture/Recapture and Clear actions; active state shown on the
  summary; no comparison cards or horizontal scrolling while inactive). The
  server-side **Research baseline** used by experimental criteria remains a
  separate explicit **Capture/Recapture research baseline** action in
  Experiment observation. Neither baseline is merged, silently recaptured or
  calculated differently, and experimental evidence is unaffected by clearing
  the instrument comparison.
* **Consolidated status.** Session, authorization, readiness, command
  permission and restoration remain compact inline states; repetitive default
  instruction text is no longer permanently shown, routine states stay neutral
  and actionable/critical restoration and criterion warnings retain warning/
  danger emphasis. Readiness wording is concise while technical details remain
  in tooltips/Diagnostics.

Synthetic browser coverage adds the PCC raw-vs-normalized sign and colour
equality check, normalized calculation labelling, expandable detail checks,
instrument/research baseline distinction and compact styling, Passive-mode
measurement visibility at 1024×1024, and restoration-required warning state.
Verification uses synthetic/offline fixtures at 1024×1024, 1280×800 and
1920×1080 in Dark, Light and Instrument themes; no physical writes are
performed.


## 22. Simplified single-operator authorization and longer bounded sessions (2026-12-18)

* **One concise authorization dialog.** The three repetitive confirmation
  checkboxes were removed from the visible dialog. The dialog now primarily
  contains experiment name, session duration in minutes (default 60, maximum
  180), maximum physical commands (bounded at 30), a concise authorized
  control scope and one deliberate **Authorize & start session** action. A
  single visible acknowledgment statement (unchecked by default) explicitly
  covers on-site presence, independent electrical shutdown readiness and
  bounded physical command permission; the button remains disabled until it is
  deliberately checked. The server still requires all three explicit
  confirmations (`operator_on_site`, `independent_shutdown_ready`,
  `explicit_write_authorization`), preserves authorization-file validation and
  audit evidence, and no physical write occurs before explicit authorization
  and Apply. The existing operator identity is reused without repetitive entry;
  detailed technical scope, operator identity, validity derivation and policy
  notes are collapsed in an expandable technical section.
* **Consistent characterization behavior.** New manual sessions use the
  existing inverter-characterization behavior without a policy selector. The
  strict baseline-relative grid-import criteria remain calculated, displayed
  and recorded as quantitative research observations (instantaneous grid
  power, rolling means, import/export energy, additional imported energy vs
  baseline, exceeded reference values, battery charging energy and observation
  duration) without automatically blocking otherwise authorized manual
  controls. Previously authorized strict sessions and missing-policy legacy
  authorization/recovery evidence retain strict semantics.
* **Longer bounded sessions.** Default session duration is 60 minutes, maximum
  is 180 minutes (updated 2026-12-23 from the previous 120-minute limit), and
  authorization validity is derived as the selected duration plus a bounded
  15-minute restoration allowance (maximum 11700 s / 195 minutes). Gateway
  grant validation and the continuous read-only acquisition hold are aligned
  to 11700 s to cover the full authorization window; restoration-only grants
  remain 600 s session / 900 s validity. Session/authorization time is displayed in
  minutes and hours, with a 10-minute advance warning before expiry and an
  explicit session-duration-reached warning. Experimental Apply still stops at
  the session duration and reserves restoration commands and time; restoration
  remains available through the authorization allowance after session duration
  and, after authorization expiry, through the explicit restoration-only
  grant. Sessions are never automatically extended and authorizations are
  never automatically renewed. Command budgets, register bounds, gateway
  validation, protections, freshness requirements, readback verification and
  restoration ordering are unchanged.


## 10. Device-independent multi-inverter control (2026-12-18)

The permanent Labor-forbidden restriction is removed. Control availability is
now resolved per configured inverter from explicit device configuration,
firmware/protocol profile, register definitions, persisted capability masks,
active communication transport and per-device commissioning:

* Device TOML fields: `protocol_version`, `control_enabled`,
  `control_commissioned_commands` and optional `control_disabled_reason` (flat
  keys or `[devices.control]` with `enabled`, `commissioned_commands`,
  `disabled_reason`). An explicit empty `commissioned_commands` list disables
  inherited commissioning even for ARI firmware.
* `control_capabilities` / `capabilities` in `/control` state and
  `manual_research.authorization_setup` reports each command and function as
  implemented, firmware-registered, firmware-supported, transport-supported,
  commissioned, available, unavailable or unsupported, with reasons. Both
  `V120005`/`01.36` and `V112351`/`01.08` are firmware-specific command-support
  profiles for the reviewed FC16 command families; neither profile implicitly
  commissions a device. `firmware_write_verified` remains historical ARI
  physical-evidence metadata and does not block operator commissioning.
* Commissioning is explicit per device: an omitted or empty
  `control_commissioned_commands` list makes no command available. ARI and
  Labor production configuration enable control independently and list their
  supported commissioned commands; physical commissioning evidence remains
  bound to the exact inverter/firmware/protocol identity and is never copied
  from ARI to Labor.
* Physical writes require an active verified `remote_rtu` transport (each
  inverter's own reviewed gateway channel), a separate owner-only command token,
  per-device authorization template and exact deployed command rules; SOLARMAN
  V5 is never a write path for any inverter. Deployed gateway status also
  binds `protocol_version` so a firmware/protocol identity mismatch fails
  closed.
* Authorizations use per-device paths (`...-<device_id>.json`; ARI keeps the
  legacy default path), and templates may pin `device_id`/`firmware`/
  `protocol_version`. Workstation-local templates use
  `physical-authorization-template-<device_id>.json` (canonical for ARI too,
  with legacy ARI `physical-authorization-template.json` fallback) under the
  service user's local config directory or
  `ARI_SOFAR_PHYSICAL_AUTHORIZATION_TEMPLATE_DIR`; see
  [workstation authorization setup](workstation-authorization-setup.md) for
  the provisioning procedure. Sessions, snapshots, recovery captures, audit
  sessions, command plans, preflight checks and restoration all bind the
  selected inverter/identity/channel. Cross-device authorization reuse is
  refused.
* The gateway `[command]` identity fields (`device_id`, `firmware`,
  `protocol_version`, `channel`, slave/serial path) are configurable per
  gateway instead of fixed to ARI, while retaining exact FC16 allowlists,
  channel/serial binding and separate read/write tokens. The prepared Labor
  gateway uses `device_id = "inverter_lab"`, `firmware = "V112351"`,
  `protocol_version = "01.08"` and the same reviewed exact rule set.
* The UI navigation label and control-panel subtitle show the selected
  inverter; unavailable physical controls display a concise reason (for
  example SOLARMAN V5 read-only / dedicated RS485 required) while actual
  verified readbacks remain visible and technical details stay in Diagnostics.


## 11. Feed-in limitation 0x1023/2 and commissioning-label corrections (2026-12-18)

The existing AC Power Regulation section now integrates an explicit opt-in
**Feed-in limitation** control in the same compact panel (no new workspace or
overlay). It is visible when the selected device has the supported command
profile, active verified `remote_rtu` transport, explicit operator commissioning
for `feed_in_limit`, a verified deployed gateway rule and an authorization
including the `feed_in_limit` scope. ARI and Labor each require their own
commissioning/authorization; no ARI evidence is inherited. Authorization
remains default-off (`feed_in_limit: false`) and legacy payloads keep the
unchanged scopes `{operating_mode, passive_schedule, remote_power_block}`.

The scope is exact atomic two-word FC16 `0x1023/2`: reviewed modes `0`
(disabled) and `1` (default feed-in/anti-backflow) only, and power limit in
non-negative multiples of 100 W within signed-safe raw `0..32767` (identical
under U16 ×100 W and I16 ×0.1 kW). Ambiguous revision-conflicting modes 2/3
remain readback evidence only and are not offered, authorized or encoded.
Gateway preflight rejects other widths, modes, non-100 W steps, out-of-bounds
values or extra fields. Apply uses the
existing propose → review → fresh electrical/fault/BMS/mask/pre-write readback
→ single FC16 write + immediate FC03 readback → audit flow; restore writes the
exact captured original two-word block, and restoration-only renewal preserves
it only when the session actually used this scope. Grid-code profile and
mandatory protections are never written.

Capability/function status now explicitly distinguishes:
operating mode and six-word schedule are physically commissioned; reactive Q
inside `0x1105/5` is physically commissioned; **PF, active output/input limits
and Unbalanced Support are not physically commissioned** (PF/limits are
implemented/ready for supervised commissioning; `0x1038` was rejected once
with exception `0x04`); extended ten-word scheduling and feed-in limitation
are implemented but gated/not commissioned. Technical register details remain
in expandable Diagnostics.


## 23. Operating-mode-dependent controls and refusal clarity (2026-12-18)

The Inverter Control panel now resolves control availability from the selected
device/firmware capability profile, the current **verified** operating mode and
the existing authorized control scope. Capabilities expose an
`operating_mode_compatibility` matrix (`operating_mode_compatibility_v1`) with
all documented modes (`0` Self-use, `1` Time-of-use, `2` Timed, `3` Passive,
`4` Peak Shaving) and every reviewed control function. Each cell/function
distinguishes `applicable`, `not_applicable`, `applicability_not_verified`,
`awaiting_physical_commissioning` and `unsupported`.

* **Evidence-based mode matrix.** Self-use and Passive are offered and
  physically commissioned. Time-of-use, Timed and Peak Shaving remain off the
  ordinary mode selector (parameters/transition semantics unverified).
  Gdes/Blo/Bup are Passive-only; AC regulation (`0x1105/5`) is commissioned/
  applicable in verified Self-use only, with Passive interaction/precedence
  left `applicability_not_verified`. Feed-in limitation is documented for
  Self-use export restriction but its Passive behavior is not assumed
  (`applicability_not_verified`). PF/active limits, feed-in limitation,
  extended Passive scheduling and Unbalanced Support remain awaiting physical
  commissioning (Unbalanced Support was rejected once with exception `0x04`).
  Backend preflight enforces the matrix, including refusal of feed-in and
  Unbalanced Support apply in Passive/unverified modes; restoration remains
  available independently of mode changes.
* **Logical panel workflow.** Operating mode is the first control card and the
  actual verified mode is shown prominently. A changed proposed mode is shown
  as pending and does not activate controls until the physical mode write and
  readback verification complete. Passive scheduling is hidden completely in
  Self-use and shown in verified Passive. Normal operation shows only
  applicable/commissioned functions; uncommissioned or mode-limited functions
  are in an explicit collapsed **Commissioning** section with per-function
  status and accessible supervised commissioning controls (PF/output/input,
  opt-in feed-in limitation, opt-in extended Passive scheduling, plus
  read-only status for unsupported/rejected functions). Raw register
  addresses, repeated commissioning tags, long bounds prose and disabled
  unavailable mode options were removed from the main panel; technical details
  remain in expandable Technical details and Diagnostics.
* **Concise refusal feedback with exact Diagnostics evidence.** Pre-write/
  precondition/mode/authorization refusals in the main panel are short,
  human-readable messages ending in “No write sent.” The exact status code,
  category, blocker objects, `readback_error_category`, pre-write readback and
  timing remain in the live session Diagnostics and newly recorded audit event
  fields. No pre-write verification or protection was bypassed.
* **Observed `REFUSED_PREWRITE_READBACK_FAILED` investigation.** The two
  observed feed-in-limit attempts (one in verified Self-use, one after a
  readback-verified Passive transition) both refused with
  `readback_error_category=register_not_allowed` during the mandatory fresh
  command pre-write readback. The deployed gateway status advertised exact
  command rules for `0x1038/1`, `0x1110/1`, `0x1105/5` and `0x1187/6` but no
  `0x1023/2` rule, so the gateway rejected the command-readback request before
  any serial FC03 transaction. This was missing deployed gateway command
  capability/config for the uncommissioned feed-in scope, not an operating-mode
  restriction, not a failed FC03 acquisition and not evidence that the
  firmware lacks the function. The refusal remains fail-closed and the mode
  matrix keeps feed-in limitation uncommissioned (and Passive applicability
  unverified) until supervised gateway/readback commissioning is explicitly
  completed.


## 24. Capability-dimension split and missing deployed gateway rule (2026-12-18)

Following the observed `REFUSED_PREWRITE_READBACK_FAILED` with
`readback_error_category=register_not_allowed`, the capability interface now
explicitly separates five dimensions per command/function:

* `software_implemented` — implementation exists;
* `gateway_capability_available` / status / reason / observed time — the
  deployed gateway status advertises the exact reviewed rule (read-only bounded
  `GET /v1/status` probe using the existing read credential);
* `operating_mode_applicability_verified` — current verified mode is one where
  the function's applicability is established (feed-in only Self-use);
* `physical_commissioning_completed` — separate from software/gateway;
* `active_authorization_available` — whether the current short-lived
  authorization contains the exact scope.

The viewer’s Commissioning row shows **Gateway support unavailable** when the
deployed gateway status lacks the required rule (or the exact feed-in rule
bounds are not `[0,1]` mode / non-negative 100 W power). In that state the
feed-in controls remain visible as disabled with a short explanation, the
authorization opt-in is hidden/disabled, and backend authorization creation,
review/apply preflight and execution refuse before any pre-write readback or
serial transmission. Detailed probe status, per-command gateway capability,
control/family capability JSON and command preflight remain in Diagnostics.
Feed-in mode selectors expose only `0` Disabled and `1` Default feed-in /
anti-backflow. Later read-only authenticated `/v1/status` verification on
2026-12-18 confirmed the Omarchy gateway **already** advertises the exact
`0x1023/2` rule (5 rules total; bounds mode `[0,1]`, power `[0,500]` W; 34
allowlist intervals) and is healthy; no redeploy or Omarchy restart is needed.
Feed-in remains not physically commissioned; see
[feed-in-limitation-gateway-deployment-and-commissioning-plan](research/feed-in-limitation-gateway-deployment-and-commissioning-plan.md).


## 25. Software commissioning baseline and stability corrections (2026-12-18)

The authoritative status matrix, per-function commissioning checklist, bounded
procedures for remaining uncommissioned functions and communication-verification
contract are in
[control commissioning baseline](control-commissioning-baseline.md). No
physical write or gateway deployment was performed by this software pass; the
existing deployed gateway was verified read-only as already advertising the
exact `0x1023/2` rule plus `0x1105/5`, `0x1110/1`, `0x1187/6`, `0x1038/1` and
34 read allowlist intervals.

* Capability output now exposes explicit `physical_command_verified` and
  `restoration_verified` dimensions alongside implementation, deployed gateway
  capability, mode applicability, physical commissioning and active
  authorization. Configured commissioning alone never implies verification or
  restoration.
* Apply/restore outcomes now carry `result_classification`
  (`software_refusal`, `gateway_refusal`, `communication_failure`,
  `inverter_rejection`, `readback_mismatch`, `verified_readback`,
  `already_original_no_write`) and a `physical_command_verification_v1` record
  containing selected inverter identity, verified mode before/after, proposed
  value, encoded words, gateway response/Modbus ack or exception, pre-write and
  immediate readback, timing and preflight status. The same record is stored
  in the hash-chained physical audit and shown in Diagnostics.
* Persisted mode/schedule evidence older than the session's last verified
  physical command is handled as a stale-evidence warning rather than blocking
  repeated operations; the mandatory fresh gateway FC03 pre-write readback
  still verifies the live device, and genuinely newer mismatches still block.
* Restoration planning and command-budget reservation include an explicit
  temporary Passive prerequisite when a session returned to Self-use while a
  non-original schedule remained; restoration-only renewal permits this one
  bounded temporary step and still ends at the exact captured original values.
* Readback-mismatched or uncertain transmitted writes are tracked in session
  `uncertain_physical_writes`. Ending the session is refused until Restore &
  finish performs a fresh read-only gateway FC03 reconciliation readback and
  restores exact original words; reconciliation failure refuses without a
  write or automatic retry.
* The read-only deployed-gateway status probe caches transient failure
  results for 1 s (successful status 5 s), so gateway reconnect/deployment
  changes are observed promptly at the existing bounded probe rate.


## 26. Gateway read-only verification and commissioning readiness (2026-12-18)

Read-only authenticated `GET /v1/status` through the existing tunnel confirmed
the deployed Omarchy gateway is healthy and already supports all four
supervised viewer commissioning scopes:

* `0x1105/5` `remote_power_block` FC16 with exact bounds flags `0..7`,
  export/import `0..1000` (×0.1 %), reactive-Q `-1000..1000` (×0.1 %), PF
  `-100..100` (×0.01 p.u.) — used for reactive Q, power factor target, active
  output limit and active input limit;
* `0x1023/2` `feed_in_limit` FC16 with mode `[0,1]` and power `[0,500]` W in
  100 W steps;
* existing `0x1038/1 {0,1}`, `0x1110/1 {0,3}` and six-word `0x1187/6`
  schedule rules;
* 34 read allowlist intervals, serial `9600 8N1`, 20 ms gap, no quarantine or
  busy transaction.

No gateway redeploy/restart was performed or is required. ARI latest persisted
`0x1023/2` readback is `[0]`/`[0]` (disabled, 0 W) observed
`2026-12-18T16:39Z`; exact live pre-write gateway FC03 verification remains
mandatory. Viewer commissioning controls expose PF/active-output/active-input
under the existing Commissioning section and feed-in limitation with explicit
authorization opt-in, exact proposed/verified readback, timing, result
classification, hash-chained physical audit verification records and persistent
immediate feed-in/remote readback evidence. At that 2026-12-18 increment
Labor remained on its earlier read-only SOLARMAN configuration; the
2026-12-21 equal-access correction supersedes that restriction with explicit
per-device operator commissioning and its own remote-RTU gateway.


## 27. Physical commissioning completed and normal-interface integration (2026-12-18)

Rene's supervised ARI commissioning in verified Self-use mode (`inverter_home`,
`V120005`/`01.36`, channel `inverter_1`, slave `1`) completed all four reviewed
functions with Modbus acknowledgment, exact immediate readback and exact
captured-original restoration:

* Power factor 0.98 (`[6,1000,1000,0,98]` → restore `[0,1000,1000,0,100]`);
* Active output limit 90% (`[1,900,1000,0,100]` → restore original block);
* Active input limit 90% (`[1,1000,900,0,100]` → restore original block);
* Feed-in limitation mode 1 / 100 W (`[1,1]` → restore `[0,0]`).

All four audit sessions ended after verified restoration with
`restoration_verified=true`; physical audit records include identity, gateway
response, write acknowledgment, immediate readback, timing and verification
records; immediate readbacks for `0x1105/5` and `0x1023/2` persist in the
production auxiliary evidence. No active authorization file, unresolved
restoration or uncertain physical write remains. Exact session/timing evidence
is in [control commissioning baseline](control-commissioning-baseline.md).

### Capability and UI updates

* `CONTROL_COMMISSIONING_EVIDENCE` records are tied to exact device identity,
  firmware/protocol, operating mode and command mechanism. ARI Self-use
  evidence covers Q, PF, active output/input and feed-in; a different inverter
  identity with matching firmware does not inherit it.
* Reactive Q, power factor, active output limit and active input limit are in
  the normal AC regulation selector; feed-in limitation is in the normal panel
  but remains disabled until an explicit `feed_in_limit` authorization opt-in is
  selected. Only Unbalanced Support and unresolved extended Passive remain in
  the collapsed Commissioning section.
* The active-regulation line explicitly shows Q mode vs PF mode (mutually
  exclusive) or inactive, plus active-limit enable and values and current mode.
* The authorization dialog now lists each function with its required
  authorization scope and explicitly states that authorization scope is not an
  operating mode; Gdes/Blo/Bup remain Passive-mode dependent and feed-in
  remains explicit opt-in.
* The persistent "Limited — BMS unverified" readiness indication is broad
  read-only readiness disclosure (unknown BMS permission/dynamic limits/alarm
  bit and fault-map coverage), not an active preflight failure: every physical
  command preflight was READY with zero blockers and zero BMS protection bits;
  protections remain unchanged and alarm bit 28 remains a warning.
* The historical preparation-only audit session `f3beadf8-61d7-4bc0-8c4e-fe56d0933703`
  was reviewed read-only (three preparation events, zero physical commands or
  physical audit events, no recovery capture) and left untouched to preserve
  audit integrity; it is not an active session or unresolved restoration.

## 28. Gateway timeout distinction and zero-transmission session closure (2026-12-18)

A preparation-only session with zero physical commands failed `Restore &
finish` when a transient gateway `/v1/status` probe timeout made
`_physical_authorization_for` report the `remote_on_off` authorization scope
unavailable. Audit records confirmed zero `physical_commands`, equal original
and current verified values, and no uncertain writes; no physical transmission
occurred. The stuck session was safely closed through the existing end path
with authorization revoked.

* `restore()` now returns `ALREADY_ORIGINAL_NO_WRITE` without authorization
  revalidation, gateway probing or any physical restoration write only for a
  session demonstrably safe to close: no tracked differences, no uncertain
  writes, no recovery reconciliation, zero command count in physical/restoration
  execution state, no write-usage flags, and no transmitted/uncertain physical
  audit row. Sessions with any physical command attempt/write or uncertain
  outcome continue through the full authorization/restoration protections.
* Authorization validation now distinguishes transient gateway probe failure
  (`gateway_status_unavailable`, `REFUSED_GATEWAY_UNAVAILABLE`, `retryable`,
  `transient_gateway_unavailable=true`, no renewal prompt) from genuinely
  invalid/expired/out-of-scope authorization (`REFUSED_AUTHORIZATION_INVALID`,
  `physical_authorization_rejected`) and from actual restoration write/readback
  failure (`restoration_verified=false`). The viewer displays the gateway
  deferral separately and does not open the restoration-only authorization
  dialog for it.
* Investigation of the actual logs found the 4 s monitor network timeouts
  occurred despite gateway request success logs (exact address/quantity
  completed in 40–170 ms); the SSH tunnel over Omarchy Wi-Fi showed TCP
  retransmissions/DSACK/out-of-order packets. A separate serial timeout on the
  DC-bus register at 18:25:12Z triggered the gateway's conservative recovery
  window, and late/overlapping reconnects hit the non-blocking serial channel
  lock (`gateway_busy`). The worker's `transport_lost` classification marks
  acquisition offline for any such block failure and returns online on the
  next successful cycle. See
  [ARI gateway timeouts and zero-transmission session closure](research/ari-gateway-timeouts-zero-write-session-closure.md)
  for timestamps, log evidence, fix details and recommendations.
* Remote on/off physical commissioning is **postponed** because local LCD
  recovery is currently unavailable; no physical write was performed.

## 29. Compact authorization dialog and TOU/timed/Peak Shaving evidence decision (2026-12-18)

* **Compact authorization dialog.** The main dialog now lists the standard
  included controls by plain-language name (operating mode, reactive power
  target, power factor target, active output limit, active input limit and
  Passive Gdes/Blo/Bup schedule). Supported optional permissions are clearly
  labelled unchecked checkboxes by default: **Extended Passive schedule**
  (only when the backend contract and gateway/semantics capability permit it),
  **Feed-in limitation** (only when available) and **Remote start/stop** (only
  when available). Unsupported optional permissions remain hidden and
  disabled. Register addresses, exact scopes, bounds, protocol/contract notes,
  operator identity, policy/validity details and unresolved blockers are moved
  into the collapsed **Technical authorization details** section. Existing
  payload fields (`extended_passive_schedule`, `feed_in_limit`,
  `remote_on_off`), capability gates, server-side confirmations, restoration
  scopes and security behavior are unchanged.
* **Read-only timed enable status.** The documented `0x1112/1`
  `Timing_On_Off_Control` bitmask (`0` disabled, bit0 charge, bit1 discharge)
  is now exposed as a read-only AC regulation evidence entry
  (`timed_control_enable`) and mapped from persisted research evidence. It
  exposes no write, mode switch or schedule control.
* **No adequate write-side mechanism among TOU, timed or Peak Shaving.** The
  operating-mode matrix now records manual V13.2 references, documented
  high-level behavior and explicit evidence gaps for modes 1, 2 and 4.
  Time-of-use/timed selectors and rule blocks (`0x1111`, `0x1113–0x112F`)
  remain unacquired; Peak Shaving parameters (`0x1130/2`, `0x1132/2`) remain
  unacquired with conflicting 2021 names/directions and `0x1134/1`,
  `0x1135/1` remain mask-unsupported on both devices. No new gateway
  permission, physical write or control scope was added; see
  [readiness mechanism selection](research/ac-power-regulation-and-command-readiness.md#7-mechanism-selection-after-compact-authorization-review-2026-12-18).

## 30. Explicit electrical target organization and DC input terminology (2026-12-18)

The Inverter Control interface now names the electrical target location of every
control without changing command encoding, grouping, authorization, gateway
permissions, restoration or safety gates:

* **Operating mode** is labelled as the overall energy management strategy.
* **Grid (PCC)** contains the Passive Gdes target and feed-in limitation; the
  feed-in block moved out of the Inverter AC card but remains a separate
  `0x1023/2` command and opt-in scope.
* **Inverter AC** groups reactive Q target, power factor target, active output
  limit and active input limit. Requested/verified targets remain distinct from
  the measured inverter AC electrical value (`actual electrical measurement`
  meta), and verified readback targets are labelled.
* **Battery** contains the Passive Blo lower and Bup upper bounds. Gdes remains
  in Grid (PCC) and Blo/Bup in Battery, but the UI explicitly states and uses
  one atomic six-word `0x1187/6` Apply schedule write; no separate physical
  writes or changed command semantics were introduced.
* **Unbalanced Support** remains in the collapsed Commissioning section with
  its existing restrictions and now states its purpose: inverter phase
  compensation using PCC feedback. Unresolved/mode-limited mechanisms remain in
  Commissioning.
* **AC LOAD / EPS** is explicitly identified as monitoring only, with no
  independently commissioned direct power control.
* Concise plain-language descriptions were added to each group/control; register
  addresses and protocol caveats remain in tooltips or existing technical
  details. **PV production** was replaced by **DC input power** where the
  integrated panel describes the inverter's experimental DC input circuit.

Synthetic browser coverage asserts the organization, descriptions, tooltips,
monitoring-only scope, Commissioning description/restriction, DC input label,
and that Passive Gdes/Blo/Bup still produce exactly one six-word schedule write.
No physical Modbus write or configuration/gateway permission change is part of
this interface change.

## 31. Remote on/off `0x1104/1` physical commissioning evidence (2026-12-19)

Read-only review of the persisted audit and acquisition evidence confirmed a
successful supervised ARI (`inverter_home`, `V120005`/`01.36`) Self-use Remote
on/off commissioning session:

* **Session:** `90fd69d8-8db6-4225-b5bb-5f31e8318bfa`, started
  `2026-12-19T08:24:46.545870+00:00`, finished
  `2026-12-19T08:26:43.298267+00:00`, status
  `ended_after_physical_restoration`; control and physical audit hash chains
  both verified; recovery snapshot session
  `3e0c7dc4-dac4-4771-8a97-f9acde072326` records `remote_on_off_used=true`;
  original and final verified values match across all 17 captured fields and
  no unresolved restoration/active authorization remains.
* **Stop (`1→0`):** FC16 `0x1104` request
  `01 10 11 04 00 01 02 00 00 A6 D5`, acknowledged response
  `01 10 11 04 00 01 45 34`, write ACK, immediate gateway FC03 readback
  `[0]` matching expected `0` at `08:25:56.074456Z` (classified
  `verified_readback`).
* **Restore (`0→1`):** FC16 `0x1104` request
  `01 10 11 04 00 01 02 00 01 67 15`, acknowledged response
  `01 10 11 04 00 01 45 34`, immediate FC03 readback `[1]` matching captured
  original at `08:26:43.058543Z`; restoration sequence completed with
  `restoration_verified=true` and `uncertain_write_reconciliation=null`.
* **RS485 availability during shutdown:** persisted acquisition cycles
  continued with `communication_outcome=success` through the stopped interval
  (`08:25:56`–`08:26:43`), and fresh fault/BMS/mode auxiliary blocks were
  acquired successfully. Remote restart via the same channel succeeded.
* **Expected RemoteShutdown fault:** fault word 11 (`0x040F`, bit 1) decoded
  as fault 162 `RemoteShutdown` was the only active fault bit while stopped
  (first read `08:25:57.965Z`, present through `08:26:34.834Z`; no
  `unknown_active`). After restoration, fault words read all zero at
  `08:26:44.837Z`. Any other or unmapped active fault remains unexpected and
  blocking; existing apply/restore protections were not weakened.
* **Grid-connected recovery:** inverter operating state was `2` before the
  stop, became `0` while stopped, transitioned `1` after restore and returned
  to grid-connected `2` at `08:26:53.195Z`, with inverter/PV conversion
  resuming and remaining healthy afterward.
* **Signed AC LOAD during shutdown:** 44 persisted samples per channel during
  the stopped interval showed signed AC LOAD remained available and positive:
  total `160–170 W` (raw `[16]`–`[17]`), L1 `60–80 W`, L2 `0 W`, L3
  `90–110 W`; no negative/feedback samples occurred in this window. The load
  stayed energized while inverter AC conversion was `0 W`, consistent with an
  externally/grid-fed AC LOAD/EPS circuit; reported signs/raw words were
  preserved without adjustment.

Device-specific evidence `ari-remote-on-off-0x1104_1-2026-12-19` is now added
to `CONTROL_COMMISSIONING_EVIDENCE` and `remote_on_off` is commissioned for the
ARI `V120005`/`01.36` Self-use profile only. The UI exposes the commissioned
control with normal Inverter AC controls, shows the expected RemoteShutdown
distinction and not-electrical-isolation limitation, and retains explicit
`remote_on_off` opt-in authorization. Passive/other modes and all other
devices remain fail-closed; gateway permissions and configuration were not
changed and no additional physical write was performed during this review.

## 32. Operator status and command bar redesign (2026-12-20, v0.9.2.4)

The Inverter Control header is a compact operator status and command bar with
distinct areas: selected inverter and verified operating mode; authorization
status/expiry and remaining validity; active/inactive session and remaining
session time; electrical readiness; effective command permission; command
budget split; restoration status; latest command result and execution
duration. Broad screens use a horizontal one-row status strip; narrower screens
wrap into four or two columns without horizontal overflow. The existing
Session & authorization dialog and Restore & finish action remain in the bar;
technical identifiers and exact refusal/audit evidence remain in the
expandable Details view, Advanced diagnostics and audit logs. Operational
status colours use the shared status tokens and stay separate from electrical
measurement encoding across Dark, Light and Instrument themes.

Authoritative backend additions to `manual_research` (additive to
`manual_research_control_v1`):

* `command_budget`: `total_authorized`, `commands_consumed`,
  `commands_available_for_experiments`,
  `commands_reserved_for_restoration`, `restoration_commands_required`,
  `total_remaining_capacity`, `restoration_only`, `reserve_basis`. The legacy
  `authorization.commands_used` / `commands_remaining` fields remain
  unchanged. Reserved restoration writes come from the same
  `_restoration_step_kinds(original, current_verified)` plan used by Apply;
  each Apply still recomputes the projected post-proposal reserve and all
  mandatory backend preflight checks remain mandatory.
* `command_permission`: authoritative pre-Apply/Restore summary with
  `blocked`, `blocker_code`, `reason`, `preflight_required` and effective
  scopes. Definitive restrictions already known to the backend — missing or
  invalid authorization, inactive/unbound session, restoration-only grant,
  command-budget exhaustion, restoration reserve/time reserve, session
  duration, recovery reconciliation and uncertain physical writes — disable
  experimental Apply controls with the backend reason. Restoration is never
  disabled by experimental budget/authorization restrictions; the existing
  restoration-only authorization flow remains available.
* `latest_command`: action, outcome classification (`verified`,
  `already_original`, `refused`, `failed`, `uncertain`), exact status/error
  classification, blocker list, readback match, request time and execution
  duration (`total_s` for Apply; cumulative request preparation plus last-step
  `total_s` for restoration sequences). When no session is active the latest
  audited physical outcome is used without fabricating a session.
* `operator_status`: contextual state machine (`locked`,
  `authorized_inactive`, `active_available`, `active_blocked`,
  `restoration_only`, `restoration_required`, `restoration_verified`,
  `failed_or_uncertain`, plus transient `command_executing` and
  `restoration_in_progress` from the existing progress stream).

When the experimental command budget is fully reserved for restoration the
header shows **Restoration only** and the backend's actual
`commands_available_for_experiments` (for example `0 experimental available ·
2 reserved for restoration`), while Restore & finish remains enabled. The
frontend does not calculate or approximate the reserve, expiry or permission
decisions.

### Command budget review (no production limits changed)

* **Limit configuration:** the operator request field `max_commands` defaults
  to `DEFAULT_SESSION_COMMANDS = 20`, is explicitly bounded to
  `1..MAX_SESSION_COMMANDS = 30` in
  `command/unbalanced_support.py` / `control/interactive.py`, and is stored in
  the short-lived owner-only authorization file. The authorization dialog
  accepts 1–30 (default 20). The interactive service uses
  `min(authorization.max_commands, MAX_SESSION_COMMANDS)`. Restoration-only
  grants are derived separately: `RESTORATION_MAX_COMMANDS = 2` for legacy
  mode+schedule restoration plus one command for each captured remote power
  block, feed-in limit, remote on/off or Unbalanced Support scope and one
  optional temporary Passive prerequisite, with 600 s session / 900 s validity
  maxima. Gateway bench grants have their own gateway config `max_commands`
  (default 20, separately bounded) and are not this interactive budget.
* **Operations consuming commands:** each `_execute_physical_command_body`
  attempt that passes pre-transmission checks and reaches the "Recording
  command attempt" stage increments `physical_execution.command_count`
  (experimental authorization) or `restoration_execution.command_count`
  (restoration-only authorization) immediately before transmission, covering
  Apply, every restoration step and intermediate temporary Passive restoration
  prerequisites. Refusals before transmission (authorization, budget reserve,
  time reserve, preflight, gateway capability) do not increment the counter.
  A failed or uncertain transmission that reached the attempt stage still
  consumes one command and is never retried automatically.
* **Restoration reserve calculation:** `_restoration_step_kinds(original,
  current_verified)` counts required writes for remote power block, feed-in
  limit, remote on/off, Passive schedule + mode (including a temporary Passive
  transition when a non-original schedule remains in Self-use), and
  Unbalanced Support. Experimental Apply reserves the projected post-proposal
  plan (`command_count + 1 + projected_reserve <= limit_commands`) and also
  requires > 60 s session/authorization time reserve. Thus the displayed
  `commands_reserved_for_restoration` is the current plan requirement, while
  the backend Apply check remains authoritative for the proposed next state.
* **Operator configurability:** the operator can already choose 1–30 commands
  per authorization session (and session duration 1–180 min within the
  reviewed maxima) in the authorization dialog; the 20-command value is only
  the default, not a fixed cap. A single grant cannot exceed 30 commands
  without a code/policy change, and the original authorization/restoration
  pairing is not silently extended.
* **Recommendations without weakening authorization or restoration guarantees:**
  keep the 30-command hard maximum and restoration-only separation for now;
  for extended scientific protocols, prefer an explicit owner-confirmed
  per-session budget extension/renewal that preserves the immutable original
  snapshot, recomputes and reserves the full restoration plan, requires fresh
  on-site/independent-shutdown confirmation and never converts a
  restoration-only grant into experimental authority. Expose the same split
  budget and planned-change estimate in the authorization dialog so an
  operator can request enough commands up front; consider a workstation-level
  reviewed maximum above 30 only as a separately documented safety-policy
  change, with rate limits, expiry, exact scope, readback verification and
  restoration reserve unchanged.

Synthetic coverage in `tests/test_control_operator_header.py` exercises the
backend budget/permission/states, restoration-budget exhaustion with the
synthetic fake gateway, refusal details, command/restoration progress states,
uncertain outcomes, session expiration, all three themes, original and compact
layouts, widths 420/760/960/1440/1920 px and the existing Electrical response
panel. No physical command, production configuration, allowlist, safety
threshold, gateway setting, acquisition worker or version was changed
(v0.9.2.4).

## 33. Compact operator toolbar corrective revision (2026-12-20, v0.9.2.5)

The deployed v0.9.2.4 header was visually rejected as oversized. v0.9.2.5 keeps
all v0.9.2.4 authoritative backend payloads and safety behavior unchanged and
corrects only the Inverter Control toolbar presentation: a compact three-row
toolbar (row 1 inverter/device/verified mode/actions/Close; row 2 session,
remaining time, experimental availability, restoration reserve and permission
restriction; row 3 readiness, restoration obligation and latest command),
omitting command-budget fields when no session is active; a formatted floating
Details popover that does not expand the toolbar or render raw JSON; removal of
duplicate labels/restoration messages, oversized containers and unnecessary
borders; and a dedicated Operating mode note grid row fixing the deployed
overlap between verified mode, application restriction note and description.
The toolbar targets approximately 80–105 px at 960 px and desktop widths under
normal conditions with natural wrapping on smaller screens. Focused synthetic
screenshots are retained outside Git under
`/tmp/opencode/control-header-v0925/`; no physical command, safety check,
permission, restoration protection, gateway configuration or limit is changed.

## 34. Capability completion, firmware semantics and profiles (2026-12-21, offline; Emonio live integration removed)

The existing control workflow is unchanged. The exhaustive control-function
inventory, V120005/V112351 firmware-semantic interpretation, independent
disabled-by-default supervised regulation proposals and reproducible
configuration profiles are documented in
[control capability completion](control-capabilities-completion.md). Live
Emonio Viewer/device integration, its configuration, endpoints, history and UI
panel were removed by the independence correction. New API routes are
read-only/additive (`/api/v1/control/inventory/{device_id}`,
`/api/v1/control/profiles`); no new physical write endpoint, authorization
broadening, gateway rule or production service restart was performed.


## 35. Integrated capability, profile and EMS inspection UI (2026-12-21; Emonio live UI removed)

The Inverter Control panel's Details popover opens a compact read-only
drawer with three collapsible sections (keeping the compact panel height unchanged): `Control capability maturity` (implemented / commissioned /
firmware-restricted / unavailable with exact blockers), `Configuration
profiles` (save, inspect, compare and prepare advisory reproduction plan), and
`EMS advisory proposals` (inspection of independent read-only advisory
evaluation, blockers and prepared proposal body; no apply control). The main
Viewer has no live Emonio panel, provenance drawer, Emonio chart source or
localhost Viewer dependency; the compact SOFAR AC/DC/internal dashboard layout
is restored. Existing authorization, preflight, gateway, readback, restoration
and electrical/protection boundaries are unchanged; the 2026-12-21
equal-access correction supersedes the former Labor read-only restriction; see
[control capability completion](control-capabilities-completion.md) §9.

## 36. Labor mask-unsupported phase-power preflight correction (2026-12-21)

The first intended Labor Passive Mode activation after equal operator access
(`session 78ad54ca-9833-4e87-bb11-792147933f0a`, requested `0x1110` 0 -> 3 at
`2026-12-21T19:51:13Z`) was refused as `REFUSED_PRECONDITIONS_NOT_SATISFIED`
(`software_refusal`, no physical transmission). Audit events
`physical_audit_events` 959/960 and control event 1182 record three blockers:
`required_measurement_not_control_fresh` for `l1_active_power_w`,
`l2_active_power_w` and `l3_active_power_w`, all with
`quality=unsupported` / `classification=unsupported`. Labor's observed AC
capability mask explicitly declares those phase active-power registers
unsupported; the frame correctly marks them unavailable for control. The
preflight required list treated that explicit mask declaration like stale
telemetry, so acquisition refreshed 14 times over the higher-latency remote
link for 20.01 s without any possible resolution. ARI's previously successful
Passive transitions had all phase measurements supported and therefore passed
the same preflight.

Command preflight now derives the required electrical measurement list from the
frame: all aggregate AC/PV/battery/DC-bus/state/fault/BMS measurements (and
supported phase measurements and LOAD total under its 0x0500 mask rule) remain
mandatory; only phase active-power measurements explicitly marked
`quality=unsupported` by the AC capability mask are omitted with the
`phase_active_power_capability_unsupported` warning. Missing, stale or
unsupported aggregate measurements still block fail-closed. A capability-
unsupported blocker also stops the preflight retry loop immediately instead of
re-requesting acquisition over a slow link. The System Log now maps refused
command records to concrete blocker details (for example `Apply refused
(0x1110): Required measurement l1_active_power_w is ...`) rather than only the
generic "Preconditions not satisfied" label. No electrical protection,
authorization, readback, restoration or gateway rule was relaxed, and no
physical command was transmitted during this correction.

## 37. Experimental charging presets removed (2026-12-22 / §9.27)

The two experimental charging presets (**Activate 100 W charging** and
**Historical 100 W charging**) were removed at the owner's direction in the
§9.27 cleanup. Removed scope: `control/presets.py`, the preset-only local
research-record module/writer, preset execution state and hooks in
`control/interactive.py`, the preset catalog/activate/cancel/record HTTP
routes, the compact preset selector/preview/confirmation/execution/outcome
UI, its CSS and 400 ms preset refresh timer, and the preset-only test suites.
The local `control-research-records/` directory was moved outside the
repository into private evidence before removal.

The dedicated Inverter Control workspace remains the lean professional manual
workflow: short-lived authorization, session/propose/review/apply for mode and
six/ten-word Passive schedule, AC regulation (Q/PF/active limits), feed-in
limitation, remote on/off, snapshots, fresh preflight/BMS/fault checks,
immediate readback verification, audit chains, Restore & finish, charts,
Activity/System Log and general EMS research recording. Historical preset
audit events (`interactive_control_preset_*`) remain readable through the
retained Activity Log/System Log mappings; old sessions/readbacks stay in the
immutable audit history. Historical physical execution/timing reports remain
research documents and private evidence stays outside Git.

## 38. Preserved historical preset research references

* [ARI physical execution of the supervised 100 W charging preset 2026-12-22](research/ari-charging-preset-physical-execution-20261222.md)
* [ARI/Labor internal power regulation, DC-bus diagnostics and firmware review](research/ari-labor-internal-power-regulation-dc-bus.md) §9.23–§9.27
* [Preset removal, latest manual experiments and adaptive EMS research §9.27](research/preset-removal-latest-experiments-and-adaptive-ems-20261222.md)

No preset route, module, state field, UI control, automatic execution thread
or automatic research-record writer is present in the runtime after §9.27.
Manual Passive mode/Gdes/Blo/Bup and Restore & finish are the supported
supervised operations; offline adaptive EMS design is research-only and is not
integrated into the Viewer.

## 39. Peak Shaving mode 4 and 0x1130/4 thresholds (§9.28)

The Inverter Control mode selector now includes **Peak Shaving (4)**. Selecting
it never transmits; it hides the Passive Gdes/Blo/Bup editor and shows a compact
neutral threshold area for `0x1130/4`: two high-word-first U32 thresholds in W,
manufacturer-safe bounds `100..65535 W`, neutral 2021 vs V1.41/V1.43
direction/sign explanation, current verified mode, NVM persistence/restoration
class and ordering note, `Apply settings` and the existing `Restore & finish`.
No charts/telemetry/polling behavior was changed and no presets were restored.

Backend support is a declarative `peak_shaving_thresholds` command group using
existing authorization, capability, gateway-ownership, snapshot, budget,
preflight/BMS/fault/freshness, readback, audit and recovery paths for the exact
atomic four-word block. Threshold writes are ordered in verified Self-use mode
0 before entering mode 4 and refused while mode 4 is active; restoration orders
mode before thresholds. Because both sites' observed original thresholds are
`[0,0,0,0]` W and V120005 rejects `<100 W` while mode 0 does not clear NVM
thresholds, exact restoration is classification C (not established). Physical
threshold writes therefore remain unavailable by default behind an explicit
independent gate; no gateway rule/allowlist, config, deployment or service
restart was changed. See
[Peak Shaving 0x1110=4 / 0x1130/4 §9.28](research/peak-shaving-0x1130-mode4-20261222.md).


## 40. Peak Shaving compact table and LCD commissioning evidence (§9.29)

The Peak Shaving configuration area now uses the compact Passive-like table
requested for §9.29: `Peak Shaving` heading with concise plain-language
commissioning status, `Setting / Current / Proposed` columns, `Threshold 1`
and `Threshold 2` rows (`0 W` current, compact `[100]` W proposed inputs),
one-line persistent-configuration warning, `Apply settings`, inline
validation/disabled reason and a collapsed **Technical details** disclosure.
Register addresses, atomic block encoding, range, 2021 vs V1.41/V1.43
direction conflict, NVM addresses, firmware immediate-vs-runtime explanation,
restoration classification and engineer ordering/control notes live only in
Technical details; raw internal blockers/status identifiers are not shown in
the operational area. Selecting Peak Shaving still transmits nothing; Passive
editor hiding, existing manual/restore controls, themes, charts and
presets-absent state are preserved.

LCD photo/static firmware evidence (`IMG_20261219_094611`, private evidence)
confirms the editor seeds its second value to 100 W and displays it as
`000.1 kW` before any save while persisted Modbus thresholds remain `[0,0]`;
opening does not modify stored values, but confirmation persists both editor
values to NVM `0xB30`/`0x2B30` and invokes the same mode-apply dispatcher as
`0x1110` to select mode 4. Local LCD confirmation is therefore itself a
persistent change and must not be used during a Viewer session unless that
change/mode 4 is explicitly intended. Returning to Self-use while changed
thresholds persist is class **B** (not exact restoration); exact restoration of
observed `[0,0,0,0]` remains class **C** (not established). Physical threshold
writes remain disabled by default (`allow_peak_shaving_threshold_writes =
False`), and no gateway rule, config, deployment, service restart or physical
write is authorized by this UI/evidence update. A separate documented operator
decision accepting non-exact persistent thresholds (or a manufacturer exact
clear procedure) is still required before any physical commissioning. See
[Peak Shaving 0x1110=4 / 0x1130/4 §9.28–§9.29](research/peak-shaving-0x1130-mode4-20261222.md#8-929-lcd-editor-verification-compact-viewer-table-and-commissioning-decision-2026-12-22).


## 41. Independent Peak Shaving threshold editing (§9.32)

The two Peak Shaving threshold inputs are independently editable, and a review
may change either threshold or both. The backend still constructs and verifies
the complete atomic four-word `0x1130/4` FC16 command, preserving the unchanged
threshold from verified current state; partial writes remain impossible.
Changed-field validation rejects missing, stale, contradictory or invalid
values while retaining the verified Self-use prerequisite for physical writes.

With Peak Shaving active and selected, edit either limit and choose
**Update thresholds**. Confirm the displayed import and export values.
This requires a class B session with persistent threshold and mode 0/4
permission, three available experimental commands and the restoration reserve.
Unchanged values cause no writes.

The Viewer switches to Self-use, saves both limits, then returns to Peak
Shaving. Each command requires its own review and matching readback. The
Viewer sends `expected_session_id` and `expected_review_id` on Apply so a
replacement review stops the sequence. No further command starts after
30 seconds. Keep the workspace open until the result appears.

On interruption, check the verified mode and thresholds before continuing.
Self-use may remain active. **Restore & finish** retains saved class B limits.
There is no automatic retry or rollback. For the original manual procedure see
[Peak Shaving §9.32](research/peak-shaving-0x1130-mode4-20261222.md#12-932-independent-peak-shaving-threshold-editing-2026-12-23).

### Labor LCD observation

The Labor (V112351, protocol 01.08) LCD Peak Shaving observation is retained
as read-only evidence. It does not restrict the Viewer Peak Shaving controls:
all configured inverters retain the Peak Shaving (4) mode option and the
compact table with the two editable `0x1130/2` and `0x1132/2` threshold
values, subject to the existing authorization, commissioning, gateway and
persistent-write gates. The 0.1 kW shown on the LCD editor is not copied into
either register value; missing readback stays unavailable.

See [Labor LCD observation](research/peak-shaving-0x1130-mode4-20261222.md#13-933-labor-lcd-peak-shaving-observation-2026-12-23).


## 42. Compact EMS operator redesign (2026-12-23)

The Inverter Control workspace now presents one compact professional operator
surface without changing the backend API, authorization scopes, command
families, physical allowlists, gateway ownership, safety preflight, readback,
restoration or audit contracts.

* **Permanent session header:** selected inverter, verified operating mode,
  session status/remaining time, authorization status, available commands,
  command-budget context, restoration status, **Session & authorization** and
  **Restore & finish** remain present even while locked/inactive (actions are
  disabled and fields show an em dash until an authorized session exists).
* **Operating mode:** a visible segmented selector `[ Self-use ] [ Passive ]
  [ Peak Shaving ]` is present on both ARI and Labor. Selection changes only
  local desired state and never transmits. The header and mode card keep the
  verified active mode distinct from the desired selection and pending Apply.
  Unavailable actions are explained through the pending-action reason instead
  of hiding offered modes. Mode-specific editor visibility follows the local
  desired selection, not the verified mode: selecting Passive immediately shows
  all three Passive fields from Self-use or Peak Shaving, never waits for Peak
  Shaving threshold setup and never transmits a command by itself. If a
  refresh temporarily lacks mode evidence, the panel retains the last verified
  mode and shows `Mode unverified · last Passive (3)` instead of coercing a
  missing value to Self-use (0) and jumping between mode panels.
* **Mode-specific settings:** Self-use shows a concise autonomous-operation
  description. Passive shows all three atomic `0x1187/6` settings together as
  `Grid power target (Gdes)`, `Battery minimum (Blo)` and `Maximum battery
  charging power (Bup)` with `Parameter / Verified / Desired`, sliders, precise
  numeric inputs and a concise command-sign vs measured-PCC-telemetry note.
  Peak Shaving shows the compact `Import limit / Export limit` table with
  independent editing, persistent-configuration and restoration semantics,
  Labor LCD observation context and collapsed technical details. Empty numeric
  inputs are invalid and are never converted to zero.
* **Unified primary actions:** `[ Apply changes ]` and `[ Discard changes ]`
  replace the per-section apply buttons. The pending bar summarizes every
  effective change, highlights modified rows and lists the ordered command
  steps. Apply is disabled when there are no effective changes, invalid input
  or a missing authorization/readiness precondition. Discard restores verified
  display values without sending a write. Switching to another mode clears
  uncommitted drafts belonging to the mode that is no longer visible.
* **Supervised sequencing:** each Apply step remains a separate existing
  propose → review → apply transaction with expected review/session binding,
  preflight gates, readback verification and immediate stop on refusal,
  uncertain outcome or mismatch; there is no automatic retry or mixed backend
  proposal. Before each proposal, unrelated UI-controlled proposed values are
  reset to their current verified values so stale hidden proposals cannot
  contaminate the reviewed command. Multi-command plans (for example Passive
  mode + atomic schedule, or active Peak Shaving update Self-use → save limits
  → Peak Shaving) and remote power off require an explicit ordered
  confirmation. Success clears all drafts; failure preserves the workspace and
  restoration path.
* **Advanced controls:** a collapsed-by-default **Advanced controls**
  disclosure contains Inverter AC reactive Q/power-factor/active limits,
  Grid connection feed-in limitation, extended Passive scheduling where
  commissioned, remote start/stop and Commissioning. Existing restore, remote
  shutdown confirmation/fault-162 warning and commissioning capability gates
  are preserved.
* **Live response and research:** a permanent four-measurement strip shows
  Battery active power, Grid/PCC active power, Inverter AC active power and DC
  input active power using the existing values, signs, directional/quality
  colors and units. The existing electrical-response chart remains visible;
  research criteria, experiment observation, statistics and technical details
  live in collapsed disclosures while critical alerts, warnings and
  restoration obligations remain visible.

Focused browser coverage lives in
`tests/test_control_operator_redesign_browser.py` and
`tests/test_passive_controls_regression_browser.py` along with the adapted
operator-header, control-progress, response-chart, interactive-control and
Peak Shaving browser suites. No deployment, service restart, private
configuration change or physical command is implied by this UI documentation
update.

## 43. Labor Mode 4 authorization and restoration support (2026-12-23)

Static V112351/01.08 firmware evidence implements the same reviewed
`0x1110=4` mode handler and atomic `0x1130/4` Peak Shaving threshold handler as
V120005/01.36. The prior software restriction hard-coded Mode 4 capability,
preflight/plan construction, gateway configuration validation and recovery
scope resolution to the literal ARI identity, so Labor could not obtain an
authorized `[0,3,4]` operating-mode scope even when Mode 4 was active.

Correction:

* Mode 4 capability/preflight/plan validation now accepts only the exact
  reviewed identities `inverter_home`/`V120005`/`01.36` and
  `inverter_lab`/`V112351`/`01.08`; all other/uncommissioned devices remain
  restricted to `{0,3}`.
* **Mode selection/restoration and persistent threshold modification are
  separate capabilities.** Mode 4 selection/restoration requires the reviewed
  exact identity, control enabled, `operating_mode` commissioned, verified
  `remote_rtu` transport, exact per-session Peak Shaving mode opt-in
  (`peak_shaving_mode`) and deployed gateway `0x1110/1` rule containing `4`.
  It does **not** require or grant the persistent
  `peak_shaving_thresholds` scope, threshold acceptance or a `0x1130/4`
  gateway rule.
* Persistent `0x1130/4` threshold modification separately requires the
  per-device persistent-configuration acceptance with decision reference,
  `peak_shaving_thresholds` commissioned, deployed `0x1130/4` rule
  `[100,65535]` W and explicit `peak_shaving_thresholds` session opt-in.
  Requesting either opt-in never silently grants the other.
* The Viewer authorization dialog exposes separate checkboxes for
  **Peak Shaving mode 4 (0x1110=4)** and **Peak Shaving thresholds
  (persistent)**. Standard `[0,3]` authorization remains intentionally
  insufficient when original/current/proposed mode 4 is involved because exact
  restoration of the captured original mode must be authorized.
* Restoring a captured original Peak Shaving mode 4 after temporary Passive or
  Self-use transitions preserves unchanged observed persistent thresholds
  without any `0x1130/4` write; observed non-engaging V112351 thresholds are
  preserved in place. Entering Mode 4 from another mode still requires
  configured thresholds in verified Self-use.
* The virtual PTY serial/Modbus gateway bench covers the complete Labor
  sequence for both mode 4 → Passive 3 with `Gdes=0 W`, `Blo=50 W`,
  `Bup=400 W` and mode 4 → Self-use 0 → restored mode 4 with original
  thresholds `[0,100]`: real FC16 writes/immediate FC03 readbacks, ordered
  schedule/mode restoration, zero `0x1130` writes and verified audit chains.
  ARI and Labor capability resolution and authorization separation are also
  covered independently.

No production configuration, gateway rule, deployment or physical command was
changed by this software correction. Production Labor commissioning still
requires the separate decisions/proposals: for mode-only selection/restoration
only the deployed Labor gateway `0x1110` `[0,3,4]` rule is needed; persistent
threshold modification additionally requires the operator acceptance decision,
Labor `peak_shaving_thresholds` commissioning/private config change and a
separate `0x1130/4` gateway rule.

## 44. Control lifecycle, device independence and safe shutdown (Phase 2B)

The control manager now serializes mutating operations per device instead of
holding one global command lock across ARI/Labor operations. Physical writes
additionally acquire a canonical physical-channel lock, preserving exclusive
ownership if synthetic or future configurations alias one channel. Slow ARI
gateway/preflight waits therefore do not block Labor state, proposals,
reviews, apply/restore or unrelated API requests. Mutating API operations run
on a dedicated bounded control executor, and same-device HTTP requests wait on
an async per-device admission slot instead of occupying worker threads;
read-only control state/history endpoints remain on the separate API path.

Service shutdown is coordinated across `MonitorRuntime.begin_shutdown()`,
`close()`, aiohttp shutdown hooks and cleanup contexts:

* `InteractiveControlManager.begin_shutdown()` immediately refuses new
  session, authorization, proposal, review, apply, restore, reconcile,
  finish, envelope and acquisition-start commands with
  `REFUSED_SERVICE_SHUTTING_DOWN` (`error_category=service_shutting_down`,
  no physical transmission) while preserving read-only state queries.
* In-flight preflight loops stop before dispatch; the dispatch boundary
  rechecks shutdown under the same lock that revalidates authorization/session
  and increments `command_count`, so no write is admitted after shutdown.
* Already-admitted physical dispatches finish their write/readback/audit path
  within a bounded drain (default 5 s) before runtime cleanup; if the drain
  timeout expires, any still-active dispatch is marked uncertain with
  `physical_command_shutdown_interrupted`, preserving the existing audit
  attempt without fabricating readback or retrying.
* Shutdown never auto-restores or closes unresolved sessions; durable recovery
  captures and hash-chained audit evidence remain intact for restart
  reconciliation and explicit restoration. Phase 2A authorization, command
  budgets, restoration ordering, uncertain-write reconciliation and class-B
  retention semantics are unchanged.

## 45. Viewer reliability and command-binding consistency (Phase 2C)

The Viewer measurement WebSocket now tracks freshness independently per
device. A measurement-cycle message from Labor no longer refreshes ARI's
fallback watchdog (or vice versa); each device needs its own cycle message,
and the selected device's stale/missing stream triggers the existing read-only
HTTP fallback refresh. WebSocket reconnect timers are deduplicated, the
foreground visibility/online path refreshes the selected device without
creating a second acquisition worker, and no additional physical polling is
introduced.

Viewer device switching aborts stale read-only requests and tags async
control, measurement, history, diagnostics, meter, response-chart and
extension loads with device/generation context. Delayed or out-of-order
responses from a previous selection or superseded request are discarded
instead of overwriting the currently selected device. Delayed control-state
responses cannot be stamped onto another device, and switching away during a
physical command neither assumes the request was cancelled nor lets the old
result overwrite the new selection; returning to the device refreshes its
authoritative state.

Every physical Apply now carries `expected_device_id`,
`expected_review_id` and `expected_session_id`. The backend requires the
current session and exact latest review identifier on every apply request,
validates the device binding when supplied, and returns
`REFUSED_REVIEW_SESSION_BINDING_INVALID` (`error_category=review_changed`,
no physical transmission) for missing, stale, replaced or cross-device
review/session identifiers. The simple mode/schedule apply path now includes
the same binding as the Peak Shaving multi-step path, and the frontend API
helper refuses to submit Apply without both identifiers. Existing review,
authorization, restoration and Phase 2A/2B safeguards are unchanged.

## 46. Compact authorization dialog and EMS dialogs (2026-12-24)

The Inverter Control **Session authorization** dialog keeps a compact main
view: experiment name, duration, command budget and exactly **one**
confirmation checkbox (unchecked by default). Supported optional command
permissions are grouped in a collapsed **Advanced permissions** `<details>`
section using a compact scope-toggle selector (not checkboxes): **Extended
Passive schedule**, **Feed-in limitation**, **Remote start/stop**, **Peak
Shaving mode 4 (0x1110=4)** and **Peak Shaving thresholds (persistent,
0x1130/4)**. Every option starts unselected; unsupported or
unavailable options remain hidden and disabled; selecting one never selects or
grants another. Existing default authorization scopes, capability gates,
payload fields (`extended_passive_schedule`, `feed_in_limit`,
`remote_on_off`, `peak_shaving_mode`, `peak_shaving_thresholds`), session
duration, command budget, backend confirmations, restoration scopes and safety
checks are unchanged. The standard-control list, scopes, bounds,
protocol/contract details, operator identity, policy/validity details and
unresolved blockers remain available under the collapsed **Technical
authorization details** section.

The verified manual → EMS transfer dialog follows the same compact principle:
concise status/context text, the existing stored-vs-proposed table, evidence
and rollback details inside the collapsed disclosure, and compact action
buttons. EMS action confirmations retain only the essential bounded-attempt,
restore, no-retry and no-inverter-command statements. No backend authorization
or safety behavior changed.
