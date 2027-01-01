# Phase 9C functional inverter control and EMS operator workflow

Status: **implemented and synthetically focused-tested in an isolated
worktree (`fix/phase9c-operator-workflow`) based on `65374f8`**. No production
service, deployment, configuration, authorization, ownership, counter,
gateway, serial port, inverter or `/mnt` state was changed or accessed.
Production activation and physical verification remain separate operator
decisions.

## Read-only production diagnosis (2026-12-27)

Observed running state on the deployed `65374f8` revision:

- Viewer revision `65374f8`, branch `feature/autonomous-ems-controller`; both
  ARI and Labor online; fresh owner snapshot and dynamic
  `local_acquisition_snapshot` evidence.
- EMS controller `active_regulation`, Passive `3 / 0 / 100 / 400`,
  timeout/action `0 / 0`, ownership `ems-autonomous:inverter_home:27`,
  `write_count_boot=7`, `max_writes_per_boot=8`,
  `restart_recovery_writes=6`, `restoration_write_reserve=1`, no normal write
  headroom, restoration obligation preserved, original digest
  `3c27c8a8...39e`, no unresolved write.
- Viewer Inverter Control was blocked by `manual_handover_required` while the
  EMS controller owned the device. The EMS panel exposed `Manual Control`, but
  Inverter Control did not provide an explicit takeover/return workflow and its
  operator status still said only "Locked — authorization required".
- Viewer readiness showed broad unverified/limited statuses (BMS permission
  candidates, partial fault mask, watchdog and restoration-plan readiness).
  These are separate from the command preflight: the actual passive-schedule
  preflight requires fresh electrical measurements, on-grid state, fault/BMS
  protection evidence, capability masks and explicit authorization, and does
  not silently promote those limited broad-readiness categories to permission.
- Authorizing a manual session was possible, but the UI did not clearly say
  that EMS ownership must be released first and disabled/hid the exact next
  action until the operator found the separate EMS panel.
- Typing a negative Passive value such as `Gdes = -50 W` was broken: the
  numeric input value became empty on the first `-`, then accepted only `50`,
  losing the negative sign.
- Editing and saving a changed EMS desired reference while active was defective:
  supervision compared actual regs against the **stored desired** reference, so
  a saved pending change was misclassified as `external_operator_change_detected`
  and yielded to `manual_ownership`; additionally Start EMS rejected every
  reference except the exact hard-coded `0/100/400`, and there was no explicit
  active-reference activation action.

## Corrections implemented

1. **Controller active-applied profile vs stored desired reference**
   - Persisted additive `active_profile` in execution state. Older states
     without it fall back to the last verified complete profile while active or
     recovering, never silently adopting a pending desired edit after restart.
   - Supervision, communication recovery, inverter-restart recovery and
     supervised monitoring compare actual readings with the last explicitly
     activated profile. Pending stored-reference edits no longer look like an
     external operator change, do not yield ownership and do not cause writes.
   - `Start EMS` accepts any validated Fixed Passive profile (mode 3,
     timeout/action 0/0, reviewed Gdes/Blo/Bup bounds, Blo <= Bup). Supervised
     commissioning remains restricted to the reviewed `0/100/400` profile.
   - `Stop & Restore` / read-only restoration reconciliation clears the active
     applied profile after verified restoration.

2. **Explicit `Activate reference` action**
   - New authenticated controller action `activate-reference` (controller API
     and Viewer proxy), available for permanent autonomous operation while
     `active_regulation` is verified and a pending stored reference exists.
   - Requires the Viewer confirmation payload
     `expected_desired` matching the controller's current stored desired
     reference exactly. Missing, stale or differing confirmation values are
     rejected before ownership/lease validation, reads or any physical write
     with `reference_confirmation_mismatch`.
   - Uses the existing fresh snapshot preflight, ownership lease validation,
     change-only ordered write path, immediate/fresh readback, per-boot write
     budget, authorization command limit and guaranteed restoration reserve.
   - Before the first change, validates the complete activation and
     restoration command plans against the original restoration snapshot,
     allowed restoration modes and authorization scope/value bounds in both
     directions. A narrower authorization that permits mode 3 but excludes
     either schedule transition is refused before any mode write.
   - The restoration reserve is the maximum restore plan required from both the
     existing active profile and the proposed post-activation state. Saving a
     draft equal to the original cannot free the live restoration slot;
     `Stop & Restore` retains access to its reserved write.
   - Refuses before any write with `write_budget_reserved_for_restoration` when
     the budget cannot preserve the restoration reserve; the action is
     unavailable with that reason in status, and active regulation, ownership
     and the original obligation remain unchanged.
   - The same pre-write budget check runs for `Start EMS` and
     `Transfer & Activate` against a prospective original snapshot before it is
     persisted. After a verified `Stop & Restore` that consumed the last
     reserved write (`8/8`), a refused Start/Transfer preserves the restored
     `monitoring` state (`restored_and_stopped`), `restoration_required=false`,
     `restoration_verified=true`, `active_profile=null`, released ownership and
     the original snapshot digest/bytes; readiness and actions report
     `write_budget_reserved_for_restoration` instead of overwriting the
     obligation and entering a misleading `active_profile_unavailable` fault.
   - Never changes the captured original restoration snapshot. A repeated
     activation is a zero-write no-op.
   - Controller status now publishes `active_profile`,
     `pending_reference_change[_fields]`, `normal_write_headroom` and an
     explicit note on the historical restart-recovery counter basis.
   - Active supervision and snapshot eligibility use the active applied
     profile; a pending reference (for example a higher Bup) cannot change or
     block active BMS supervision until explicit activation.
   - Deliberate operator mode selection (`Start EMS` / **Return to autonomous
     regulation** from Local or Manual) always activates the persistent stored
     desired reference, never the current manual settings or a different
     historical active profile. It uses fresh preflight, change-only writes,
     updates `active_profile`, clears pending-reference status and preserves
     any existing original restoration obligation and reserve. After a
     verified `Stop & Restore` clears `active_profile` and the restoration
     obligation, a later Manual handover does not treat the restored/manual
     `last_verified_actual` values as an activated EMS target.
   - Automatic supervision and restart/communication recovery are distinct
     from deliberate operator selection: they resume the previously verified
     active profile (`active_profile`, with legacy `last_verified_actual`
     compatibility only while an original restoration obligation exists) and
     leave a pending stored desired reference pending. Legacy last-verified
     fallback never applies after Stop & Restore clears the obligation.
   - `Start EMS` cannot accept a request-body `desired` profile that differs
     from the current stored desired target; it is refused with
     `start_target_mismatch` without state mutation or writes.
   - If an automatic recovery or supervision path has a restoration obligation
     but no verified active-profile evidence (neither persisted
     `active_profile` nor valid legacy `last_verified_actual`), it fails closed
     with `active_profile_unavailable` and never adopts the pending stored
     reference silently. Deliberate operator Start instead targets the stored
     desired reference and preserves the existing restoration obligation.
     Supervision, communication recovery and restart recovery use the required
     active-profile guard.
   - Legacy production states without the additive `active_profile` field are
     compatible when `last_verified_actual` contains a complete reviewed Fixed
     Passive profile: restart recovery migrates that verified profile while
     keeping any pending stored reference pending and preserving 7/8 counters,
     reserve 1, zero headroom and the original snapshot digest. Fresh Start
     from monitoring continues to use the stored desired reference when no
     active profile exists.

3. **Coordinated manual workflow**
   - Viewer operator status/API now reports `manual_handover_required` with the
     exact EMS handover reason before generic authorization-lock text.
   - Inverter Control displays an EMS workflow bar with:
     - **Take over manual control** when EMS is actively regulating/owns the
       device or is in clean `monitoring` (for example after verified Stop &
       Restore); explicit confirmation calls the existing `manual-control`
       action, stops autonomous writes, releases any controller lease and
       enters `manual_ownership` while preserving restoration; no physical
       write is sent. The action is advertised only when configured, without
       unresolved write/restoration failure/persistence failure, and for
       `monitoring` without local/gateway ownership conflict; `fault` and
       `recovery_required` remain blocked pending explicit recovery or
       reconciliation.
     - **Return to autonomous regulation** when manual ownership is active and
       no manual session is running; explicit confirmation, calls the existing
       `start` action, which revalidates ownership/preflight/budget/reserve.
       It is disabled with the exact reason while a manual session is active.
   - Manual authorization/start is disabled with the exact takeover reason
     while EMS ownership is still held. Apply/settings/schedule reasons surface
     the same blocker first. Restore & finish remains available for an active
     session.

4. **Passive schedule editing correctness**
   - Passive and extended schedule numeric fields use a text numeric entry
     (`inputmode=numeric`, signed-integer pattern) that preserves intermediate
     text such as `-` while typing; strict integer/range validation still runs
     before any review/apply.
   - Peak Shaving threshold inputs remain unsigned numeric controls.

5. **EMS Controller settings clarity**
   - Visible execution-permissions line distinguishes writes used/limit,
     normal headroom, restoration reserve/obligation and authorization
     validity/limit/expiry.
   - Stored vs actual rows remain separate; a pending-reference status
     distinguishes the stored desired reference from the active applied profile
     and exposes **Activate reference** with the exact unavailable reason.
   - Editor labels unsaved local edits clearly and validates integer bounds
     locally and again on Omarchy. Fixed unsupported mode/timeout/action fields
     stay disabled with explicit explanations.
   - Saving reports that a differing reference is pending explicit activation;
     no automatic inverter write occurs.
   - The Inverter Control operating-mode panel retains the last verified mode
     during transient missing evidence and shows `Mode unverified · last
     Passive (3)` with the Passive content stable, rather than coercing
     `null` to Self-use (0) and jumping between modes. A browser regression
     covers Passive → temporary missing mode evidence → Passive with no
     Self-use selection recorded.

## Complete operation matrix

| Operation | Status | Reason / legitimate next action |
|---|---|---|
| View actual settings and ownership | Working | Fresh owner/controller status shown; no write. |
| Take over manual control | Corrected / working (synthetic) | Use Inverter Control **Take over manual control** or EMS Controller **Manual Control**; explicit non-physical action releases autonomous ownership or transitions clean `monitoring` to `manual_ownership`, preserving restoration fields/budget. Requires live EMS proxy and no unresolved write, restoration failure, persistence/corruption block, fault/recovery state, or ownership conflict. |
| Start authorized manual session | Corrected / working | After handover, open Session & authorization, confirm on-site/shutdown authorization and start. Blocked with exact reason while EMS still owns control, setup missing/invalid, or no acknowledgement. |
| Fresh control telemetry | Working | Shared owner snapshot and dynamic `local_acquisition_snapshot` evidence; preflight fails closed when stale/invalid. |
| Edit/change Passive Gdes/Blo/Bup | Corrected / working | Requires handover, active authorized session and verified Passive context; signed integer text entry fixed; review/apply remains atomic six-word 0x1187/6. |
| Change supported operating mode | Working subject to authorization/preflight | Self-use 0, Passive 3; Peak Shaving 4 only with explicit opt-in, configured thresholds and commissioned rule. Unsupported/unverified applicability remains disabled with reason. |
| Review and Apply | Working subject to preflight | Each Apply rechecks authorization, ownership handover, fresh electrical/fault/BMS/protection evidence, gateway capability, readback and per-session command/restoration budget. README/UI surface exact refusal reason; no automatic retry. |
| Verify readback | Working | Immediate and fresh readback surfaced in latest command/readback fields and message. |
| Continue electrical experiments | Working subject to manual session budget | Manual authorization/session commands are independent of the EMS per-boot counter; a new short-lived authorization/session is created after Restore & finish without changing EMS counts. |
| Restore manual starting baseline | Working | **Restore & finish** restores exact captured manual original (or classified Peak Shaving mode-only rule), verifies readback and closes session/revokes authorization. Restoration renewal flow remains for expired/exhausted authorization. |
| Return to autonomous regulation | Corrected / working (synthetic) | After manual session ends, explicit **Return to autonomous regulation** (or EMS Start EMS) reacquires ownership and runs fresh preflight; no write if profile already matches, otherwise guarded by budget/reserve. |
| Edit/save EMS desired reference | Working | EMS Controller editor saves validated stored reference; no inverter write; pending state shown. |
| Activate changed EMS reference | Corrected / working (synthetic, budget-limited in production) | Explicit **Activate reference** sends current `expected_desired`; missing/outdated values fail closed with `reference_confirmation_mismatch`. Applies change-only while active through fresh preflight/readback and bidirectional authorization planning. In current production 7/8 + reserve 1 + headroom 0, it is unavailable with `write_budget_reserved_for_restoration`; no counter/reserve bypass is added. |
| Stop & Restore autonomous original | Working | Ordered fresh-preflight restoration (mode/schedule sequencing), consumes only reserved slots, retains access to its reserved write even when a saved draft equals the original, clears obligation after verified readback. |
| Return to autonomous with pending reference | Corrected; synthetically verified | Deliberate operator Start activates the stored desired reference through fresh preflight/change-only/readback while preserving the original obligation and reserve; if budget prevents it, fails closed without writes. Automatic restart/communication recovery instead resumes the previously verified active profile and leaves the pending reference pending. |
| Unsupported settings/scope | Unsupported / disabled | Modes 1/2/other uncommissioned functions, timeout/action writes, ten-word extended Passive semantics and generic register writes are not exposed or authorized; each disabled control explains why. |
| Live active-reference activation after budget renewal | Requires operator-reviewed budget lifecycle | Current production has no normal headroom; activation requires a separately reviewed operator/maintenance lifecycle and fresh verification, not an automatic reset. |
| Physical verification of any new setting | Requires physical verification | Software/synthetic verification is not a physical claim; supervise any physical change with the documented preflight/readback/restoration and independent shutdown readiness. |

## Write-budget accounting investigation (read-only)

The controller journal contains seven `autonomous_command_verified` events
with `physical_transmission=true`, all six-word Passive schedule writes:

1. 2026-12-24T22:06:30Z activate `[0,0,0,100,0,400]` (`write_count_boot=1`)
2. 2026-12-24T22:58:57Z restore `[0,0,0,0,0,0]` (`write_count_boot=2`)
3. 2026-12-24T23:03:20Z activate `[0,0,0,100,0,400]` (`write_count_boot=3`)
4. 2026-12-24T23:09:46Z restore `[0,0,0,0,0,0]` (`write_count_boot=4`)
5. 2026-12-24T23:12:06Z activate `[0,0,0,100,0,400]` (`write_count_boot=5`)
6. 2026-12-24T23:20:05Z restore `[0,0,0,0,0,0]` (`write_count_boot=6`)
7. 2026-12-24T23:24:28Z activate `[0,0,0,100,0,400]` (`write_count_boot=7`)

No `autonomous_command_verified` physical transmission occurred after that
activation; the final known Passive profile remains `3/0/100/400`. Two failed
earlier restoration attempts (22:44 and 22:51) were preflight-blocked with zero
physical transmission; they did not increment `write_count_boot`. The seven
recorded physical schedule writes match the stored `write_count_boot=7`
exactly.

`restart_recovery_writes=6` was accumulated on six controller restarts/state
transitions under pre-Phase-8.7 code. Commit `755911c` corrected
`_supervise_recovery` to increment this counter only by actual physical writes
(`_write_count_boot` delta); before that correction every successful recovery
incremented it by one even for verified matching zero-write recovery. The
persisted legacy value `6` must not be treated as six physical recovery writes;
it remains preserved and is not reset by this change. Current code does not
create new spurious increments and does not block a verified matching recovery
based solely on this historical counter. The response now exposes
`normal_write_headroom` (currently `0`) and a note explaining the counter basis.
Saving a pending reference equal to the captured original does not release the
live restoration reserve: the reserve is computed from both the existing active
profile and the proposed post-write plan (maximum), so `Stop & Restore` still
retains its reserved write slot.

### Authorization and budget lifecycle

- Controller autonomous authorization is the owner-only configured
  `permanent_autonomous` file (currently valid with commands/scopes and
  expiration `2027-12-24T23:22:19Z`). It is separate from Viewer manual
  authorization and has no generic renewal endpoint; renewal requires an
  explicit owner-reviewed authorization file/configuration lifecycle. Expired
  or invalid authorization blocks new writes and fails closed.
- Per-boot autonomous write budget `max_writes_per_boot=8` is persisted in
  controller execution state across ordinary service restarts. Normal recovery
  writes and explicit activation/Start/Transfer use it only above the computed
  restoration reserve; `Stop & Restore` may consume the reserved slot(s).
- With `7` used, `8` maximum and reserve `1`, normal headroom is `0`. A changed
  autonomous reference needs at least one normal schedule write, so legitimate
  future autonomous setting changes **cannot** be supported by resetting,
  bypassing or increasing anything in this task. Options requiring separate
  operator review are: use manual Inverter Control for experiments (independent
  manual authorization budget), or approve a future maintenance/budget-renewal
  lifecycle plus fresh preflight/physical verification. This change deliberately
  leaves the counters, limits, authorization and production state untouched.

## Verification performed

Focused isolated synthetic tests (no production service/device access):

```text
tests/test_ems_plan_scope.py (11 review + 4 resume regression tests passed)
tests/test_phase9c_operator_workflow.py + browser workflows
  (10 backend + 4 browser passed; includes sanitized legacy-production fixtures)
tests/test_phase9b_lifecycle.py + 8.7D restoration + recovery integrity +
  EMS autonomous execution (85 passed)
tests/test_supervised_ems_commissioning.py (20 passed)
follow-up operator-workflow regression: failed budget-limited Start/Transfer
  after Stop & Restore preserves restored state and original evidence
  (tests/test_phase9c_operator_workflow.py; included in 120 focused passed)
tests/test_ems_controller.py + tests/test_ems_autonomous_execution.py +
  8.7D restoration sequencing (previous focused run)
tests/test_ems_controller_panel_browser.py / viewer / earlier browser runs
  (previous focused runs)
```

The sanitized production structure fixture removes the additive
`active_profile` field from a checksummed v2 state with `write_count_boot=7`,
`max_writes_per_boot=8`, `restart_recovery_writes=6`, reserve `1`, preserved
original snapshot and cleared ownership, then restarts with a pending stored
reference. Valid `last_verified_actual` migrates without writes; missing both
active-profile and last-verified evidence enters `fault` with
`active_profile_unavailable` and Stop & Restore still succeeds using the
reserved write.

## Mixed-version compatibility and confirmation contract rollback

- **New Viewer with an older controller (no `active_profile` / pending fields
  or `activate-reference` action):** the Viewer hides the pending-reference
  status and Activate reference control; existing manual-control, Start,
  Transfer, Pause and Stop & Restore flows remain usable. No new required field
  is added to existing controller status payloads consumed by the Viewer.
- **Older Viewer (`3ff976c`) with the new controller:** the older Viewer sends
  an empty `activate-reference` payload without `expected_desired`. The new
  controller rejects it with `reference_confirmation_mismatch` before ownership
  lease validation, reads or writes. Activation remains safely unavailable
  until the Viewer is updated; no unintended reference change can occur.
- **Rollback controller to older version while keeping new Viewer:** the new
  Viewer sees the older additive-field absence and hides Activate reference;
  manual workflows continue, and older controller behavior applies.
- **Rollback Viewer to older version while keeping new controller:** Activate
  reference is refused fail-closed by the confirmation contract; manual
  workflows and Stop & Restore remain available. To restore pending-reference
  activation under a mixed rollback, roll back Viewer and controller together
  or use the matching compatible pair. No software rollback implies physical
  restoration.

## Smallest deployment and rollback plan (not executed)

See [Phase 9C final controlled deployment procedure](phase9c-controlled-deployment.md)
for the complete Viewer-and-ARI-controller-only runbook. Summary:

1. Deploy to an isolated Viewer deployment snapshot and Omarchy controller
   project/venv/unit only after separate operator approval; preserve current
   rollback bundles. No config/gateway/authorization/token/device changes.
2. Activate Viewer first during a low-risk observation window; verify current
   controller compatibility (new additive fields optional, old controllers keep
   working; manual handover/return actions use existing controller action
   semantics and fail closed on proxy errors).
3. Deploy controller revision, allow change-only restart recovery with zero
   writes, verify `write_count_boot=7`, reserve `1`, headroom `0`, original
   digest/obligation unchanged and six fresh supervision cycles with ownership
   renewals and unchanged gateway counters.
4. Verify Viewer shows active profile, pending reference status, exact budget
   line, manual takeover blocked/unblocked transitions and Activate reference
   refusal at zero headroom. Stop before any physical setting change.
5. Roll back with the preserved Viewer previous deployment and remote
   controller rollback bundle if any checks fail; no physical restoration is
   implied by software rollback.
