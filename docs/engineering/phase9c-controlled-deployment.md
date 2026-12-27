# Phase 9C final controlled deployment procedure

Status: **prepared procedure only; not executed.** Targets only the ARI
Workstation Viewer deployment and the ARI Omarchy EMS controller
project/venv/unit. No gateway, local acquisition, Toshi/Labor, production
configuration, authorization/token, ownership, counter or physical device
change is included. Do not access `/mnt`.

## Scope and invariants

- Source: reviewed `fix/phase9c-operator-workflow` commit (use the exact final
  frozen commit reported with publication; record its full SHA in deployment
  evidence).
- Only allowed mutations: install a new immutable Viewer deployment snapshot
  via the existing lifecycle deployment mechanism; replace the Omarchy
  controller project/venv/unit with verified staged artifacts and restart only
  `ari-sofar-ems-controller.service`.
- Forbidden actions: physical commands/selector writes, ownership transfer,
  starting/stopping EMS regulation intentionally, counter reset, authorization
  or config edit, gateway/local-acquisition/service restart, Toshi/Labor
  changes, `/mnt` access, merge/tag of branches.
- Stop and report immediately if any precheck/verification fails, any activation
  requires a physical write, or recovery does not reach verified
  `active_regulation` with zero writes. Do not attempt corrective physical
  actions.

## 1. Freeze and prechecks (local + Omarchy, read-only)

1. Confirm working tree clean and HEAD equals the frozen final commit SHA;
   confirm standalone recovery tool is from the same commit.
2. Revalidate existing rollback bundles/checksums:
   - Viewer previous deployment snapshot and backup bundle;
   - Omarchy controller rollback bundle (`SHA256SUMS` and `rollback.sh`).
3. Baseline live state:
   - controller `active_regulation`, Passive `3/0/100/400`, timeout/action
     `0/0`, ownership held/renewing, `write_count_boot=7`,
     `max_writes_per_boot=8`, `restart_recovery_writes=6`,
     `restoration_write_reserve=1`, normal headroom `0`,
     `restoration_required=true`, `restoration_verified=false`,
     `unresolved_write=null`, original snapshot digest
     `3c27c8a2cfbfd74d7e6b91f0bdda3597b09ffb5ac14ff03566a188a8a982f39e`;
   - no active manual session/unresolved write; gateway command-write counters
     zero/unchanged; ARI gateway and local-acquisition baseline PID/invocation
     and session IDs recorded; both Viewer devices online/fresh.
4. Verify staged source/unit/venv/import+config `--check` artifacts match the
   frozen commit and baseline controller config/authorization hashes. Do not
   modify production config or authorization.

## 2. Viewer deployment (first)

1. Activate the new immutable Viewer deployment snapshot for the frozen commit
   using the existing lifecycle deployment path (keep the previous snapshot
   preserved).
2. Verify Viewer running revision equals the frozen commit, both installations
   online, fresh owner telemetry, EMS proxy online and manual Apply still
   blocked while EMS owns control (`manual_handover_required`).
3. Confirm new Viewer against the old controller is fail-closed: pending
   reference activation remains hidden/unavailable because legacy controller
   status lacks the additive active-profile/pending fields; existing manual
   takeover, Start, Pause, Stop & Restore and authorization views remain
   functional. Confirm no new physical commands, auth changes or ownership
   transfers occurred.
4. Stop and roll back Viewer if revision, telemetry, proxy, manual restriction
   or gateway/local-acquisition continuity checks fail.

## 3. ARI EMS controller deployment

1. Reconfirm staged controller target hashes and current live baseline.
2. Stop only `ari-sofar-ems-controller.service`; preserve the old unit as an
   owner-only `.pre-phase9c-<UTC>` copy, install the staged unit pointing to the
   staged project/venv, `daemon-reload`, start the service. Do not touch gateway
   or local-acquisition services.
3. Allow automatic change-only restart recovery only. Assert zero physical
   writes: `write_count_boot` remains `7`, `restart_recovery_writes` remains
   `6`, `restoration_write_reserve` `1`, normal headroom `0`, original digest
   unchanged, `restoration_required=true`, `restoration_verified=false`,
   `unresolved_write=null`. Verify legacy state migration derives
   `active_profile=3/0/100/400` from valid `last_verified_actual` without
   adopting any pending stored reference. If a write is required, or recovery
   blocks/faults, stop and report.
4. Observe at least six consecutive fresh successful supervision cycles:
   `active_regulation=true`, `regulation_confirmed=true`, fresh/healthy
   supervision with no blockers, active/desired profile unchanged `3/0/100/400`
   timeout/action `0/0`, `active_profile`/pending state correct, both local and
   gateway ownership leases renewing, counters/obligation/digest unchanged,
   gateway and local-acquisition identities/counters unchanged.

## 4. Final mixed-version verification and stop

1. Verify Viewer displays the new controller status: active applied profile,
   pending reference status (none unless pre-existing pending desired), execution
   permissions line (`writes 7/8`, `normal headroom 0`, `restore reserve 1`,
   restoration obligation required), manual takeover/restore restrictions and
   Stop & Restore availability.
2. Confirm `activate-reference` is unavailable/refused at zero headroom with
   `write_budget_reserved_for_restoration`; do not attempt any physical change.
3. Confirm old Viewer + new controller behavior is fail-closed
   (`reference_confirmation_mismatch` for missing `expected_desired`) and that
   rollback of either component cannot silently activate a pending or
   unintended reference.
4. Preserve all evidence (prechecks, hashes, status snapshots, six-cycle log,
   post-deploy remote verification, rollback checksum verification) under
   `.private-evidence/`. Stop after verification; physical setting changes
   require separate explicit authorization.

## 5. Rollback

- Viewer: restore preserved previous deployment snapshot/bundle if Viewer
  verification fails.
- Controller: restore old unit/source/venv and preserved state according to the
  verified rollback bundle if controller recovery/supervision fails.
- Rollback is fail-closed for pending-reference activation under mixed versions;
  software rollback does not imply or perform physical restoration. Any actual
  restoration remains an explicit separately authorized operator action.
