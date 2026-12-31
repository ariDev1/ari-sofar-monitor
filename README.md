# ARI SOFAR Monitor

**Version 0.11.0 — RAM-first shared acquisition and portable installation**
is the current stable release (`v0.11.0`). It packages the validated RAM-first
architecture that was developed after v0.10.0: the Omarchy local acquisition
owner, authenticated `shared_snapshot` Viewer transport, bounded RAM history,
continuous RAM energy integration, compact minute/hour/day summaries,
change-based events, explicit bounded research sessions, the autonomous EMS
controller with its authenticated Viewer proxy/control workspace, plus the
previously validated external EMS research foundation, independently
authorized physical control (restricted command gateway, owner-only
authorization, fresh preflight, immediate readback, restoration/recovery and
hash-chained audit), ARI/Labor commissioning/operating-mode support, the ARI
Electrical Visualization
Standard, Activity/System Log tooling and compact Viewer navigation.
Installation and lifecycle management now initialize missing configuration
files safely without overwriting existing configurations, support portable
`~`/`$HOME`/config-relative paths, validate dependencies/configurations before
startup, and include a Viewer-only token/tunnel procedure. The intermediate
v0.9.2.2–v0.10.0 release records remain documented in
[CHANGELOG.md](CHANGELOG.md). Existing SOLARMAN v5, native local Modbus RTU
(FC03), authenticated `remote_rtu` gateway interfaces and the opt-in
`shared_snapshot` monitor source remain supported with explicit per-device
active-interface selection; no automatic fallback or runtime switching is
introduced. Application version is 0.11.0 and schema remains **v9**.
Current features include local-first **read-only** SOFAR HYD acquisition,
raw-before-decode SQLite evidence storage with schema **v9**,
bounded indexed history/calculated queries, compact/full API projections,
versioned backup/check/restore tooling, catalogue-aware historical
reconstruction, backend-authoritative counter interpretation, structured
redacted logging, bounded Activity/System Log evidence views, and a browser
workstation with Dark, Light and Instrument themes, Measurement History, Focus
Mode, diagnostics, drawers, sample inspector and paused/resumed acquisition or
chart follow. **Read-only acquisition is distinct from physical inverter
control:** the browser/API also exposes a separately gated, independently
authorized physical-control workflow for explicitly configured/commissioned
devices via the restricted command gateway, owner-only authorization, fresh
preflight, immediate readback, restoration/recovery and hash-chained audit.
The deployed operator workspace also includes the separate autonomous Fixed
Passive EMS controller with restricted exact-rule gateway execution and the
unified Local/Manual/EMS control, restoration, Save-to-EMS and confirmation
interface; no generic/unrestricted register writer or SOLARMAN write transport
exists. See [operator-interface milestone](docs/operator-interface-milestone-20261231.md)
and [deployed component revisions](docs/deployment-revisions.md). No cloud
service, external frontend assets or Node build is required.
Existing schema-v8 deployments remain on v8 until a separately
operator-authorized migration; v0.11.0 introduces no schema-change requirement
beyond the existing additive schema-v9 indexes.
See [interactive physical control](docs/interactive-physical-control.md),
[control commissioning baseline](docs/control-commissioning-baseline.md),
[remote RS485 gateway](docs/remote-rs485-gateway.md),
[Phase 2D benchmarks](benchmarks/phase2d/README.md) and
[Phase 2E index-upgrade benchmark](benchmarks/phase2e/README.md).
See [CHANGELOG.md](CHANGELOG.md) for authoritative release history and
[docs/README.md](docs/README.md) for the complete documentation index,
including historical reports available from their original release tags.

Important interpretation limits: UTC counter date boundaries are an explicit
comparison basis and are **not confirmed physical inverter-local reset
boundaries** (the inverter reset timezone remains unresolved); out-of-range
calculated power factors (`|PF| > 1`) are preserved unchanged with
`outside_expected_range`, are **not silently clamped**, and are not presented
as validated conventional power factors; batching preserves raw-before-decode
durability while the interval between receipt of an individual response and
its durable commit may span the essential response collection batch; the
million-cycle benchmark uses reduced measurement density, RAM-backed tmpfs and
only three repeated observations; production migration duration and storage
requirements depend on the actual database, filesystem and workload.

## Install

Stable release: checkout the `v0.11.0` tag (v0.10.0 does not include
`shared_snapshot`). Requires Python 3.12+. From the repository root:

```bash
./install-sofar-monitor.sh          # creates .venv/deps and missing private configs safely
# Equivalent existing entry point:
./update-sofar-monitor.sh --install
# Edit config.toml with locally reachable logger addresses/serials, a local
# persistent serial device path for modbus_rtu, or a Viewer-only shared_snapshot
# interface. Existing configuration files are never overwritten.
```

`install` (and `update --install`) initializes missing private configuration
files from the tracked/bundled sanitized examples, owner-only, without
overwriting existing files. A missing configured `config.ems.toml` is created
from `config.ems.example.toml`, so optional EMS startup no longer fails merely
because that file was absent. It validates TOML syntax and installed
dependencies before any service starts.

Manual dependency installation remains available for specialized deployments:

```bash
python -m venv .venv
. .venv/bin/activate
# SOLARMAN-only installation (pyserial is not required):
python -m pip install -e '.[test,solarman]'
# Add native Modbus RTU and/or remote gateway client (optional pyserial==3.5 extra):
python -m pip install -e '.[test,solarman,rtu,gateway]'
# On a remote RS485 host running only the dedicated gateway:
python -m pip install -e '.[gateway]'
```

Configuration paths are portable: `~`, `$HOME`/`${HOME}` and relative paths
(beside the configuration file) resolve consistently for the service user, so
copied configurations do not need `/home/<user>/...` paths. Credentials stay in
separate owner-only (`0600`) token files. See
[Fresh installation, Viewer-only setup and workstation migration](docs/installation.md)
for the complete fresh-install, Viewer-only token/SSH-tunnel and
cross-workstation migration procedure. An installed wheel also includes the register catalogues and example
configurations under its share directory
(`python -c "import sysconfig; print(sysconfig.get_path('data') + '/share/ari-sofar-monitor')"`),
and runtime catalogue resolution falls back there when a relative `registers/`
asset is not present beside `config.toml`. The editable/repository workflow
above remains unchanged.

Legacy single-transport configuration remains valid unchanged. New configurations
may define multiple `[[devices.interfaces]]` per physical inverter with an
explicit `active_interface` (or `"none"`). Only the selected interface connects,
owns a channel, polls or raises alarms; inactive alternatives display
`Not selected — not polled`. No automatic failover, simultaneous polling or
duplicate workers are introduced. Native RTU uses 9600 8N1, slave 1, FC03 only,
a 20 ms minimum inter-request gap and a 1 s response timeout with retries
disabled. Configuration validation never opens serial/network hardware, and
disabled devices/inactive interfaces need no hardware. See
[Modbus RTU transport](docs/modbus-rtu.md) and
[remote RS485 gateway and flexible interfaces](docs/remote-rs485-gateway.md) for
prerequisites, verified parameters, gateway installation/security modes,
allowlist, ownership, timing, timeout/late-response recovery, error taxonomy,
identity verification, historical-provenance limits and deployment guidance.

Set `ARI_SOFAR_CONFIG` or pass `--config PATH` to use another configuration. The database path is configurable in TOML.

## Workstation

Use the repository-root lifecycle commands; do not manage the service with
routine `kill`, `pgrep` or `systemctl` commands. See
[Application lifecycle management](docs/application-lifecycle.md) for the full
operational procedure.

```bash
./install-sofar-monitor.sh    # fresh install: .venv/deps + missing configs from examples
./install-sofar-monitor.sh --viewer-only [--ssh-host HOST ...]  # Viewer-only install + SSH tunnel unit
./start-sofar-monitor.sh      # validate dependencies/config, then start
./stop-sofar-monitor.sh       # graceful stop + ownership release check
./restart-sofar-monitor.sh    # validate, safe stop/start; refuses active sessions/restoration
./status-sofar-monitor.sh     # application, devices, interfaces, gateway/tunnel, control
./update-sofar-monitor.sh     # fetch/prepare/validate/activate/verify; preserves previous build
./update-sofar-monitor.sh --install   # dependency/runtime install + safe config initialization
```

Startup/restart/update run configuration and dependency preflight first and
report actionable remediation for invalid TOML, missing/unsafe credentials,
unconfigured device endpoints or missing Python modules. See
[Fresh installation and migration](docs/installation.md).

Open `http://127.0.0.1:8788/` (configure `[service] host/port/auto_start` in
private `config.toml`; manual startup is the default for new installations and
automatic systemd user startup is opt-in). Routine startup never reinstalls
packages and starting an already-running service only reports its PID and URL.
The service runs backend and frontend from one immutable snapshot so updating
the Git working tree cannot mix versions; the actual running revision is shown
in Technical/Diagnostics and distinguished from local and upstream repository
revisions. The dedicated gateway entry point can be installed independently
with the `gateway` extra and does not start a viewer or database.
**One application service per configured logger per workstation** is enforced
locally; do not run the CLI acquisition concurrently with the service. Local
locks cannot coordinate another computer accessing the same inverter. Assign
one authoritative acquisition workstation at a time.

For private-network access, set `ARI_SOFAR_WEB_TOKEN` to a strong local secret and pass `--host` with a private interface address. HTTP Basic authentication on plain HTTP does **not** encrypt credentials; use a trusted network or a secure tunnel. Never expose the server or logger ports to the public internet. Default loopback binding requires no token. No acquisition, diagnostic, browser-query or research endpoint performs Modbus writes or scanning. Restricted physical-control endpoints exist only in the independently authorized control workflow described in [interactive physical control](docs/interactive-physical-control.md) and [control commissioning baseline](docs/control-commissioning-baseline.md); they require explicit per-device enablement/commissioning, owner authorization, gateway rules and fresh preflight, and remain disabled otherwise.

The interface provides the complete ARI Emonio Viewer v0.4.33 Dark, Light and Instrument theme system and ARI Electrical Visualization Standard with independently implemented SOFAR-specific measurement panels and drawers. The reference has a **source-available license restricting company use**; no reference source code is copied. See [theme system](docs/theme-system.md), [visual compatibility](docs/design-compatibility.md), [API](docs/web-api.md), and [architecture](docs/architecture.md).

The history workspace plots available L1/L2/L3 and independently reported TOTAL channels together. Choose AC, PV INTERFACE or BATTERY; AC offers P/Q/|Q|est/U/I/S/N/PF/f and INVERTER AC/PCC location controls, including experimental estimated channels whose stored applicability is resolved per recorded cycle. Unavailable combinations (such as total current or estimated totals) are disabled, not fabricated. Phase visibility, windows from 30 seconds to 60 minutes, manual Y bounds, keyboard sample navigation, **Pause chart / Resume chart** and a compact inspector with expandable complete provenance are independent of acquisition. Live-follow chart refresh is explicitly labelled as at most every 4 s (`Live · chart refreshes ≤4 s`) and uses incremental tails after the initial window; it does not change the acquisition cadence. **Return to live** is disabled when already live with no pinned selection, and resuming the chart preserves the selected/pinned sample. **Pause acquisition / Resume acquisition** in the device strip is the separate acquisition worker control. A clicked sample remains pinned until explicitly changed or the measurement/device context changes. Identity colors describe phases; green/yellow signed number colors describe **arithmetic signs only**. Displays round to engineering precision, while original values and exports remain unchanged. The energy panel reports signed E+/E−/net **per visible measured power series** and coverage against the complete requested time interval; it never extrapolates beyond observed samples.

Display symbols: no symbol means directly reported measurement, `*` means
calculated by ARI SOFAR Monitor, `†` means diagnostic or unvalidated source or direction,
`≈` means estimated using an explicit assumption, and `—` means unavailable.
Tooltips and the sample inspector expose the underlying formula, sources and
assumptions; visualization is never authoritative for measurement truth.

### Focus Mode

Measurement History and the Four-Quadrant Diagram each have a subtle maximize
button immediately to the left of the folding arrow (`[title] … [Maximize]
[Fold]`). Maximize enters a temporary native workspace view that hides the other
workspace panels while keeping the application header, device selector,
communication/acquisition controls and footer accessible. The existing panel
instance and its chart instance are resized and re-rendered in place; no modal,
new window/tab, duplicated visualization, browser fullscreen API or new control
set is used. The maximize button tooltip reads `Enter focus mode`. The restore
button replaces it and reads `Exit focus mode (Esc)`.

- **Entering** preserves the ordinary workspace layout, all panel folding
  states, the previous scroll position, selected device, visualization
  settings and pinned samples. A previously collapsed panel is temporarily
  exposed without changing its saved folded preference or persistent layout.
- **Exiting** with the restore button or `Escape` restores the previous layout,
  folding states and previous scroll position where practical, recalculates the
  ordinary panel dimensions and returns keyboard focus to that panel's focus
  control. `Escape` first dismisses an open drawer, dialog or context popover;
  a second `Escape` leaves Focus Mode.
- **Device interaction** stays focused when switching configured devices and
  continues through the existing generation/device authority safeguards.
  Paused, offline, empty-history and expired-history devices keep their explicit
  state; Focus Mode never resumes acquisition or fabricates values.
- **Measurement History** recalculates the plot's viewBox, plot width/height,
  margins, grid spacing, tick-label density and pointer-to-sample mapping from
  the available width and height. The focused panel is a flex column, so
  hidden control rows or an inapplicable energy summary reserve no space and
  the plot expands into the freed height for every measurement type. All
  existing measurement, channel, time-range, layer, trend, rolling-window,
  counter, energy and sample-inspection controls remain authoritative. The
  sample inspector sits beside the plot at equal workspace height on wide
  displays (even when raw details expand) and below it on narrow layouts.
- **Four-Quadrant Diagram** preserves the existing electrical values, phase
  identification, sign conventions, quadrant interpretation and scale
  behaviour. P and Q use identical pixel-per-unit scaling, so a P = Q vector
  remains at 45° and quadrant geometry is never stretched. The proportional
  square plot expands into the available workspace; wide screens keep the
  numerical readout beside it.
- **Responsive geometry** recalculates on entering/leaving focus, browser resize,
  orientation change, device/layout change and short or narrow viewports through
  a coalesced `ResizeObserver`. Desktop viewports maximize the useful plot area;
  narrow or short viewports allow practical page scrolling rather than clipping
  controls or the restore button. There is no horizontal page overflow.
- **Performance** preserves v0.7.7 coalescing and scheduling. Hidden workspace
  panels are not redrawn, hidden measurement-bar animation is suspended without
  pausing acquisition, and while Four-Quadrant focus hides Measurement History
  its periodic history requests are suppressed and any in-flight history request
  is aborted. Backend acquisition and diagnostic scheduling are untouched.
- **Persistence** is intentionally temporary: Focus Mode is in memory only and
  is not restored after a full browser reload. Existing folded-panel preferences
  and scroll restoration remain intact.

Native Modbus RTU is an optional transport, not a new measurement formula or
separate acquisition pipeline: the same decoder, qualification, raw-before-
decode evidence, scheduler, retention, backup/restore, APIs, exports and
themes are used. Historical schema v9 rows do not carry per-sample transport
provenance, so current transport configuration is never used to relabel old
SOLARMAN evidence; see [Modbus RTU transport](docs/modbus-rtu.md).

See [measurement origin and quality indicators](docs/measurement-presentation.md),
[experimental electrical reconstruction](docs/electrical-reconstruction.md),
and the [PCC reconstruction availability correction](docs/pcc-reconstruction-availability.md).

The new SETTINGS and ENERGY utility drawers inspect **stored read-only auxiliary snapshots** and daily counters, with exact original words in expandable evidence. Browser “refresh stored evidence” requeries SQLite; it **does not acquire settings from an inverter**. Comparison marks raw-word differences separately from confirmed comparable differences; firmware applicability and physical semantics remain provisional. The DEVICE drawer labels locally configured reference separately from physically acquired inverter values.

For **opt-in** one-second operating-state capture, set each private `[[devices]].catalogue` to `sofar_hyd_g3_v03` in your ignored `config.toml` after backing up the database, then restart the service. This adds a documented FC03 `0x0404` read **after** the established AC/PV/battery requests per cycle; it does not change inverter settings. The old catalogue remains intact and retains the old three-request schedule. `/api/v1/devices/{device_id}/operating-transitions` reports exact adjacent completed cycles when a state code changes; it cannot know the actual physical instant of a transition.

Only with explicit operator confirmation of sole cross-workstation logger ownership and the service stopped, a separately bounded research run can be performed from the repository root:

```bash
python tools/auxiliary_acceptance.py --config config.toml --confirm-exclusive-ownership
python tools/state_transition_acceptance.py --config config.toml --confirm-exclusive-ownership --cycles 20
```

### Remote RS485 gateway

When the USB/RS485 adapter is attached to another host, run the independent
lightweight gateway there (`ari-sofar-gateway --config gateway.toml`) and select
a `remote_rtu` interface on the main workstation. The default gateway executes
only authenticated, explicitly allowlisted FC03 reads using the same native RTU
timing/CRC/frame/ownership implementation; it has no viewer, measurement
database, autonomous polling, decoder or calculations. An optional separately
configured command mode (or the standalone `ari-sofar-command-gateway`) adds
only exact owner-authorized, allowlisted, device-bound FC16/FC06 rules for the
physical-control workflow; read-only acquisition and research never select it.
Use private-LAN HTTPS
with certificate verification and restricted `allowed_clients`, or bind the
gateway to loopback and use authenticated SSH tunnelling. Credentials/certificates
stay in local owner-only files outside Git; never expose the gateway or serial
ports to the public Internet. A sanitized configuration example is
`config.gateway.example.toml`, and a sanitized systemd example is
`docs/ari-sofar-gateway.service.example` (do not install it in development).

Both tools use local ownership locks, function code 03 only, raw-first evidence storage and two independent device threads; they are **not** unrestricted register scanners. The first uses a reviewed capability-gated allowlist with at most one auxiliary read after each electrical cycle. Neither tool is invoked by a browser. Do not start them while another workstation owns either logger or while the local service is running. See [protocol definitions](docs/inverter-configuration-registers.md), [firmware compatibility](docs/firmware-compatibility.md), [auxiliary scheduling](docs/auxiliary-acquisition.md), [transition research](docs/on-grid-transition-research.md) and [unresolved definitions](docs/unresolved-register-definitions.md).

Run the directly affected offline checks with `scripts/test.sh focused` or
`scripts/test.sh targeted` (targeted testing is the default; see
[development and testing workflow](docs/testing-workflow.md)).
`scripts/test.sh component`/`changed` and full regression require explicit
operator approval for each run. Optional Chromium browser tests require
`pip install -e '.[browser]'` and `python -m playwright install chromium`
(testing only, not runtime); the full regression suite
(`ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release`, alias `full`)
additionally requires the approval variable/flag, installed `pytest-xdist`,
capped parallel workers and a single-run lock, and is reserved for releases,
`main` integration, major architectural changes, broad uncertain changes and
explicit operator requests. Do not bypass the approved test runner with
unrestricted pytest commands. For deliberately bounded, **physical** read-only acceptance,
see `python tools/hardware_acceptance.py --help`. Do not run physical acceptance
if another workstation owns acquisition.

## CHINT DTSU666 passive evidence

The CHINT path is separate from inverter acquisition. It accepts only bytes from
an external receive-only tap and has no transmit method. The local private meter
registry associates each meter with one installation; the service never opens a
meter interface and browsers only query persisted evidence.

```bash
# Offline synthetic demonstration, no serial or network device is contacted
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo --serve --port 8790

# Replay a captured JSONL stream (no transmission)
ari-sofar --config config.toml meters replay \
  --registry /path/to/meters.toml --meter <meter-id> \
  --capture /path/to/capture.jsonl --database /path/to/meters.sqlite \
  --mode passive_capture --source-label passive_capture
```

Use `ARI_SOFAR_METERS` / `ARI_SOFAR_METER_DB` or optional `meter_registry` /
`meter_database` settings to point the service at local private meter files.
Do not commit real meter serials, captures or operational databases. Physical
capture requires an isolated receive-only listener, exclusive bus ownership,
operator authorization and observed serial parameters; see
[CHINT physical integration](docs/chint-physical-integration.md).

## CLI

```bash
ari-sofar devices list
ari-sofar devices test --device inverter_lab
ari-sofar registers list
ari-sofar acquire --device inverter_lab --once
ari-sofar acquire --device inverter_lab --cycles 60
ari-sofar acquire --device inverter_lab
ari-sofar acquire --all
ari-sofar status
ari-sofar meters list
ari-sofar meters status
ari-sofar meters frames --meter <meter-id> --limit 50
ari-sofar meters compare --meter <meter-id> --start ... --end ...
ari-sofar export --device inverter_lab
ari-sofar export --device inverter_lab --raw --format csv
ari-sofar export --device inverter_lab --raw --format jsonl
ari-sofar export --device inverter_lab --calculated --format jsonl
```

HTTP export is bounded to **24 hours per request**, admits at most **4 concurrent exports per service process** (excess requests return HTTP 429), and runs in a producer thread with a bounded queue so it does not block the local HTTP/WebSocket event loop; the browser form defaults to a rolling local-time 10-minute window, converts Europe/Vienna or any browser-local wall time to UTC for the request, validates layer/format/range, verifies the response contains at least one record row before downloading, and shows server/network errors inline. Use the CLI `ari-sofar export` commands above for longer research intervals; CLI export retains the shared byte-identical serializer and is not subject to the HTTP window limit.

Database operational commands (all require an explicit isolated/test or operator-authorized path; they never overwrite an existing destination and never migrate production automatically):

```bash
ari-sofar --config config.toml check-db [--full] [--skip-foreign-keys]
ari-sofar --config config.toml backup --output /new/path/evidence-backup.sqlite [--full-check]
ari-sofar restore --source /new/path/evidence-backup.sqlite --destination /new/path/restored.sqlite
```

See [backup and recovery](docs/backup-recovery.md) for sidecar, verification-cost and offline restore/replacement procedures.

Relative paths in `config.toml` (`database`, `catalogue`, `meter_database`, `meter_registry` and per-device metadata/diagnostics catalogues) resolve against the configuration file's directory, not the process working directory. Absolute paths are preserved. If a legacy working-directory-relative database exists at a different path, startup refuses to switch silently and reports the conflict without moving or copying files. Explicit `ARI_SOFAR_METERS` / `ARI_SOFAR_METER_DB` and CLI meter path overrides keep their documented explicit meaning.

Acquisition is read-only, uses only function code 03, and requests the three tested blocks serially per cycle. `--once` and `--cycles N` are bounded attempts and terminate even when connection establishment fails. `--raw` with `acquire` includes response words in terminal output. Each device resolves and validates its own catalogue; equal values on separate devices are not assumed to have equal semantics.

The database schema is versioned. The published v0.9.2 operational schema is **v9** (additive query indexes only; no evidence row rewrite) with serialized migration ownership and version re-check; v0.9.1 used schema v8 (failure-marker block index), and earlier migrations added discovery/lifecycle state, auxiliary snapshots/raw blocks and provenance metadata without rewriting original evidence. Existing production deployments remain schema v8 until a separately authorized migration; older v0.9.1 binaries refuse schema v9 rather than downgrade, so migration requires a verified schema-v8 backup for rollback. Back up valuable databases first (`ari-sofar backup`, `ari-sofar check-db`, `ari-sofar restore`) and see [configuration evidence](docs/configuration-evidence.md), [architecture](docs/architecture.md) and [v0.9.2 database migration](docs/database-migration.md). Production migration duration and storage requirements depend on the actual database/disk/WAL characteristics.

The tracked laboratory fixture is a sanitized public test copy: its logger serial is replaced, while electrical register words and timestamps are retained. The unmodified original remains local under the ignored `.private-evidence/` directory. The original fixture was included in the already-published v0.1.0 commit; removing it from the current tree does not erase the old public Git object. Repository owners should treat that serial as previously exposed and rotate/assess it as appropriate. Git history is not rewritten automatically.

## Integrity and uncertainty

See [AGENTS.md](AGENTS.md), [measurement integrity](docs/measurement-integrity.md),
[architecture](docs/architecture.md), [web API](docs/web-api.md),
[measurement-source architecture](docs/measurement-source-architecture.md),
[energy counter semantics](docs/energy-counter-semantics.md),
[register validation](docs/register-validation.md),
[hardware evidence](docs/hardware-evidence.md),
[reactive power investigation](docs/reactive-power-investigation.md),
[experimental electrical reconstruction](docs/electrical-reconstruction.md),
[PCC reconstruction availability](docs/pcc-reconstruction-availability.md),
and the [documentation index](docs/README.md) for registers, acquisition,
CHINT, diagnostics, retention, migration, backup, benchmarks and research.
Register definitions marked candidate or provisional are not validated merely
because reads succeeded.
