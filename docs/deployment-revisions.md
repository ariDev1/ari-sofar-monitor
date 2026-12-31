# ARI deployed component revisions

Status: **verified deployment record for the Workstation Viewer, Omarchy/home
components and Toshiba/Labor components**, updated 2026-12-31 UTC on branch
`feature/operator-interface-simplification`. The Viewer and both isolated EMS
controllers now run revision `058fa806c0d1eaf95fc93f50116eb800be44152c`
(device-specific control applicability/evidence reconciliation and guarded EMS
action exposure). The prior Viewer deployment
`20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` (`fd7b82f`) and both prior
controller snapshots/venvs `11fb23c85acc83dc3d6bac366391d6f5f589a985`
(`11fb23c`) are preserved as rollback targets. Annotated milestone tags
`operator-interface-milestone-20261231-viewer` (`09f65fb`) and
`operator-interface-milestone-20261231-controller` (`11fb23c`) remain unchanged;
see [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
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
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `058fa806c0d1eaf95fc93f50116eb800be44152c` (`feature/operator-interface-simplification`, clean, pushed; device-specific applicability/evidence reconciliation and guarded EMS action exposure) | `deployment_id=20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6`; listens `127.0.0.1:8788`; previous deployment `20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` (`fd7b82f`) preserved for rollback; deployment `20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` (`27649a6`) pruned by two-deployment retention | **Verified live** through `/api/v1/application` (`running_revision=058fa80`, `database_schema_version=9`, matching `database_identity`), hardened lifecycle update with live control-state gate and post-stop quiescent schema validation, and fresh telemetry from both installations (`inverter_home`, `inverter_lab` `successful_acquisition`); no register writes or settings changes |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-058fa80/bin/python` | `058fa806c0d1eaf95fc93f50116eb800be44152c` (snapshot `ari-sofar-ems-controller-058fa80`; rollback snapshot `11fb23c` preserved) | Tarball snapshot + per-revision venv; active PID `2638138` verified 2026-12-31; snapshot runtime-file hash matches `058fa80`; service reports `0.11.0`; unit backup `.bak-pre-058fa80` (pointing to `11fb23c`) preserved; `11fb23c` snapshot/venv and earlier baseline bundles preserved | **Verified live** 2026-12-31 after controller-only restart; pre-deployment state `monitoring`, no active regulation/session/ownership/restoration/unresolved write; post-deployment remains `monitoring`, actual mode `3` / schedule `0/0/0` / timeout `0/0`, desired `3/0/100/400` unchanged, `write_count_boot=14`, config/desired/original-snapshot/authorization file hashes unchanged; gateway and local-acquisition services left untouched |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Unchanged / not restarted** 2026-12-31; last verified 2026-12-30; gateway `73dc63c` snapshot with updated `config.py`; contract `ari-rtu-gateway/1` |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ram-first-local-20261228` / `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Unchanged from prior deployment (`f66170e`-compatible snapshot) | Tarball snapshot + per-revision venv; not changed in the 2026-12-30/2026-12-31 deployments | **Unchanged / not restarted** 2026-12-31; read-only acquisition; last verified 2026-12-30 |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv`-independent venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python`; `.pth` resolves to `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller`, clean editable repo) | Running PID `1000` unchanged; despite the snapshot-style venv name, it is an **editable install** from `/home/rene/ari-sofar-monitor`; no deployment manifest | **Verified live** 2026-12-31; not restarted during the 11fb23c controller update; shared repo remains `fd827cc` clean for future restarts |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-058fa80/bin/python` | `058fa806c0d1eaf95fc93f50116eb800be44152c` (rollback snapshot `11fb23c` preserved) | Running PID `52618` verified 2026-12-31; snapshot runtime-file hash matches `058fa80`; isolated from the shared editable repository; service reports `0.11.0`; unit backup `.bak-pre-058fa80` (pointing to `11fb23c`) preserved; `11fb23c` snapshot/venv preserved | **Verified live** 2026-12-31 after controller-only restart; state `monitoring` (`restored_and_stopped`), `restoration_required=false`, `restoration_verified=true`, `unresolved_write=null`, `active_regulation=false`, ownership released, inverter Self-use mode `0` / schedule `0/0/0` / timeout `0/0` unchanged, `write_count_boot=14`, config/original-snapshot/authorization file hashes unchanged; gateway and local-acquisition services left untouched |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `867` unchanged; editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Verified live** 2026-12-31; not restarted during the controller update; `/v1/status` advertises `0x1110/1 [0,3,4]`, `0x1187/6`, `0x1023/2`, `0x1105/5`, `0x1130/4` |

## Deployment mechanism differences

- **Omarchy/home:** tarball snapshot extracted under `/home/rene/Projects/...`
  with a per-revision venv under `/home/rene/.local/venvs/...`; services run
  from the snapshot/venv paths without an immutable deployment manifest.
- **Toshiba/Labor:** the RS-485 gateway and local acquisition owner remain
  editable installs from the clean `/home/rene/ari-sofar-monitor` repository
  via `.venv`/editable `.pth` at `fd827cc`; their code is untouched so future
  restarts keep that revision. The EMS controller is now isolated in a
  per-revision snapshot under `/home/rene/Projects/ari-sofar-ems-controller-058fa80`
  and venv under `/home/rene/.local/venvs/ari-sofar-ems-058fa80`; it does not
  import the mutable shared repository. The previous isolated
  `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` snapshot and venv remain
  preserved for rollback. The local acquisition venv path
  retains the historical `ari-sofar-local-acquisition-local-20261228` name but
  its editable `.pth` resolves `ari_sofar` to `/home/rene/ari-sofar-monitor/src`.
- **Workstation Viewer:** immutable snapshot deployment under
  `.ari-sofar-runtime/deployments/`, selected by `active.json`, validated and
  launched by `.ari-sofar-runtime/launcher.py`, which sets `PYTHONPATH` to the
  snapshot `src` only and never imports the mutable repository tree.

## Rollback availability

- **Workstation Viewer:** `./update-sofar-monitor.sh --rollback` restores the
  preserved `20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` (`fd7b82f`)
  deployment. The `27649a6` deployment was pruned by the minimum-two deployment
  retention policy after this update; annotated milestone tags remain at
  `09f65fb`/`11fb23c`.
- **Omarchy/home EMS controller:** restore
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` from
  `ari-sofar-ems-controller.service.bak-pre-058fa80` (which points to
  `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` and
  `/home/rene/.local/venvs/ari-sofar-ems-11fb23c/bin/python`), then
  `systemctl --user daemon-reload` and restart only the EMS controller service.
  The `11fb23c` snapshot/venv are preserved and no state migration was introduced.
- **Toshiba/Labor EMS controller:** restore its unit from
  `ari-sofar-ems-controller.service.bak-pre-058fa80` (same `11fb23c` snapshot/venv
  paths), then `systemctl --user daemon-reload` and restart only the EMS
  controller service. The shared repo at `fd827cc`, gateway, local acquisition
  and gateway/local-acquisition PIDs were never changed; the isolated `11fb23c`
  snapshot/venv remain available if needed. For the older pre-11fb23c rollback
  targets, `.bak-pre-11fb23c` and the recorded baseline bundles remain preserved.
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
- Toshi has no running Viewer; the Workstation Viewer at `058fa80` proxies the
  Toshi gateway, snapshot API and controller through separate Labor tunnels.
- Workstation Viewer is running immutable snapshot
  `20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6` (`058fa80`) with the
  `fd7b82f` deployment preserved for rollback; both installations resumed
  fresh telemetry (`successful_acquisition`) and `/api/v1/application` reports
  schema `9` with the matching database identity. The hardened lifecycle update
  confirmed no active manual session, unresolved physical write or restoration
  obligation through live authoritative control status before stopping,
  validated schema compatibility while the Viewer was running and again after
  verified quiescent stop, activated the new deployment, and verified fresh
  online telemetry for `inverter_home` and `inverter_lab`. No register write,
  settings change, gateway/acquisition change or service restart occurred
  beyond the Viewer lifecycle update and the two controller-only restarts.
  Annotated milestone tags `operator-interface-milestone-20261231-viewer`
  (`09f65fb`) and `operator-interface-milestone-20261231-controller` (`11fb23c`)
  remain preserved; historical milestone and Labor baseline records remain
  available in [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
  and [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
- Home and Toshi EMS controllers now run the `058fa80` isolated snapshot/venv
  after the operator returned ARI to Local control: both were verified
  `monitoring` with no active regulation, ownership, manual session, unresolved
  write or restoration obligation before restart; after restart both remain
  `monitoring` with unchanged actual settings, desired profile and
  `write_count_boot=14`. Stored profiles/state/config/authorization hashes were
  unchanged; the `11fb23c` snapshots/venvs, `.bak-pre-058fa80` unit backups and
  earlier `d676173`/`73dc63c`/local-acquisition rollback snapshots remain
  preserved. Gateway and local-acquisition services were not restarted or
  modified.
- Post-deployment Viewer capability checks confirm recovered ARI Passive
  power-factor (`applicable`, physically verified), qualified experimental ARI
  Passive feed-in (`applicable`, electrical effectiveness unverified, effective
  bound `0..500 W` displayed), corrected Labor Self-use capability without ARI
  inheritance, unsupported/blocked extended Passive classification, blocked
  Unbalanced Support, and corrected authorization-setup mode context. The
  Viewer serves the `058fa80` `ems-controller.js` including the guarded EMS
  functions interface; no experimental command was executed.
- Save-to-EMS per-device capability/authorization and device-isolation checks
  are active in the Viewer for both `inverter_home` and `inverter_lab`; the
  read-only preview reports ARI eligible with matching stored profile and
  Labor capability/controller authorization ready but currently ineligible
  only because its verified settings are Self-use mode `0` rather than Fixed
  Passive mode `3`. No profile, inverter setting, EMS activation or
  restoration action was changed during deployment.
