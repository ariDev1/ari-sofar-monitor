# Phase 4A — EMS Controller Viewer integration

Status: implementation and focused synthetic validation only, 2026-12-24,
branch `feature/autonomous-ems-controller`. No production deployment, gateway
change, inverter command or automatic correction is included.

## Viewer panel

The existing Viewer now has a compact **EMS Controller** utility button and
panel (`web/frontend/js/ems-controller.js`, `css/ems-controller.css`,
`index.html`). Styling uses only the shared theme tokens so Dark, Light and
Instrument themes remain consistent. It communicates only with the monitor
backend proxy; the browser never talks directly to Omarchy or the controller.

The panel displays:

* controller online/offline and service status;
* shadow/active operating state (shadow-only, no write capability);
* local acquisition source, sequence/outcome/freshness/ownership and stale or
  unusable blocks;
* current versus desired mode, Gdes, Blo, Bup, timeout and action with explicit
  DIFFERS highlighting;
* battery power, SOC, temperature, voltage/current/SOH;
* BMS protection words, raw alarm words with unresolved-meaning warning,
  battery limits and controller communication status;
* last successful verification timestamp;
* recent controller events;
* desired Fixed Passive reference editor with validation and saved readback.

There is no inverter command, apply/restore or generic register write control
in this panel.

## Authenticated Viewer communication

Add a dedicated SSH tunnel on the workstation forwarding local loopback port
`18090` to Omarchy `127.0.0.1:18090` (see
`docs/ari-sofar-controller-tunnel.service.example`). Controller status/events/
configuration reads use the existing owner-only status token; configuration
edits use a **separate owner-only configuration token file** configured in
both the controller (`api.configuration_token_file`) and monitor
(`[ems_controller].config_token_file`).

Monitor configuration:

```toml
[ems_controller]
enabled = true
address = "127.0.0.1"
port = 18090
status_token_file = "/home/rene1/.config/ari-sofar-monitor/controller-api.token"
config_token_file = "/home/rene1/.config/ari-sofar-monitor/controller-config.token"
use_tls = false
network_timeout_s = 4.0
```

Viewer backend routes (same-origin, existing local security middleware):

* `GET /api/v1/ems-controller/status?limit=20` — proxy status + recent events,
  always returns explicit offline/disabled state on failure;
* `GET /api/v1/ems-controller/events?limit=50`;
* `GET /api/v1/ems-controller/configuration`;
* `PUT /api/v1/ems-controller/configuration` — bounded JSON, validated against
  the Fixed Passive reviewed bounds, forwarded to the controller with the
  separate configuration token and returning persisted readback.

## Persistent desired reference values

Controller endpoint `GET/PUT /v1/configuration` requires the status token for
reads and the separate configuration token for writes. Editable fields are
`gdes_w` (`-500..400`), `blo_w` (`-200..400`), `bup_w` (`0..400`), integers
with `blo_w <= bup_w`; `mode=3`, `timeout_s=0`, `timeout_action=0` are fixed
by the Fixed Passive profile. Valid writes are persisted atomically owner-only
in `desired.json` under the controller state directory and immediately become
the shadow comparison reference. Every write returns configuration readback
with verification/ digest/timestamp and recomputed differences; controller
restart reloads the persisted reference. **No inverter write, correction or
command capability exists.** Invalid fields/bounds/order are rejected without
changing persisted values.

## Manual Inverter Control compatibility limitation

The existing manual Inverter Control workspace is preserved separately and
unchanged. Because ARI's active monitor interface is now `shared_snapshot`,
the manual physical-control transport capability reports unavailable
(`no_active_control_transport`; requires an active verified `remote_rtu` write
transport). Operators must not run manual physical control while the local
acquisition owner holds the gateway channel: restore/select the direct
`remote_rs485` rollback configuration, stop local acquisition first, and use
the existing authorization/preflight/readback/audit workflow. Manual/autonomous
handover through the ownership lease and gateway reservation remains a future
phase; Phase 4A adds no physical command path.

## Focused tests

`tests/test_ems_controller_viewer.py` verifies separate configuration
authentication, validation/readback, atomic persistent storage and restart
reload, no gateway access/writes on configuration changes, Viewer proxy
online/offline/disabled behavior, HTTP proxy routes, frontend static contract
and theme-token CSS, and the manual-control transport limitation with
`shared_snapshot`.
