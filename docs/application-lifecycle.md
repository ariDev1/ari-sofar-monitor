# Application lifecycle management

Operational reference for every ARI SOFAR Monitor workstation (ARI, Labor and
future installations). All commands run from the repository root and delegate
to the single lifecycle manager in `src/ari_sofar/lifecycle.py`; operators do
not need `kill`, `pgrep`, manual Python processes or routine `systemctl`
commands.

## Commands

| Command | Effect |
|---|---|
| `./install-sofar-monitor.sh` | Fresh/install helper: creates `.venv`/dependencies when needed, initializes missing private config files from sanitized examples without overwriting existing files, validates dependencies/config, and optionally sets up Viewer-only SSH tunnel units (`--viewer-only`, `--ssh-host`, ...). |
| `./start-sofar-monitor.sh` | Validate dependencies, configuration, credentials and active transport requirements first, then start the viewer/acquisition service (systemd user service when available, otherwise a verified standalone process). Missing private config files (including a configured `config.ems.toml`) are initialized from examples only when absent; existing files are never overwritten. If already running, report the existing PID and viewer URL without reinstalling, starting a duplicate or failing. |
| `./stop-sofar-monitor.sh` | Gracefully stop the actual local application instance, verify local acquisition ownership was released and confirm shutdown. |
| `./restart-sofar-monitor.sh` | Safely stop then start; refuses to interrupt active or unresolved physical control sessions. |
| `./status-sofar-monitor.sh` | Concise operational overview (`--json` for machine-readable status). |
| `./update-sofar-monitor.sh` | Safely fetch, validate, prepare, activate and verify the configured branch. Supports `--branch NAME`, `--install`, `--rollback`, `--no-fetch`. |

`./update-sofar-monitor.sh --install` (or `./install-sofar-monitor.sh`) is the
explicit dependency/runtime installation step for a workstation whose `.venv`
is missing or whose configuration examples are absent. It also initializes
missing configuration files safely and validates them. Routine `start` never
installs packages; if the runtime is missing or a required module/configuration
is invalid it exits before starting with actionable remediation instead.

Configuration paths support portable user-relative syntax (`~`, `$HOME`,
`${HOME}`) and relative paths beside the configuration file, so copied
configurations no longer require machine-specific absolute home paths.
Startup preflight validates the main TOML, optional EMS/controller config,
owner-only active transport/controller token files, TLS CA files and required
Python dependencies (for example SOLARMAN `pysolarmanv5` or native RTU
`pyserial`) before starting systemd or a standalone process. The
`provision-token` and `setup-tunnel` lifecycle subcommands support secure
Viewer-only token provisioning and authenticated loopback SSH tunnel units;
see [installation and migration](installation.md).

## Configuration

Private `config.toml` remains workstation-local and ignored by Git. Optional
lifecycle settings live in a `[service]` table:

```toml
[service]
host = "127.0.0.1"
port = 8788
auto_start = false
# ems_config = "config.ems.toml"
# branch = "research/external-energy-management"
# tunnel_unit = "ari-sofar-tunnel.service"
```

- Manual viewer startup is the default for new installations (`auto_start =
  false`, and a newly generated systemd user unit is left disabled).
- Automatic viewer startup is opt-in (`auto_start = true`). Change the value
  and run `./restart-sofar-monitor.sh` (or `./update-sofar-monitor.sh`) to
  reconcile the systemd user unit. Existing enabled legacy units without an
  explicit `auto_start` setting keep their enabled state until the owner
  changes configuration; a backup of a migrated legacy unit is kept under
  `.ari-sofar-runtime/backups/`.
- Dedicated communication gateways and required tunnels (for example
  `ari-sofar-tunnel.service`) are independent services. Lifecycle commands
  never stop or reconfigure them; the generated viewer unit keeps a
  `Wants`/`After` relationship only when the tunnel unit already exists.
- Configured devices use the existing multi-device, SOLARMAN v5, local RS485
  and remote RS485 configuration; no central server or container is required.

No command prints command tokens, gateway tokens, Basic-auth passwords or
credential file contents. `ARI_SOFAR_WEB_TOKEN` may be supplied in the
environment when the viewer requires authentication; it is used only for
local lifecycle health/shutdown checks and is never displayed.

## Startup, shutdown and safety

- Starting an already-running application reports its PID and URL only.
- `stop` identifies the real local owner (systemd unit or verified standalone
  `ari_sofar` process matching this repository/config), never unrelated
  processes or remote gateways.
- Before ordinary shutdown, restart or update, active live physical control
  sessions and unresolved physical restoration requirements are checked from
  both the running service API and the persisted control audit/recovery
  snapshots. If restoration is outstanding, shutdown/restart/update is refused
  and the process is left untouched. Use the existing viewer/CLI restoration
  and reconciliation workflow first.
- Shutdown sends a graceful termination (systemd stop or SIGTERM), waits for
  workers/network connections to stop and verifies all local channel ownership
  locks are released. The application's shutdown hook first marks the runtime
  stopping, closes the acquisition gate so no new acquisition cycle/block
  starts, stops retention/background tasks, and explicitly closes active
  Measurement and System Log WebSockets with a Going-Away close frame before
  aiohttp waits on request handlers. Cleanup then awaits any bounded in-flight
  acquisition operation, releases ownership, records application/worker stop
  events, flushes pending System Log records and closes stores. The aiohttp
  fallback shutdown timeout is 10 s; systemd `TimeoutStopSec=30` is preserved
  and the lifecycle wrapper allows a 40 s default stop timeout (systemd
  timeout plus 10 s margin) so it cannot time out before systemd reports the
  real stop result.
- Starting after a failed/crashed physical session with unresolved restoration
  is also refused.

## Version-consistent deployments

`start` creates/reuses an immutable deployment snapshot under
`.ari-sofar-runtime/deployments/` (ignored by Git) containing the backend
package, frontend assets, registers and `release.json` manifest. The service
executes the backend from that snapshot (`PYTHONPATH=<snapshot>/src`) and
serves the frontend from the same snapshot. Updating/pulling files in the Git
working tree therefore cannot mix a new frontend with an old backend while the
application is running.

The running revision is recorded only in the immutable manifest and is returned
by `/api/v1/application` and displayed in Technical / Diagnostics. It is kept
distinct from the **local repository revision** and the **last-fetched upstream
revision**; the working tree revision is never presented as the running one.

## Safe update procedure

`./update-sofar-monitor.sh`:

1. Verifies the checked-out branch (and optional configured branch).
2. Refuses tracked/untracked local modifications that conflict; never runs
   `git reset`, `git checkout --`, or overwrites private files.
3. Checks active control sessions and unresolved restoration requirements.
4. Fetches `origin`, verifies fast-forward ancestry, and prepares an exact
   `git archive` snapshot of the target revision under a staging directory.
5. Validates the prepared snapshot (Python compilation, package/frontend
   presence, database schema compatibility) while the running version is
   untouched.
6. Installs dependencies only when the target dependency specification hash
   differs from the installed marker.
7. Stops the running application if needed, atomically activates the prepared
   snapshot, starts it, verifies the running deployment ID/revision and checks
   configured acquisition workers/devices.
8. Preserves the previous deployment snapshot and pointer. On startup failure
   the previous deployment is restarted/restored automatically when compatible
   with the current database schema; otherwise the previous build remains
   preserved and the failure reports that rollback is schema-incompatible.
9. If the application was stopped before update, it is temporarily started only
   for verification and then left stopped.
10. Fast-forwards the repository working tree to the verified revision.

Private configuration, credentials/token files, device-specific authorization
templates (normally under `~/.config/ari-sofar-monitor/`), databases,
recovery snapshots (`control-recovery-snapshots/`) and runtime state are never
included in deployment snapshots or overwritten by updates.

`./update-sofar-monitor.sh --rollback` activates the preserved previous
deployment when it is compatible with the current database schema, using the
same controlled stop/start verification and preserving the stopped/running
state.

## Status overview

`./status-sofar-monitor.sh` reports: running/stopped, PID and runtime, running
version and commit, viewer URL, automatic startup enabled/disabled, configured
inverter installations, per-inverter acquisition state, active communication
interfaces, gateway/tunnel availability, active physical sessions and
outstanding restoration requirements. It also shows running, local repository
and last-fetched upstream revisions separately.

## Tests

Focused synthetic coverage lives in `tests/test_lifecycle.py` and uses
temporary Git repositories, a fake `systemctl`, synthetic health/control
responses and synthetic child processes (no hardware, production config,
databases or services).
