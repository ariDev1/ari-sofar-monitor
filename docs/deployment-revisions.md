# ARI deployed component revisions

Status: **verified deployment record for the Workstation Viewer, Omarchy/home
components and Toshiba/Labor components**, updated 2026-12-31 UTC on branch
`feature/operator-interface-simplification`. Controller services remain at
`11fb23c85acc83dc3d6bac366391d6f5f589a985`; the Viewer now runs the database/
lifecycle hardening revision `fd7b82f605dc51fd3604e7e0392028bb6f966235` with the
previous semantic-message deployment
`20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` (`27649a6`) preserved as the
rollback target. Annotated milestone tags
`operator-interface-milestone-20261231-viewer` (`09f65fb`) and
`operator-interface-milestone-20261231-controller` (`11fb23c`) preserve those
published milestone revisions; see
[operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
and [operator-message-standard](operator-message-standard.md).
The Labor operational baseline is recorded
in [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
This is an operational record; no credentials, tokens, private device
addresses, backup contents or hardware serial details are included.

This record supersedes earlier inspection tables for current-state reporting;
earlier deployments and verification notes remain in Git history.

## Current deployed state (verified 2026-12-31 UTC)

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Deployment / process identity | Verification status |
|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `fd7b82f605dc51fd3604e7e0392028bb6f966235` (`feature/operator-interface-simplification`, clean, pushed; database/lifecycle metadata hardening; tag `operator-interface-milestone-20261231-viewer` remains at `09f65fb`) | `deployment_id=20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e`; listens `127.0.0.1:8788`; previous deployment `20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` (`27649a6`) preserved for rollback | **Verified live** through `/api/v1/application` (`running_revision=fd7b82f`, `database_schema_version=9`, matching `database_identity`), corrected lifecycle update using legacy-metadata migration fallback and post-stop quiescent schema validation, and fresh telemetry from both installations; no controller, gateway or acquisition service was restarted |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-11fb23c/bin/python` | `11fb23c85acc83dc3d6bac366391d6f5f589a985` (snapshot `ari-sofar-ems-controller-11fb23c`; tag `operator-interface-milestone-20261231-controller`) | Tarball snapshot + per-revision venv; active PID `2527093` verified 2026-12-31; snapshot runtime-file digest matches `11fb23c`; service reports `0.11.0`; previous snapshot/venv `d676173` and unit backup `.bak-pre-11fb23c` preserved; baseline `/home/rene/.local/state/ari-sofar-baselines/20261231T122359Z-pre-11fb23c-omarchy` | **Verified live** 2026-12-31; state `manual_ownership` (`manual_control_handover_ready`), `restoration_required=true` preserved, `unresolved_write=null`, `active_regulation=false`, ownership released, actual mode `3` / schedule `0/100/400` / timeout `0/0` unchanged, `release-manual-ownership` present but unavailable (`restoration_obligation_active`) |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Unchanged / not restarted** 2026-12-31; last verified 2026-12-30; gateway `73dc63c` snapshot with updated `config.py`; contract `ari-rtu-gateway/1` |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ram-first-local-20261228` / `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Unchanged from prior deployment (`f66170e`-compatible snapshot) | Tarball snapshot + per-revision venv; not changed in the 2026-12-30/2026-12-31 deployments | **Unchanged / not restarted** 2026-12-31; read-only acquisition; last verified 2026-12-30 |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv`-independent venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python`; `.pth` resolves to `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller`, clean editable repo) | Running PID `1000` unchanged; despite the snapshot-style venv name, it is an **editable install** from `/home/rene/ari-sofar-monitor`; no deployment manifest | **Verified live** 2026-12-31; not restarted during the 11fb23c controller update; shared repo remains `fd827cc` clean for future restarts |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-11fb23c/bin/python` | `11fb23c85acc83dc3d6bac366391d6f5f589a985` (tag `operator-interface-milestone-20261231-controller`) | Running PID `21141` verified 2026-12-31; snapshot runtime-file digest matches `11fb23c`; isolated from the shared editable repository; service reports `0.11.0`; previous shared-repo deployment `/home/rene/ari-sofar-monitor/.venv` at `fd827cc` and unit backup `.bak-pre-11fb23c` preserved; baseline `/home/rene/.local/state/ari-sofar-baselines/20261231T122359Z-pre-11fb23c-toshi` | **Verified live** 2026-12-31; state `monitoring` (`restored_and_stopped`), `restoration_required=false`, `unresolved_write=null`, `active_regulation=false`, ownership released, inverter Self-use mode `0` / schedule `0/0/0` / timeout `0/0` unchanged, `release-manual-ownership` present but unavailable (`not_in_manual_ownership`) |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `867` unchanged; editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Verified live** 2026-12-31; not restarted during the controller update; `/v1/status` advertises `0x1110/1 [0,3,4]`, `0x1187/6`, `0x1023/2`, `0x1105/5`, `0x1130/4` |

## Deployment mechanism differences

- **Omarchy/home:** tarball snapshot extracted under `/home/rene/Projects/...`
  with a per-revision venv under `/home/rene/.local/venvs/...`; services run
  from the snapshot/venv paths without an immutable deployment manifest.
- **Toshiba/Labor:** the RS-485 gateway and local acquisition owner remain
  editable installs from the clean `/home/rene/ari-sofar-monitor` repository
  via `.venv`/editable `.pth` at `fd827cc`; their code is untouched so future
  restarts keep that revision. The EMS controller is now isolated in a
  per-revision snapshot under `/home/rene/Projects/ari-sofar-ems-controller-11fb23c`
  and venv under `/home/rene/.local/venvs/ari-sofar-ems-11fb23c`; it does not
  import the mutable shared repository. The local acquisition venv path
  retains the historical `ari-sofar-local-acquisition-local-20261228` name but
  its editable `.pth` resolves `ari_sofar` to `/home/rene/ari-sofar-monitor/src`.
- **Workstation Viewer:** immutable snapshot deployment under
  `.ari-sofar-runtime/deployments/`, selected by `active.json`, validated and
  launched by `.ari-sofar-runtime/launcher.py`, which sets `PYTHONPATH` to the
  snapshot `src` only and never imports the mutable repository tree.

## Rollback availability

- **Workstation Viewer:** `./update-sofar-monitor.sh --rollback` restores the
  preserved `20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` (`27649a6`)
  semantic-message deployment. Earlier snapshots were pruned by the
  minimum-two deployment retention policy after this update; annotated
  milestone tags remain at `09f65fb`/`11fb23c`.
- **Omarchy/home EMS controller:** restore the unit from
  `ari-sofar-ems-controller.service.bak-pre-11fb23c` (or the baseline bundle),
  point it back to `/home/rene/Projects/ari-sofar-ems-controller-d676173` and
  `/home/rene/.local/venvs/ari-sofar-ems-d676173/bin/python`, then
  `systemctl --user daemon-reload` and restart only the EMS controller service.
  The old snapshot/venv are preserved and no state migration was introduced.
- **Toshiba/Labor EMS controller:** restore the unit from
  `ari-sofar-ems-controller.service.bak-pre-11fb23c` (or the baseline bundle),
  returning it to the shared editable repo at `fd827cc` and its `.venv`, then
  `systemctl --user daemon-reload` and restart only the EMS controller service.
  The shared repo at `fd827cc` and gateway/local-acquisition PIDs were never
  changed; the isolated `11fb23c` snapshot/venv remain available if needed.
  Restoration obligations, authorization files, ownership leases and inverter
  settings are preserved untouched by these rollback steps.

## Toshi authorization symmetry

The Labor autonomous authorization grant now contains five scopes:
`operating_mode` (`[0,3,4]`), `passive_schedule`, `feed_in_limit`,
`remote_power_block`, and `peak_shaving_thresholds`. The gateway config and
code expose the corresponding autonomous rules. See
[Passive/Peak Shaving control and reliability work](research/passive-peak-shaving-control-20261230.md).

## Verified deployment invariants

- Labor is on the verified 2026-12-31 Self-use monitoring baseline: inverter
  mode `0` Self-use, Passive schedule `0/0/0`, EMS controller `monitoring`
  (`restored_and_stopped`), `restoration_required=false`, ownership released,
  no active faults. Controller desired configuration remains Fixed Passive and
  performs no writes while `monitoring`; do not Start EMS unless intentionally
  re-entering autonomous Passive regulation.
- Toshi has no running Viewer; the Workstation Viewer at `fd7b82f` proxies the
  Toshi gateway, snapshot API and controller through separate Labor tunnels.
- Workstation Viewer is running immutable snapshot
  `20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` (`fd7b82f`) with the
  semantic-message deployment
  `20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` (`27649a6`) preserved
  for rollback. The corrected lifecycle update:
  confirmed no active manual session, unresolved physical write or restoration
  obligation through live authoritative control status before stopping;
  successfully migrated from the legacy `27649a6` application metadata that
  lacked database schema/identity fields via verified active-manifest fallback;
  verified the Viewer was stopped and ownership released before final
  quiescent schema-v9 validation; activated the new deployment; and exposed the
  actual initialized `database_schema_version=9` and matching
  `database_identity` through `/api/v1/application`. Both configured
  installations (`inverter_home`, `inverter_lab`) resumed fresh online
  telemetry after startup. The hardening removes a plausible SQLite WAL/SHM
  crash trigger, not a conclusively proven root cause; SQLite journal/retention
  settings, storage architecture, inverter control logic, controllers,
  gateways and inverters were unchanged. Crash evidence
  `/var/crash/_usr_bin_python3.14.1000.crash` and annotated milestone tags
  preserve `09f65fb` (Viewer) and `11fb23c` (controller); the complete
  operator-interface milestone record and remaining physical acceptance
  requirements are in
  [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md).
  The older Labor baseline tags and exact rollback procedure are in
  [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
- Home now runs the `11fb23c` isolated controller snapshot while preserving
  its outstanding `manual_ownership` restoration obligation
  (`restoration_required=true`, original snapshot digest unchanged) and actual
  mode `3` / schedule `0/100/400` settings; `release-manual-ownership` remains
  unavailable while that obligation is active. The `d676173` snapshot/venv,
  `73dc63c` gateway snapshot and local-acquisition snapshot remain preserved.
- Save-to-EMS per-device capability/authorization and device-isolation checks
  are active in the Viewer for both `inverter_home` and `inverter_lab`; the
  read-only preview reports ARI eligible with matching stored profile and
  Labor capability/controller authorization ready but currently ineligible
  only because its verified settings are Self-use mode `0` rather than Fixed
  Passive mode `3`. No profile, inverter setting, EMS activation or
  restoration action was changed during deployment.
