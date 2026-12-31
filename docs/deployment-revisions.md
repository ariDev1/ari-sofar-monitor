# ARI deployed component revisions

Status: **verified deployment record for the Workstation Viewer, Omarchy/home
components and Toshiba/Labor components**, updated 2026-12-31 UTC on branch
`feature/autonomous-ems-controller`. The Labor operational baseline is recorded
in [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md);
Omarchy/home rows below remain the last verified 2026-12-30 state and were not
re-inspected for the Labor baseline. This is an operational record; no
credentials, tokens, private device addresses, backup contents or hardware
serial details are included.

This record supersedes the 2026-12-28 inspection table for current-state
reporting; earlier deployments and verification notes remain in Git history.

## Current deployed state (Labor verified 2026-12-31; Omarchy/home last verified 2026-12-30)

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Deployment / process identity | Verification status |
|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20261231T080614Z-13073f156578-fb956ee768f4-5366d1` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `13073f156578abc08b29de429d54793200909484` (`feature/autonomous-ems-controller`, clean) | `deployment_id=20261231T080614Z-13073f156578-fb956ee768f4-5366d1`; running PID `617897`; listens `127.0.0.1:8788`; previous deployment `20261230T111646Z-c4e7856e1162-8ad237b69d30-2ee53a` preserved | **Verified live** through `/api/v1/application`, launcher environment and active manifest; annotated baseline tag `labor-baseline-20261231-workstation` |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ems-controller-d676173` / `/home/rene/.local/venvs/ari-sofar-ems-d676173/bin/python` | `d67617308e0bf46bdd76ffdcc44c7bc52bba7306` (snapshot `ari-sofar-ems-d676173`) | Tarball snapshot + per-revision venv; no immutable deployment manifest | **Last verified 2026-12-30**; includes bounded read-only retry (`client.py`, `snapshot_client.py`, `execution.py`); not re-inspected 2026-12-31 |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Last verified 2026-12-30**; gateway `73dc63c` snapshot with updated `config.py`; contract `ari-rtu-gateway/1`; not re-inspected 2026-12-31 |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ram-first-local-20261228` / `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Unchanged from prior deployment (`f66170e`-compatible snapshot) | Tarball snapshot + per-revision venv; not changed in the 2026-12-30 deployments | **Last verified 2026-12-30**; read-only acquisition; not re-inspected 2026-12-31 |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv`-independent venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python`; `.pth` resolves to `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller`, clean editable repo) | Running PID `1000`; despite the snapshot-style venv name, it is an **editable install** from `/home/rene/ari-sofar-monitor`; no deployment manifest | **Verified live** 2026-12-31; annotated baseline tag `labor-baseline-20261231-toshi` |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/python` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `1064`; editable repo deployment; no deployment manifest; authorization grant contains five scopes | **Verified live** 2026-12-31; state `monitoring`, reason `restored_and_stopped`, `restoration_required=false`, ownership released, inverter Self-use mode `0` with schedule `0/0/0`, no active faults |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `867`; editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Verified live** 2026-12-31; `/v1/status` advertises `0x1110/1 [0,3,4]`, `0x1187/6`, `0x1023/2`, `0x1105/5`, `0x1130/4` |

## Deployment mechanism differences

- **Omarchy/home:** tarball snapshot extracted under `/home/rene/Projects/...`
  with a per-revision venv under `/home/rene/.local/venvs/...`; services run
  from the snapshot/venv paths without an immutable deployment manifest.
- **Toshiba/Labor:** editable installs from the clean
  `/home/rene/ari-sofar-monitor` repository via `.venv`/editable `.pth`; code
  changes take effect on service restart without a separate snapshot copy.
  The local acquisition venv path retains the historical
  `ari-sofar-local-acquisition-local-20261228` name but its editable `.pth`
  resolves `ari_sofar` to `/home/rene/ari-sofar-monitor/src`.
- **Workstation Viewer:** immutable snapshot deployment under
  `.ari-sofar-runtime/deployments/`, selected by `active.json`, validated and
  launched by `.ari-sofar-runtime/launcher.py`, which sets `PYTHONPATH` to the
  snapshot `src` only and never imports the mutable repository tree.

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
- Toshi has no running Viewer; the Workstation Viewer at `13073f1` proxies the
  Toshi gateway, snapshot API and controller through separate Labor tunnels.
- Workstation Viewer is running immutable snapshot
  `20261231T080614Z-13073f156578-fb956ee768f4-5366d1` (`13073f1`) with the
  previous `20261230T111646Z-c4e7856e1162-8ad237b69d30-2ee53a` deployment
  preserved for rollback; the verified baseline tags and exact rollback
  procedure are in [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
- Home remains on the last verified 2026-12-30 `d676173` controller snapshot,
  `73dc63c` gateway snapshot and unchanged local-acquisition snapshot; Omarchy
  was not re-inspected or changed for the 2026-12-31 Labor baseline.
