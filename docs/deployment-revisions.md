# ARI deployed component revisions

Status: **verified deployment record for the Workstation Viewer, Omarchy/home
components and Toshiba/Labor components**, updated 2026-12-30 UTC on branch
`feature/autonomous-ems-controller`. This is an operational record; no
credentials, tokens, private device addresses, backup contents or hardware
serial details are included.

This record supersedes the 2026-12-28 inspection table for current-state
reporting; earlier deployments and verification notes remain in Git history.

## Current deployed state (2026-12-30)

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Deployment / process identity | Verification status |
|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20261230T220045Z-fd827cc234ec-debab7276898-2d7702` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller`, clean) | `deployment_id=20261230T220045Z-fd827cc234ec-debab7276898-2d7702`; running PID `222328`; listens `127.0.0.1:8788`; previous deployment `20261230T125011Z-c4e7856e1162-8ad237b69d30-a9f76e` preserved | **Verified live** through `/api/v1/application`, launcher environment and active manifest; immutable snapshot deployment |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ems-controller-d676173` / `/home/rene/.local/venvs/ari-sofar-ems-d676173/bin/python` | `d67617308e0bf46bdd76ffdcc44c7bc52bba7306` (snapshot `ari-sofar-ems-d676173`) | Tarball snapshot + per-revision venv; no immutable deployment manifest | **Verified live** at the `d676173` deployment; includes bounded read-only retry (`client.py`, `snapshot_client.py`, `execution.py`) |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Verified live**; gateway `73dc63c` snapshot with updated `config.py`; contract `ari-rtu-gateway/1` |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | `/home/rene/Projects/ari-sofar-ram-first-local-20261228` / `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Unchanged from prior deployment (`f66170e`-compatible snapshot) | Tarball snapshot + per-revision venv; not changed in the 2026-12-30 deployments | **Unchanged**; read-only acquisition |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv`-independent venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python`; `.pth` resolves to `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller`, clean editable repo) | Running PID `139704`; despite the snapshot-style venv name, it is an **editable install** from `/home/rene/ari-sofar-monitor`; no deployment manifest | **Verified live**; device-refused `0x9000/4` handled as stable degraded limitation with 60 s cooldown |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/python` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `139816`; editable repo deployment; no deployment manifest; authorization grant extended to five scopes | **Verified live**; state `monitoring`, communication stable `degraded`, `consecutive_failures=0`, `write_count_boot=9`, start blocked by BMS preflight |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `140561` (restarted on `fd827cc`); editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Verified live**; `/v1/status` advertises `0x1110/1 [0,3,4]`, `0x1187/6`, `0x1023/2`, `0x1105/5`, `0x1130/4` |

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

- Labor remains in `monitoring` with `authorization.valid=true`, no blockers,
  `restoration_required=false`, `unresolved_write=null`, `write_count_boot=9`
  and stable `communication.state=degraded`; start is blocked by the
  device-refused BMS preflight until the inverter BMS reply is restored.
- Home remains on the verified `d676173` controller snapshot and `73dc63c`
  gateway snapshot; no Omarchy/home service or configuration was changed by
  the 2026-12-30 Viewer/Toshi deployment.
- Workstation Viewer is running snapshot revision `fd827cc` with the previous
  `c4e7856` deployment preserved for rollback.
