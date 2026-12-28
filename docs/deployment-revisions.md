# ARI Omarchy deployed component revisions

Status: **verified read-only deployment record for the workstation Viewer,
Omarchy components and Toshiba/Labor components**, originally recorded
2026-12-27 UTC and re-verified by read-only process/unit/snapshot inspection on
2026-12-28 (approx. 18:40 CET) on branch `feature/autonomous-ems-controller`.
This is a read-only operational record; no credentials, tokens, private device
addresses, backup contents or hardware serial details are included.

The 2026-12-28 inspection corrected the Omarchy EMS controller revision record:
the live unit/process runs commit `4b1f801`, not the previously documented
`3b1f6cf`. Application version alone (`0.11.0`) does not identify a build.

## Deployed components (verified 2026-12-28)

All inspected components report application version `0.11.0`. The workstation
Viewer runs from a managed immutable deployment snapshot; Omarchy components
run from owner-only snapshots/venvs under the service user's home directory.
Toshiba/Labor runs a mix of one editable clean repository (gateway) and one
snapshot/venv (local acquisition).

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Source fingerprint (runtime paths) | Deployment / process identity | Verification status |
|---|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | `~/ari-sofar-monitor/.ari-sofar-runtime/deployments/20261228T155858Z-08c3f8a904eb-64e3cd933ab0-ea4628` (`launcher.py`, `.venv/bin/python`) | `08c3f8a904eb5ddf1134ab6938504b191838a645` (`feature/autonomous-ems-controller`, clean) | `64e3cd933ab0f2fefd52cf9455ad5c71f1bd45a1c5436329cfcb081c045235cf` | `deployment_id=20261228T155858Z-08c3f8a904eb-64e3cd933ab0-ea4628`; binding fingerprint `b415c0b9febce5942519c53571c2c5e3686fe973717b69bd0dea52823c49c77d`; start `2026-12-28 16:59:02 CET` | **Verified live** from active manifest, recomputed fingerprint, process and APIs; schema v9 |
| Omarchy RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `~/Projects/ari-sofar-gateway-73dc63c` / `~/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | `73dc63c134b4ca2d55f0007731affda1a27fb490` | `68715df52a6148bdbc20ad54100da022a26fd30ce4f20b580389593f8e8d8ac1` (runtime subset shipped in snapshot; committed runtime+requirements fingerprint differs because requirements.lock is absent from snapshot) | Snapshot directory `73dc63c`; no deployment manifest; start `2026-12-27 09:46:24 CET` | **Verified live**; contract `ari-rtu-gateway/1`; venv tree matches snapshot |
| Omarchy local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | `~/Projects/ari-sofar-ram-first-local-20261228` / `~/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Runtime source matches `f66170e23ae8fe51e209411d7d24c2a62ae02a24`; snapshot has no `.git`, so full-tree commit identity is inferred | `4117221289c4a6d10d5d3895156e2fe98060984487dc76ac53c23f79883cec1b` | Snapshot directory `ram-first-local-20261228`; no deployment manifest; start `2026-12-28 13:25:14 CET` | **Verified live with limitation:** runtime paths exact, venv matches snapshot; non-runtime snapshot files differ from commit tree, full-tree dirty state unproven; read-only state, schema v1 |
| Omarchy EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | `~/Projects/ari-sofar-ems-controller-4b1f801` / `~/.local/venvs/ari-sofar-ems-4b1f801/bin/python` | `4b1f801d48b2d28e16b78d4c1e6d36aab33daf93` (`fix(control): preserve restored state on budget-limited start`; Phase 9C branch, not ancestor of workstation `08c3f8a`) | `54771f2d16b0feb3309dcdc9378792b0bcf4b318d1f9be94b1f2323349635781` | Full 767-file snapshot byte-identical to commit `4b1f801`; venv `ari_sofar` tree matches snapshot; no deployment manifest; stale venv `direct_url.json` still names older `0f1a66d`; start `2026-12-27 22:08:09 CET` | **Verified live**; state v1, execution v2, report contract `ari_sofar_ems_controller_shadow_v1`, live Phase 9C fields present |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `~/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at clean repository `~/ari-sofar-monitor/src` | `e378cf80e120b2239f317323e249df3704741929` (`feature/autonomous-ems-controller`, clean) | `3c5c73119939517f4423326d6a8f75f4495a3000c8832243fa9a648eba45f7e3` | No deployment manifest; runs from mutable clean repository HEAD; start `2026-12-28 11:46:28 CET` | **Verified live**; contract `ari-rtu-gateway/1`; mutable-repo deployment risk noted |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Snapshot `~/Projects/ari-sofar-local-acquisition-local-20261228` / `~/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python` | Runtime source matches `f66170e23ae8fe51e209411d7d24c2a62ae02a24`; snapshot has no `.git` | `4117221289c4a6d10d5d3895156e2fe98060984487dc76ac53c23f79883cec1b` | Snapshot directory `local-acquisition-local-20261228`; no deployment manifest; start `2026-12-28 13:32:24 CET` | **Verified live with limitation:** same runtime-path/no-`.git` limitation as Omarchy local acquisition; read-only, `write_authority=false` |

No Toshiba-named local workstation or Omarchy units were present; the
applicable Toshiba components are the Toshiba/Labor host services above.

### Resolved controller revision discrepancy

Previous records named controller revision `3b1f6cf8b73e5e152ca1bfd038e70fb02a45e043`
and runtime snapshot `~/Projects/ari-sofar-ems-controller-3b1f6cf`. That
snapshot still exists on Omarchy (runtime fingerprint
`e096a6a8797642f3b5960391d69df77fa737794c918814a6031805443330bd48`) but is
**not** referenced by the active unit or process. The active unit, cwd,
venv and full snapshot are `4b1f801`. This explains the live Phase 9C fields
(`active_profile`, `execution_mode`, pending reference/reserve fields and
`actions["activate-reference"]`) that were absent from `3b1f6cf` source. The
controller documentation/record is therefore corrected here; the older
snapshot is retained as inactive historical material only.

The historical `3b1f6cf` change was a compatibility hotfix on top of `73dc63c`
for partially mask-supported multiword control blocks, using the existing
authenticated local-acquisition on-demand endpoint without adding direct
serial/gateway access. That behavior remains documented in
[EMS controller contracts](ems-controller.md) and
`tests/test_ems_phase8_2a.py`.

## Verified deployment invariants

- Fixed Passive desired/actual profile `3 / 0 / 100 / 400 W` with stored
  Passive timeout/action `0/0`; automatic dual-PCU switching and PCU selector
  commissioning remain disabled.
- Original restoration snapshot and authorization remain preserved; ownership
  is held under the autonomous controller lease with renewed local and gateway
  leases.
- Execution state and energy checkpoint are checksummed v2 formats. The
  energy v2 migration preserved counters and reset only live continuity as
  designed; legacy measurement history remains untouched.
- No physical inverter write was transmitted during deployment or recovery.
- Pre-deployment rollback archives preserve previous units/config/state and
  consistent SQLite copies for the prior deployed stack.

## Source synchronization

Verified runtime source synchronization is mixed and explicit:

- Omarchy gateway runtime paths match `73dc63c`.
- Omarchy EMS controller snapshot matches `4b1f801` byte-for-byte across all
  767 files; the venv package copy matches the snapshot.
- Omarchy and Toshiba/Labor local-acquisition runtime paths match `f66170e`
  (snapshot has no `.git`; full-tree cleanliness cannot be directly verified).
- Toshiba/Labor gateway runs editable from clean repository HEAD `e378cf8`.
- Workstation Viewer runs managed snapshot `08c3f8a` (clean manifest).

None of the remote components expose the Viewer deployment manifest contract,
and only application version `0.11.0` plus component contracts are reported by
APIs. The proposed permanent runtime identity surface should close that gap
(application version, Git revision, deployment identifier, source fingerprint,
API contract version, supported capabilities, process start time and component
compatibility status) without exposing credentials or private paths.

## Phase 10B live verification note and Phase 10C resolution

During read-only Phase 10B verification the running EMS controller `/api/v1/status`
exposed `execution.active_profile`, `execution.pending_reference_change`,
`execution.pending_reference_change_fields`, `execution.restoration_write_reserve`,
`execution.normal_write_headroom`, `execution.restart_recovery_writes_note` and
`actions["activate-reference"]`, which were absent from documented `3b1f6cf`
source. Phase 10C read-only inspection verified the live unit/process/snapshot
is `4b1f801` and resolved the discrepancy as recorded above. The Phase 10B
Viewer compatibility assessment therefore applies to the actual live
controller `4b1f801`, not to the stale `3b1f6cf` record. See
[Phase 10B independent verification](engineering/phase10b-readiness-verification.md).
