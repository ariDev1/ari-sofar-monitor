# Phase 5A — Autonomous Fixed Passive execution, safety gates and commissioning review

Status: Phase 5A offline implementation and focused synthetic validation only,
2026-12-24, branch `feature/autonomous-ems-controller`. No deployment, live
inverter command, gateway change, production configuration change, persistent
autostart or Labor modification was performed. Unattended autonomous execution
remains disabled by default and additionally requires an explicit owner-only
authorization file whose commissioning gates are all resolved.

## Implemented lifecycle

`src/ari_sofar/ems_controller/execution.py` implements the controller-owned
execution FSM and `src/ari_sofar/ems_controller/api.py` exposes authenticated
action endpoints (`POST /v1/actions/{start,transfer-activate,pause,
manual-control,stop-restore,reconcile}` using the separate configuration
token). The compact EMS panel exposes the same actions and clearly separates
monitoring, active regulation, paused, manual ownership and recovery states.

* **Start EMS** loads the persisted validated Fixed Passive profile, acquires
  the durable local-owner `autonomous_control` lease, captures the complete
  original restoration snapshot (mode, Gdes/Blo/Bup, timeout/action, raw words)
  atomically owner-only with a digest before the first write, then activates
  change-only in the reviewed order (mode 3 only if needed, then six-word
  `0x1187/6` only if needed). Timeout/action `0x1184/2` is never written.
* **Transfer & Activate** adopts verified manual settings and the active
  manual session's original restoration obligation without an intermediate
  manual restoration; when the live settings already match the verified
  target it performs zero writes. A failed ownership handover leaves the
  existing owner's lease intact and performs no write; an uncertain write
  enters explicit `recovery_required`.
* **Pause EMS** stops autonomous writes and releases ownership without changing
  inverter settings or the restoration obligation.
* **Manual Control** explicitly stops autonomous writes, releases ownership
  and marks manual ownership so existing Inverter Control can acquire the
  manual lease. A release failure leaves ownership intact and reports failure.
* **Stop & Restore** builds the ordered restoration plan (schedule while
  Passive mode 3 remains active, then original mode), verifies fresh readback
  after every command and final state, then releases ownership and stops.
  Any refusal, mismatch or uncertain outcome enters explicit recovery and is
  never automatically retried.
* **Autonomous supervision** runs independently of the workstation. When the
  controller source is `snapshot`, preflight/readback/continuous monitoring
  evidence is read through the local acquisition owner's authenticated
  read-only on-demand proxy (`POST /v1/read`), serialized inside the owner's
  existing polling cadence instead of issuing competing direct gateway FC03
  requests. Gateway access remains limited to command ownership and exact
  writes; direct gateway reads remain available for the explicit `source =
  "gateway"` rollback mode.
* **Protected physical command transactions:** immediately before each exact
  FC16 dispatch, the controller atomically switches its local owner lease from
  `autonomous_control` to the existing `manual_control` pause lease, waits
  for any in-flight acquisition request to drain, revalidates gateway/local
  ownership, authorization and a fresh preflight snapshot (using direct
  gateway FC03 reads only while acquisition is paused), executes the single
  authorized write plus immediate and fresh readback, then atomically restores
  `autonomous_control` and resumes continuous acquisition on every exit path.
  No automatic write retry, gateway wait-timeout increase or polling-interval
  change is introduced. It is
  change-only (unchanged settings cause zero writes), requires fresh readback
  after every command, and handles communication loss, stale/invalid evidence,
  inverter state transitions/restart recovery, external operator changes
  (yield to manual ownership, never overwrite) and uncertain writes (persisted
  recovery state, no automatic retry).

## Safety authorization

A dedicated owner-only autonomous authorization JSON is required in addition
to enabled `[execution]` configuration and a separate owner-only gateway write
credential. It binds exact ARI identity/firmware/protocol/channel/slave,
Fixed Passive profile, only `0x1110/1 FC16 {0,3}` and six-word `0x1187/6`
scopes within reviewed bounds, restoration modes `{0,3}`, SOC/temperature/power
limits, and explicit commissioning gates. Any missing/false gate, expired or
malformed file, wrong identity/scope, or non-owner-only permission fails
closed before ownership acquisition or any write.

The gateway command client in `execution.py` can represent only the reviewed
mode and six-word schedule rules; one request is attempted per call with no
retry and no generic write API. The current production gateway already
enforces exact command rules, authentication and single serial transaction
ownership; the controller adds the durable `autonomous_control` local-owner
lease shared with manual Inverter Control and local acquisition. Phase 5B
(offline, not deployed) adds independent gateway-side command ownership lease
enforcement for both manual and autonomous commands, validated again inside
the channel lock immediately before physical dispatch; see
[phase5b-gateway-command-ownership](phase5b-gateway-command-ownership.md).
Deployment/verification of the updated gateway remains a commissioning
requirement before unattended enablement.

## Supervised commissioning mode (separate from permanent unattended operation)

`[execution] mode = "supervised_commissioning"` selects a distinct
operator-supervised path for ARI using the existing exact-command execution
infrastructure and the stored Fixed Passive `0/100/400` profile. It requires a
separate owner-only authorization schema
(`ari_sofar_ems_controller_supervised_commissioning_authorization_v1`) with
explicit `authorization_id`, `operator_id`, expiry, bounded scopes/limits and
the supervised gates:

* `operator_present_direct_supervision`
* `single_bounded_activation_attempt_accepted`
* `continuous_battery_protection_monitoring_accepted`
* `manual_stop_and_restore_ready`

Supervised authorization consumes one bounded Start EMS attempt per
authorization digest. It still uses fresh preflight, change-only writes,
immediate/fresh readback verification, captured original restoration snapshot
and Stop & Restore. `supervise()` continuously checks battery temperature/SOC/
power and BMS protection/alarm words; any violation or communication loss
stops writes, releases ownership and never retries, recovers, restores
automatically or reactivates. Controller restart during an active supervised
session likewise enters a non-recovering fault state with the original
restoration obligation preserved.

Start availability is evaluated from a non-mutating readiness pass: fresh
capability masks, mask-supported fault-word coverage/decoding (firmware-
unsupported fault words are explicitly absent/not required and never treated
as zero or proof of fault-free status, while missing/stale/failed reads of
supported fault words block), fresh BMS/battery/configuration evidence,
charging eligibility/current limits, authorization/state blockers and local/
gateway ownership coordination are all reported together before Start can be
available. The readiness pass does not acquire ownership, persist state,
consume an authorization attempt or write to the inverter.

Supervised gates are deliberately separate from the permanent unattended
`REQUIRED_COMMISSIONING_GATES` (BMS bit-28 permission/runtime resolution,
dynamic protection/limits validation, watchdog/comm-loss/restart/recovery
verification, independent electrical shutdown, permanent operator approval).
Supervised mode does **not** bypass runtime BMS protection blockers, unknown
alarm bits, battery safety limits or fixed profile/timeout preconditions, and
does not satisfy permanent unattended gates. The firmware-identified 0x9016
word-0 bit 12 / combined U32 bit 28 low-temperature charging *indication* is
not treated as a confirmed charging prohibition: supervised eligibility uses
the same validated manual-control policy as Passive scheduling — BMS
protection words clear, no unknown alarm bits, identified BMS firmware
(0x900B), available cell/battery temperature above the 0 °C low-temperature
charging protection boundary, and fresh positive dynamic current limits
covering the proposed Fixed Passive charge current. The firmware-default
5.0 °C indication activation and 10.9 °C hysteresis release values are never
used as a charging-permission gate. Both supervised and permanent Fixed
Passive execution use this shared documented eligibility policy; permanent
mode still requires the separate commissioning gates and never bypasses
genuine protection, unknown-alarm, firmware, temperature or current-limit
conditions.

## BMS alarm bit 28 investigation

Existing register evidence in [battery and BMS coverage](battery-bms-coverage.md),
[control readiness commissioning](research/phase4.1-live-control-commissioning.md),
[ARI/Labor firmware semantics review](research/ari-labor-firmware-semantics-independent-review.md),
[V1.41 100 W preparation](research/ari-v141-100w-commissioning-preparation.md),
[extended acquisition review](research/phase7-extended-acquisition-and-sofar-modbus-review.md)
and [passive-mode registers](research/passive-mode-registers.md) shows:

* ARI `0x9016/0x9017` raw `[4096, 0]` = `0x10000000` has bit 28 persistently
  set; Labor reads `[0, 0]`. BMS protection words `0x9014/0x9015` read `0/0`.
* The reviewed SOFAR V1.22/2021/V1.41/V1.43 register documentation defines the
  alarm words as raw alarm registers without a bit-by-bit map; existing
  firmware research and sofar-modbus reviews do not resolve bit 28. The bit is
  therefore **unresolved**, not a documented fault and not a proven harmless
  bit.
* Preserved ARI sessions show battery charging around +90…+140 W (and the
  reproducible +100 W Passive plateau) while raw bit 28 stayed set, so bit 28
  is not established as an unconditional charging prohibition. Zero alarm
  words are also not proof of an alarm-free BMS.
* Phase 5A initially treated every nonzero unresolved BMS alarm word
  (including bit 28) as a blocking protection uncertainty for autonomous
  execution. Permanent mode now uses the documented firmware semantics:
  `0x9016` word-0 bit 12 / combined U32 bit 28 is the low-temperature
  charging *indication*, and eligibility still requires fresh identified BMS
  firmware, clear protection words, no unknown alarm bits, minimum
  temperature above the 0 °C low-temperature charging boundary and fresh
  positive dynamic/configured current limits covering the proposed current.
  Any genuine protection condition, unknown alarm bit, missing firmware,
  cold temperature or inadequate dynamic limit remains fail-closed.

## Disabled Passive watchdog, crash and communication-loss behavior

Stored Passive timeout/action remains `0/0`; writing `0x1184/2` is not
implemented and timeout/action is a precondition. The watchdog is therefore
disabled and no firmware automatic fallback is assumed (also documented in
[passive autonomy direct-step evidence](research/passive-autonomy-direct-step-20261223.md)).
Controller behavior:

* Communication loss increments bounded failures; autonomous writes stop,
  no fallback write/restoration is attempted, and the event explicitly records
  `passive_watchdog_timeout_s=0` / `firmware_fallback_expected=false`. The
  inverter may hold its last RAM schedule until power cycle or operator action.
  Repeated loss beyond the configured limit enters `fault` and releases
  ownership; recovery before the limit requires fresh readback/preflight.
* Controller crash or ordinary service stop releases the ownership lease and
  never restores the inverter. Persisted state and the immutable original
  snapshot remain; restart enters `recovering` and requires fresh preflight
  before any change-only recovery write, never a blind replay.
* Uncertain physical writes persist an `unresolved_write` record, stop all
  writes and require explicit read-only reconciliation; no automatic retry is
  possible. Reconciliation never writes.
* Inverter restart detection uses an observed operating-state transition; the
  controller enters `recovering` and reapplies change-only only after fresh
  on-grid preflight, bounded by restart-write budget and cooldown. Divergence
  without a state transition is treated as an external operator change: the
  controller yields to manual ownership and never overwrites it.

## Remaining commissioning requirements before unattended enablement

1. Validate BMS charging eligibility using the documented `0x9016` word-0
   bit 12 / combined U32 bit 28 low-temperature charging indication semantics
   together with actual protection words, unknown-alarm clearance, identified
   BMS firmware, temperature above the 0 °C charging boundary and fresh
   dynamic/configured current limits; genuine protection conditions remain
   fail-closed.
2. Define and physically validate communication-loss/controller-crash behavior
   with Passive watchdog disabled `0/0`, including long-duration loss and
   independent electrical shutdown backstop.
3. Perform one supervised inverter power-cycle test to confirm persisted mode
   versus RAM-only schedule and the recovery reapplication behavior.
4. Decide whether independent electrical/PCC feedback is required in addition
   to readback verification before declaring the electrical operating point.
5. Verify the deployed independent gateway-side command-ownership lease and
   refusal contract with the configured gateway; it is active in the deployed
   gateway (ownership acquire/renew/release audit verified) and retains exact
   command rules and separate operator/autonomous tokens.
6. Provision separate owner-only autonomous authorization/write credentials
   and verify gateway exact rules/identities before any deployment; until then
   keep execution disabled.

## Focused tests

`tests/test_ems_autonomous_execution.py` covers authorization/commissioning
fail-closed behavior, change-only Start EMS with durable original snapshot,
Transfer & Activate failed/retried handover without intermediate restoration,
Pause/Manual Control, ordered Stop & Restore with readback mismatch no-retry,
communication loss, inverter restart recovery, BMS bit-28 blocking, external
operator change yield, uncertain-write reconciliation, controller restart
recovery and authenticated action API/auth plus manual restoration snapshot
extraction.
