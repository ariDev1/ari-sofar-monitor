# Phase 9B manual control, ownership and recovery integrity

Status: implemented and synthetically tested in the isolated Phase 9 review
worktree; not deployed or operationally verified.

## Shared-snapshot ownership for standalone recovery

`tools/recover_active_session.py` passes a shared-snapshot local-owner
handover (`command/recovery.py::production_local_ownership`) into
`recover()`. The recovery sequence preserves the existing single-owner rules:

1. Fresh command preflight runs while the local acquisition owner is still
   publishing snapshots.
2. Gateway command ownership is acquired once for the protected recovery
   operation and released in a `finally` block.
3. For each command window, Viewer acquisition is paused, the local acquisition
   owner lease is acquired in `manual_control` mode, fresh gateway FC03
   readback/write/readback proceeds, the local owner lease is released, and
   Viewer acquisition is resumed.
4. Local-owner handover failure refuses the command before any readback/write,
   resumes Viewer acquisition, releases gateway ownership, retains the
   restoration authorization and records a journal failure event.

The standalone tool does not change configuration, retry writes or bypass
freshness/authorization checks.

## Verified lifecycle

Focused synthetic tests in `tests/test_phase9b_lifecycle.py` use production
Viewer, EMS controller, controller proxy/status API and recovery classes with
simulated hardware and ownership:

- Autonomous EMS Fixed Passive `0/100/400` activation → explicit manual
  handover → manual session `Blo 100 → 197 → 400 W` → manual restoration to
  `100 W` → explicit return to autonomous → verified supervision → independent
  autonomous `Stop & Restore` to the captured original `0/0/0` mode-0 state.
- Manual restoration returns only to the manual session's captured original
  (`0/100/400`); the autonomous controller's immutable original snapshot and
  restoration obligation remain unchanged and separate.
- Viewer shutdown during a manual session leaves the recovery capture and
  audit session in progress, refuses further restoration/end actions, and a
  fresh Viewer manager recovers the session as restoration-only with no
  automatic write.
- Controller restart during manual ownership preserves `manual_ownership`, the
  autonomous original snapshot and write counter; explicit manual continuation,
  restoration and return to autonomous succeed.
- Stale owner snapshot and competing/lost local ownership lease fail closed
  before physical transmission; explicit retry after fresh evidence/lease
  succeeds.
- Uncertain manual write outcome and failed restoration readback enter
  reconciliation-required state with no automatic retry; explicit Restore
  performs fresh read-only reconciliation and succeeds when the device already
  matches the captured original.
- Gateway read-loss during autonomous supervision enters
  `communication_lost` without writes; reconnection returns to verified
  `active` without writes.

## Budget separation

- Viewer manual commands use the operator physical authorization/session
  `max_commands` budget and its projected restoration reserve. Manual commands
  do not increment the EMS controller's per-boot write counter or consume its
  restoration reserve.
- The EMS controller's `max_writes_per_boot` and
  `restoration_write_reserve` remain persistent and protected across manual
  ownership handover and return to autonomous. Normal recovery writes may not
  consume the restoration reserve; explicit autonomous `Stop & Restore`
  consumes it in the ordered restoration sequence.
- These are independent budgets: neither manual authorization exhaustion nor
  manual ownership changes grant additional autonomous writes, and manual
  restoration does not discharge the autonomous original-snapshot obligation.

## Legacy SQLite dependency trace

### Lifecycle-relevant read-only SQLite (retained intentionally)

- `control/evidence.py` and the static branch of `control/shared_frame.py`
  read persisted Viewer evidence read-only for static commissioned metadata and
  configured battery limits that are not owner-acquired fast telemetry.
- `shared_frame.overlay()` replaces owner-managed dynamic configuration and
  capability masks from the authoritative shared acquisition publication while
  preserving newer manual verified readbacks; owner failure/staleness fails
  closed.
- Non-owner-managed configuration families (for example extended Passive
  schedule fields, remote-power/feed-in/Peak Shaving/remote-on-off evidence)
  still use persisted Viewer readbacks through the existing fail-closed
  freshness and gateway-readback gates. This Phase 9B scope does not migrate
  those unrelated command families.

### Durable control/audit state (not live measurement dependency)

- Control audit (`control/audit.py`), Viewer verified command readbacks
  (`control/interactive.py` persistence helpers), recovery capture JSON and EMS
  controller state/original snapshot files intentionally remain durable local
  artifacts required for audit, restoration and crash recovery.

### Unrelated legacy SQLite dependencies (unchanged)

- Legacy EMS shadow/research runtime (`ems/api.py`, `ems/shadow.py`,
  `ems/supervisor.py`, `ems/replay.py`) still uses
  `ProductionMeasurementAdapter`/Viewer SQLite evidence. It is outside the
  manual-control/EMS-controller shared-snapshot lifecycle corrected here and
  was not expanded in scope.
- System Log (`control/system_log.py`), Activity Log (`control/activity.py`)
  and storage overview (`control/storage_overview.py`) read SQLite for their
  own read-only views; they do not authorize or transmit physical commands.

## Deployment scope

Code changed in this Phase 9B correction:

- `src/ari_sofar/command/recovery.py`
- `tools/recover_active_session.py`
- Phase 9 shared-snapshot/manual-control code already on the review branch
- focused synthetic regression `tests/test_phase9b_lifecycle.py`

No production configuration, service unit, gateway rule, token, register
definition, device identity or physical device setting is changed by this
commit. Any later deployment must update the installed Viewer and standalone
recovery tool revisions together, keep the existing separate tokens and
command-token provisioning, and complete operational validation separately.
