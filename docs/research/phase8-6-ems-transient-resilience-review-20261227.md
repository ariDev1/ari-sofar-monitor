# Phase 8.6 EMS transient-acquisition resilience — implementation and independent safety review (2026-12-27)

Status: **offline/synthetic implementation and independent read-only review only.**
No controller deployment, production configuration/state/database change, service
restart, physical command, inverter write, selector change or `/mnt` access was
performed. No broad/full regression suite was run; validation used focused
synthetic tests and affected-component selection.

## 1. Incident reproduced

The 2026-12-27 11:35 UTC fault began with a normal local-acquisition timeout on
`dc_bus_voltage` (1.032 s), conservative gateway channel quarantine and local
mask invalidation. The resulting snapshot temporarily marked mask-gated blocks
`capability_unknown`, including `operating_state`; the controller's on-demand
partial fault-word read hit the quarantine window (`connection_lost`, no serial
transmission).

The deployed controller (`3b1f6cf`) then:

1. compared missing `operating_state` (`None`) with the last verified state `2`
   and emitted a false `inverter_restart_or_state_transition_detected`;
2. retried recovery preflight while local acquisition was reacquiring masks and
   read mask/block/on-demand evidence spanning multiple acquisition generations;
3. saw `operating_state=2` alongside still-missing configuration blocks and
   latched terminal `fault`/`recovery_preflight_blocked`, even though the
   inverter remained in Passive `3` with `Gdes/Blo/Bup = 0/100/400 W`,
   timeout/action `0/0` and `unresolved_write=null`.

No physical write occurred; the standing original-restoration obligation was
preserved. Independent inspection identified the incident as controller
evidence/state-machine handling rather than external bus contention.

## 2. Implemented resilience changes

Source changes are confined to the EMS controller snapshot/read and execution
state-machine path:

- **Bounded recoverable degradation:** temporary mask reacquisition, missing or
  stale communication evidence and missing operating state enter
  `communication_lost` (or bounded `recovering` during controller restart
  recovery) rather than a terminal fault. Writes are suspended,
  `active_regulation=false` and `regulation_confirmed=false`; ownership,
  original restoration obligations and write counters are retained.
- **Automatic recovery only on complete matching evidence:** degradation is
  bounded by `communication_loss_limit`; exhaustion becomes terminal `fault`
  and releases ownership. Supervision resumes only after coherent fresh
  preflight passes and the desired profile matches.
- **No missing-state transition:** operating-state comparison requires both the
  previous and observed operating state to be non-`None`; missing operating
  state never triggers a state-transition event in active, recovery or
  communication-recovery paths.
- **Coherent generation binding:** preflight/read sessions pin one snapshot
  generation; every snapshot/block/on-demand outcome carries the acquisition
  generation used. Mixed known generations, mixed known/unknown generations or
  all-unknown local-acquisition evidence are rejected with
  `evidence_generation_incoherent`. Partial-mask on-demand responses without a
  valid generation are never aliased to the pinned generation. Snapshot
  sequence validation rejects booleans/non-integers.
- **Terminal classification preserved:** confirmed BMS/protection failures,
  zero/non-positive dynamic or configured current limits, actual timeout/action
  mismatch, explicit unsupported-by-mask/missing-block contract errors,
  permission/configuration refusals, malformed evidence, restoration failures
  and exhausted recovery limits remain terminal fail-closed outcomes.
- **Coherent restoration/reconciliation:** `Stop & Restore` and read-only
  restoration reconciliation reject incoherent/missing-coherence evidence before
  classifying timeout mismatch or clearing restoration obligations.
- **Off-grid classification:** a confirmed off-grid operating state remains a
  recoverable transition/recovery condition, including when a transient
  communication failure coincides; any confirmed safety/configuration blocker
  alongside it remains terminal.

## 3. Focused synthetic regression coverage

New `tests/test_ems_transient_resilience.py` reproduces the incident and covers:

- full mask-reacquisition/capability-unknown snapshot with missing operating
  state: recoverable degradation, no writes, ownership/restoration/write
  counters preserved, no false transition event, automatic no-write recovery;
- missing operating state alone in active and communication-recovery paths;
- bounded degradation limit exhaustion in active and `recovering` states:
  terminal fault, ownership release, no writes, obligation preserved;
- mixed acquisition generations in active supervision and partial-mask on-demand
  mismatch/missing sequence;
- stable-session snapshot pinning across cache expiry;
- malformed/boolean snapshot sequence rejection;
- mask-block degradation and recovery;
- genuine terminal safety/configuration failures (BMS protection, zero dynamic
  current limit, nonzero timeout/action, permission refusal, explicit
  unsupported/missing snapshot contract), including graceful off-grid versus
  terminal safety classification;
- communication failure coexisting with a confirmed terminal blocker in active,
  communication-recovery and restart-recovery paths;
- mixed-generation `Stop & Restore` and reconciliation obligation preservation;
- multi-run failure-category terminal precedence and configured current-limit
  validation.

Existing timestamp-integrity and controller fakes were updated only to declare a
consistent synthetic snapshot generation.

## 4. Independent safety review disposition

An independent read-only safety review examined the working-tree diff and
focused tests against the required safety invariants. Findings were dispositioned
and followed by two read-only re-review passes:

| Severity | Finding | Disposition |
|---|---|---|
| High | `stop_and_restore`/`reconcile` could classify timeout mismatch or clear obligation from incoherent-generation evidence | Fixed: both require coherent snapshot evidence and treat incoherence as read failure; tests added. |
| Medium | `comm_failure` short-circuit could hide confirmed safety/config blockers read from another block | Fixed: preflight classification runs before comm-loss handling in active/recovery/communication-recovery paths; mixed terminal blockers fault closed; tests added. |
| Medium | Partial on-demand missing/invalid generation could alias to base generation; unknown generation ignored beside known generation | Fixed: no aliasing, all unknown local-source generation rejected, sequences validated; tests added. |
| Medium | Unsupported capability/missing block and configured-limit conditions classified transient | Fixed: explicit capability/contract errors terminal; fault coverage/current-limit special cases tightened; tests added. |
| Medium/Low | Multi-run failure categories were last-write-wins | Fixed: all categories preserved with terminal precedence; test added. |
| Medium | Re-review found all-unknown local evidence still coherent and off-grid classification inconsistent with communication/terminal blockers | Fixed: all-unknown rejected; off-grid recoverable transition separated from terminal safety/config blockers; tests added. |
| Low | Configured current-limit special-case checked presence instead of validity | Fixed: validity/positivity checked; direct test added. |

**Final independent re-review result: no blocking, high or medium findings
remain.** The reviewer noted only a non-blocking test-coverage observation that
the direct `SnapshotClient.fetch_snapshot` boolean-sequence check is covered
indirectly through the snapshot-reader regression.

## 5. Validation

- `scripts/test.sh focused tests/test_ems_transient_resilience.py
  tests/test_ems_autonomous_execution.py tests/test_ems_timestamp_integrity.py
  tests/test_ems_phase8_2a.py tests/test_ems_controller.py` — **122 passed**.
- `scripts/test.sh docs` — documentation links verified.
- Changed Python files compiled and `git diff --check` clean.
- `scripts/test.sh component` — 76 affected test files selected from the final
  changed files; **1036 passed**, 1 pre-existing multiprocessing fork
  `DeprecationWarning` in `test_modbus_rtu.py` (no failure).
- No deployment, production service restart/configuration change, physical
  command, inverter write, selector change or `/mnt` access was performed.
