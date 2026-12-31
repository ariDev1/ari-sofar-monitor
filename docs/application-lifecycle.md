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

- Main configuration keys and `[service]` keys are validated strictly: unknown
  keys (for example a `retention_hour` typo) and wrong types are rejected
  before start/activation instead of being silently ignored. Existing documented
  keys and device tables remain accepted.
- Manual viewer startup is the default for new installations (`auto_start =
  false`, and a newly generated systemd user unit is left disabled).
- Automatic viewer startup is opt-in (`auto_start = true`). Change the value
  and run `./restart-sofar-monitor.sh` (or `./update-sofar-monitor.sh`) to
  reconcile the systemd user unit. Existing enabled legacy units without an
  explicit `auto_start` setting keep their enabled state until the owner
  changes configuration; a backup of a migrated legacy unit is kept under
  `.ari-sofar-runtime/backups/`.
- Dedicated communication gateways and required tunnels (for example
  `ari-sofar-snapshot-tunnel.service`, `ari-sofar-controller-tunnel.service`
  or the configured `tunnel_unit`) are independent services. Lifecycle commands
  never stop or reconfigure them; the generated viewer unit automatically adds
  `Wants`/`After` ordering for existing configured snapshot/controller tunnel
  units (not only the generic gateway tunnel). Status reports tunnel-unit
  hardening drift and enabled unmanaged extra `ari-sofar-*` units.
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
package, frontend assets, registers, `requirements.lock` and `release.json`
manifest. A stable state-owned launcher (`.ari-sofar-runtime/launcher.py`, mode
`0700`, hash-bound in the manifest) resolves and validates the active snapshot
and executes the backend from that snapshot with `PYTHONPATH=<snapshot>/src`
only (no mutable root fallback or inherited `PYTHONPATH`). The frontend is
served from the same snapshot. A dirty or corrupt Git working tree therefore
cannot affect startup or restart of an already verified active deployment; the
existing snapshot is reused instead of resnapshotting the dirty tree.

Dependency environments are per-deployment/transactional: when target version,
packaging or dependency pins change, a staged virtual environment is prepared
and validated with the exact pinned lock and recorded Python/freeze/distribution
versions before activation. A failed update removes its staging environment and
leaves the previous working/rollback environment untouched. Snapshots are pruned
after successful verified activation while retaining the active and previous
verified deployments (configurable with `ARI_SOFAR_DEPLOYMENT_RETENTION`,
minimum 2), and unreferenced failed staging/archive directories are cleaned.

The running revision is recorded only in the immutable manifest and is returned
by `/api/v1/application`. The Viewer header displays the version followed by the
seven-character running deployment revision (for example `v0.11.0 · f5b61a0`)
with the full commit hash on hover, and Technical / Diagnostics shows the
running revision detail. It is kept distinct from the **local repository
revision** and the **last-fetched upstream revision**; the working tree revision
is never presented as the running one and no GitHub request is made.
`/api/v1/compatibility` and lifecycle status expose the machine-readable
cross-host compatibility matrix, component contract/minimum versions and
explicitly approved mixed-revision exceptions. Snapshot, EMS controller proxy
and gateway clients validate received service versions/contracts and reject
unsupported combinations.

## Safe update procedure

`./update-sofar-monitor.sh`:

1. Verifies the checked-out branch (and optional configured branch).
2. Refuses tracked/untracked local modifications that conflict; never runs
   `git reset`, `git checkout --`, or overwrites private files.
3. While the Viewer is running, checks active control sessions, authorization
   and unresolved restoration requirements through the Viewer's authoritative
   live control API only; the deployment lifecycle does not independently open
   the live control-audit database. If live control safety cannot be
   established, update/restart/rollback fails closed without stopping the
   Viewer.
4. Fetches `origin`, verifies fast-forward ancestry, and prepares an exact
   `git archive` snapshot of the target revision under a staging directory.
5. Validates the prepared snapshot (Python compilation, package/frontend
   presence, strict configuration and fail-closed database schema compatibility).
   While the Viewer is running, schema compatibility is checked against
   authoritative `/api/v1/application` metadata: the running deployment
   identity, source fingerprint, revision and version must match the active
   manifest, and the reported initialized `database_schema_version` and
   `database_identity` must match the configured database. The lifecycle does
   **not** open the live measurement database independently. Legacy managed
   Viewers that do not yet expose database schema/identity metadata are
   supported only through verified active-manifest identity/schema fallback;
   missing, partial or mismatched metadata fails closed without stopping the
   Viewer. If the service is already stopped, the database is verified
   quiescent before a read-only schema check.
6. Prepares a transactional per-deployment Python environment when the target
   dependency specification (including project version and packaging metadata)
   or lock differs, validating exact pinned dependency versions and the Python
   requirement before activation. A failed preparation leaves the prior
   environment and rollback target untouched.
7. Stops the running application if needed, **verifies it is stopped and no
   local acquisition ownership remains**, then performs the final read-only
   database schema compatibility check while the database is quiescent. Only
   after that check passes does it atomically activate the prepared snapshot,
   start it through the immutable launcher, verify the running deployment
   ID/revision, require fresh expected acquisition devices to be online (or
   explicit degraded readiness override), and prune old snapshots while
   preserving active/previous rollback targets. If the post-stop schema check
   fails, the active deployment pointer is preserved and the previous working
   deployment is restarted when schema-compatible and safe; otherwise the
   service remains stopped and the failure is reported.
8. Preserves the previous deployment snapshot and pointer. On startup failure
   the previous deployment is restarted/restored automatically when compatible
   with the current database schema; otherwise the previous build remains
   preserved and the failure reports that rollback is schema-incompatible.
9. If the application was stopped before update, it is temporarily started only
   for verification and then left stopped.
10. Fast-forwards the repository working tree to the verified revision.

### Database lifecycle hardening note

The hardening above removes a **plausible trigger** for the SQLite WAL/SHM
`SIGBUS` observed during one deployment pre-check: an independent lifecycle
read-only connection to the live measurement database while the Viewer was
writing WAL. It is **not a conclusively proven root cause** of that crash; the
exact SQLite shared-memory invalidation mechanism remains uncertain. The
correction does not change SQLite journal/checkpoint settings, retention
behavior, storage architecture or inverter control logic and never manipulates
live WAL/SHM files. Update, restart and rollback retain downgrade refusal,
migration ownership, restoration/ownership checks and rollback-pointer
preservation, and verify final schema compatibility only after the Viewer is
stopped and storage is quiescent. The corrected mechanism was verified live on
2026-12-31 when deploying Viewer revision
`fd7b82f605dc51fd3604e7e0392028bb6f966235` from the legacy-metadata
`27649a6` deployment (preserved for rollback), including quiescent schema-v9
validation, new database identity/schema metadata and fresh telemetry from both
installations.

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
version and commit, viewer URL, automatic startup enabled/disabled (including
systemd user linger verification when auto-start is required, expected vs
enabled unit contradictions and unmanaged enabled extra `ari-sofar-*` units),
configured inverter installations, per-inverter acquisition state, active
communication interfaces, gateway/tunnel availability and hardening drift,
deployment snapshot count/size, compatibility matrix, active physical sessions
and outstanding restoration requirements. It also shows running, local
repository and last-fetched upstream revisions separately.

Private files (SQLite databases/WAL/SHM sidecars, state, logs, backups,
retention and audit files) are created owner-only (`0600`, directories `0700`);
shipped and generated service units use `UMask=0077`. An offline permission
audit/remediation command is available without touching production
automatically:

```bash
.venv/bin/python -m ari_sofar.lifecycle audit-permissions
.venv/bin/python -m ari_sofar.lifecycle remediate-permissions --confirm
```

Remediation is a no-op unless `--confirm` is supplied and never follows
symlinks; existing production files require explicit operator approval.

## Tests

Focused synthetic coverage lives in `tests/test_lifecycle.py` and uses
temporary Git repositories, a fake `systemctl`, synthetic health/control
responses and synthetic child processes (no hardware, production config,
databases or services).
