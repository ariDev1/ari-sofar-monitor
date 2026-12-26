# Fresh installation, Viewer-only setup and workstation migration

Operational installation guide for the stable **v0.11.0** release. The
v0.11.0 release tag is the first stable release that contains the validated
RAM-first shared-acquisition architecture (`shared_snapshot` monitor
transport, Omarchy local acquisition owner, `config.local-acquisition.example.toml`,
`config.ems-controller.snapshot.example.toml` and the compact EMS Controller
Viewer integration). A checkout of the older v0.10.0 release does not contain
`shared_snapshot` support.

All installation logic reuses the existing lifecycle manager
(`src/ari_sofar/lifecycle.py`), owner-only token handling
(`gateway/security.py`), sanitized tracked examples and the systemd user unit
templates. Installation never contacts an inverter, gateway, serial port or
live service during validation.

## Stable release selection

```bash
git clone https://github.com/OWNER/ari-sofar-monitor.git
cd ari-sofar-monitor
git fetch --tags
git checkout v0.11.0
python3 --version   # requires Python 3.12+
```

The authoritative application version is `pyproject.toml` (`0.11.0`);
`ari-sofar --version`, `/api/v1/version` and the immutable deployment manifest
all read that same source. Local owner and controller entry points report the
same application version.

## Fresh installation (full workstation)

Run from the repository root:

```bash
./install-sofar-monitor.sh
# Equivalent existing entry point:
./update-sofar-monitor.sh --install
```

The installation step:

1. Initializes `.venv` and installs the repository runtime dependencies when
   they are missing or their requirement specification changed.
2. Creates missing private configuration files from sanitized examples,
   owner-only (`0600`), **without overwriting any existing file**:

   | Private file | Sanitized source |
   |---|---|
   | `config.toml` | `config.example.toml` |
   | `config.ems.toml` | `config.ems.example.toml` |
   | `config.gateway.toml` | `config.gateway.example.toml` |
   | `config.local-acquisition.toml` | `config.local-acquisition.example.toml` |
   | `config.ems-controller.toml` | `config.ems-controller.example.toml` |
   | `config.ems-controller.snapshot.toml` | `config.ems-controller.snapshot.example.toml` |

   A configured `[service].ems_config` path (normally `config.ems.toml`) is
   also initialized from `config.ems.example.toml` when missing, so startup no
   longer fails because the optional disabled EMS configuration was not copied.
   Existing files, including an operator-edited `config.toml` or
   `config.ems.toml`, are never modified.
3. Validates TOML syntax, device/EMS/controller configuration and installed
   Python dependencies. It does not start services.

Edit the private configuration for the site:

```bash
${EDITOR:-vi} config.toml
```

- Relative paths resolve against the directory containing the configuration
  file, not the current working directory.
- `~`, `$HOME` and `${HOME}` are expanded for the service user, so copied
  configurations do not need machine-specific `/home/<user>/...` paths.
- Token, CA and state paths follow the same rule in monitor, local-acquisition,
  controller and gateway configurations.
- Keep credentials in separate owner-only (`0600`) token files; never put
  token values in TOML or Git.

Before the viewer service is started, preflight validation checks the main
configuration, optional EMS and controller configuration, required active
transport token files, TLS CA files and the selected Python dependencies
(`aiohttp`, `pysolarmanv5` for SOLARMAN v5, `pyserial` for native Modbus RTU).
Failures are reported before any process is started, with the path and the
corrective command.

```bash
./start-sofar-monitor.sh     # validates, then starts
./status-sofar-monitor.sh    # application, devices, interfaces, tunnel, control
```

Other independently deployed services keep their existing checks:

```bash
.venv/bin/ari-sofar-gateway --config config.gateway.toml --check
.venv/bin/ari-sofar-local-acquisition --config config.local-acquisition.toml --check
.venv/bin/ari-sofar-ems-controller --config config.ems-controller.toml --check
```

Do not start local acquisition, the gateway, the EMS controller or physical
control on the live ARI/Labor infrastructure as part of installation testing.

## Viewer-only installation

Use this procedure for a new workstation that should display ARI data through
the authenticated Omarchy shared-acquisition snapshot API. It does not open a
serial device, poll an inverter or require gateway command credentials.

### 1. Install the viewer runtime and template

```bash
git clone https://github.com/OWNER/ari-sofar-monitor.git
cd ari-sofar-monitor
git fetch --tags && git checkout v0.11.0
./install-sofar-monitor.sh --viewer-only
```

If `config.toml` is missing it is initialized from
`config.viewer.example.toml`, which enables only `inverter_home` with
`transport = "shared_snapshot"`, loopback `127.0.0.1:18082` and token path
`~/.config/ari-sofar-monitor/snapshot.token`. Existing configuration files are
preserved.

### 2. Create a dedicated SSH key and pin the Omarchy host key

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_ari_viewer -C "ari-viewer-$(hostname)"
ssh-keyscan -H OMARCHY_HOST >> ~/.ssh/known_hosts
# Verify the printed host-key fingerprint out of band before relying on it.
ssh-copy-id -i ~/.ssh/id_ed25519_ari_viewer.pub REPLACE_USER@OMARCHY_HOST
```

The generated tunnel units use `BatchMode=yes` and
`StrictHostKeyChecking=yes`; the pinned host key must already be present in
`~/.ssh/known_hosts`.

### 3. Provision tokens securely (owner-only, never printed)

The Viewer needs the same read-only local-acquisition API token configured on
Omarchy (`~/.config/ari-sofar-local-acquisition/api.token` by default). If the
Omarchy local owner already has its token, do not rotate it. If provisioning a
new Omarchy token is explicitly required, run as the local-owner service user:

```bash
.venv/bin/python -m ari_sofar.lifecycle provision-token \
  --output ~/.config/ari-sofar-local-acquisition/api.token
```

Provisioning random tokens refuses to overwrite an existing file unless
`--replace` is explicitly supplied. It creates mode `0600` files and never
prints the value.

On the Viewer workstation, copy the existing read token over the authenticated
SSH channel directly into the owner-only token file:

```bash
ssh -i ~/.ssh/id_ed25519_ari_viewer REPLACE_USER@OMARCHY_HOST \
  'cat ~/.config/ari-sofar-local-acquisition/api.token' \
  | .venv/bin/python -m ari_sofar.lifecycle provision-token \
      --stdin --output ~/.config/ari-sofar-monitor/snapshot.token
```

Never paste a token into a shell argument, commit it, or copy a whole private
configuration directory between workstations.

Optional EMS Controller proxy tokens are separate owner-only credentials for
the controller status API and configuration API. Generate them on the
controller host (one token per purpose), copy each separately through the
encrypted SSH pipe into
`~/.config/ari-sofar-monitor/controller-api.token` and
`~/.config/ari-sofar-monitor/controller-config.token`, then enable
`[ems_controller]` with a tunnel to port `18090`. Do not reuse the snapshot
token for these endpoints.

### 4. Set up the authenticated SSH tunnel

Automated user-unit setup:

```bash
./install-sofar-monitor.sh --viewer-only \
  --ssh-host OMARCHY_HOST --ssh-user REPLACE_USER \
  --ssh-identity ~/.ssh/id_ed25519_ari_viewer
# Add --controller-tunnel if the optional EMS Controller proxy is enabled.
systemctl --user daemon-reload
systemctl --user enable --now ari-sofar-snapshot-tunnel.service
```

Or install the existing sanitized templates manually (replace placeholders and
pin the host key first; all shipped service examples are systemd **user** units
with `%h` paths, `UMask=0077`, `--check` preflight and no blocking
`ProtectHome=yes`):

```bash
install -m 0644 docs/ari-sofar-snapshot-tunnel.service.example \
  ~/.config/systemd/user/ari-sofar-snapshot-tunnel.service
install -m 0644 docs/ari-sofar-controller-tunnel.service.example \
  ~/.config/systemd/user/ari-sofar-controller-tunnel.service   # optional
systemctl --user daemon-reload
systemctl --user enable --now ari-sofar-snapshot-tunnel.service
```

The gateway, local-acquisition and EMS-controller examples install to
`~/.config/systemd/user/` using `~/.config/ari-sofar-monitor/...` config paths
and service-specific state directories under `~/.local/state/`. The gateway
example configuration token path defaults to
`~/.config/ari-sofar-gateway/token` for portable user-unit deployment.

Tunnels bind only `127.0.0.1` and forward to loopback on Omarchy
(`18082` snapshot API, `18090` controller API). Never expose these ports
publicly. The lifecycle-created monitor unit gains only a `Wants`/`After`
relationship to the configured snapshot tunnel unit when that unit exists.

### 5. Validate and start

```bash
./start-sofar-monitor.sh
./status-sofar-monitor.sh
```

Preflight validates the viewer configuration, token permissions/readability and
Python dependencies before starting. The Viewer URL defaults to
`http://127.0.0.1:8788/`; manual startup is the default for new installations.

## Migration from another workstation

1. **Stop/prevent duplicate acquisition.** Do not run two acquisition owners
   for the same inverter. If moving polling away from another workstation,
   stop that service first; keep gateways and Omarchy/Labor services unchanged
   unless a separate authorized operation says otherwise.
2. **Install the stable release on the new workstation** as above. Let
   `./install-sofar-monitor.sh` create missing templates first.
3. **Migrate configuration explicitly.** Compare the old private `config.toml`
   (and optional EMS/controller/local-acquisition configs) with the new
   examples and copy only the needed site-specific sections. Replace
   machine-specific absolute paths such as `/home/olduser/...` with `~/...`,
   `$HOME/...`, `${HOME}/...` or paths relative to the configuration file.
   Keep databases, catalogues and state directories on the new host's chosen
   portable locations. Do not overwrite an existing configuration during
   installation; merge and review intentionally.
4. **Provision credentials per workstation.** Copy only the specific read-only
   token a role needs through an authenticated SSH pipe into a
   `provision-token --stdin` output file. Do not copy active physical-control
   authorizations, gateway command tokens, SSH private keys, or another
   inverter's authorization template. Create workstation-local authorization
   templates only for the selected device using the documented provisioning
   tool.
5. **Move evidence safely when required.** Back up and verify SQLite databases
   with `ari-sofar backup`, `ari-sofar check-db` and `ari-sofar restore`; never
   copy a live database or delete legacy evidence to simplify migration.
   Application schema remains v9; RAM-first summaries and legacy history files
   remain preserved in place.
6. **Set SSH tunnels/tokens for the new roles.** A Viewer-only workstation
   needs the snapshot tunnel and token above. A full workstation polling
   through a gateway needs its own authenticated gateway tunnel/token
   configuration; never reuse another host's private key or token.
7. **Validate before starting.** `./start-sofar-monitor.sh` performs preflight
   validation before launching the service and reports actionable remediation
   for missing dependencies, invalid TOML, missing/insecure token files or an
   unconfigured device endpoint. Confirm with `./status-sofar-monitor.sh` that
   exactly the intended devices/interfaces are configured.

## Lifecycle and configuration reference

- `./install-sofar-monitor.sh [--viewer-only ...]` — fresh/install helper
  (delegates to `ari_sofar.lifecycle install`).
- `./update-sofar-monitor.sh --install [--viewer-only]` — existing dependency
  installation entry point, now also initializes missing configs and validates
  them without overwriting existing files.
- `.venv/bin/python -m ari_sofar.lifecycle provision-token --output PATH
  [--stdin|--from-file FILE] [--replace]` — secure owner-only token
  provisioning (never displays token contents).
- `.venv/bin/python -m ari_sofar.lifecycle setup-tunnel --unit NAME
  --ssh-host HOST [--ssh-user USER] [--ssh-identity KEY]
  [--local-port 18082] [--remote-port 18082]` — reconcile one hardened SSH
  tunnel user unit.
- `./start-sofar-monitor.sh` / `restart` / `update` — run dependency and
  configuration preflight before touching a running service; stop/restart/
  update retain all physical-control session and restoration guards.

See [Application lifecycle management](application-lifecycle.md),
[shared acquisition](shared-acquisition.md),
[RAM-first storage](ram-first-storage.md) and
[Workstation-local authorization templates](workstation-authorization-setup.md).
