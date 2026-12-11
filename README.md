# ARI SOFAR Monitor

Version 0.2.1 refines the local ARI electrical research workstation built on the v0.1.2 evidence-first acquisition foundation. The browser only reads persisted SQLite evidence; closing a tab does not stop independent inverter workers. No cloud integration, external assets or Node build is required.

## Install

Requires Python 3.12+. From the repository root:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test,solarman]'
cp config.example.toml config.toml
# Edit config.toml with the locally reachable logger address and actual logger serials.
```

Set `ARI_SOFAR_CONFIG` or pass `--config PATH` to use another configuration. The database path is configurable in TOML.

## Workstation

```bash
./start-sofar-monitor.sh
# or after installation:
ari-sofar --config config.toml serve --host 127.0.0.1 --port 8788
```

Open `http://127.0.0.1:8788/`. The startup script does not overwrite your configuration or database. It installs the pinned runtime and transport dependencies in `.venv` if necessary. Stop with Ctrl+C. **One application service per configured logger per workstation** is enforced locally; do not run the CLI acquisition concurrently with the service. Local locks cannot coordinate another computer accessing the same inverter. Assign one authoritative acquisition workstation at a time.

For private-network access, set `ARI_SOFAR_WEB_TOKEN` to a strong local secret and pass `--host` with a private interface address. HTTP Basic authentication on plain HTTP does **not** encrypt credentials; use a trusted network or a secure tunnel. Never expose the server or logger ports to the public internet. Default loopback binding requires no token. No endpoint performs Modbus writes or scanning.

The interface uses the same user-specified ARI dark instrumentation tokens as Emonio Viewer, with independently implemented SOFAR-specific measurement panels and drawers. The reference has a **source-available license restricting company use**; no reference source code is copied. See [visual compatibility](docs/design-compatibility.md), [API](docs/web-api.md), and [architecture](docs/architecture.md).

The history workspace plots available L1/L2/L3 and independently reported TOTAL channels together. Choose AC, PV INTERFACE or BATTERY; AC offers P/Q/U/I/S/PF/f and INVERTER AC/PCC location controls. Unavailable combinations (such as PCC voltage or total current) are disabled, not fabricated. Phase visibility, windows from 30 seconds to 60 minutes, manual Y bounds, keyboard sample navigation, pause, live return and a compact inspector with expandable complete provenance are independent of acquisition. A clicked sample remains pinned until explicitly changed or the measurement/device context changes. Identity colors describe phases; green/yellow signed number colors describe **arithmetic signs only**. Displays round to engineering precision, while original values and exports remain unchanged. The energy panel reports signed E+/E−/net **per visible measured power series** and coverage against the complete requested time interval; it never extrapolates beyond observed samples.

Run offline checks with `python -m pytest -q`; optional Chromium browser tests require `pip install -e '.[browser]'` and `python -m playwright install chromium` (testing only, not runtime). For deliberately bounded, **physical** read-only acceptance, see `python tools/hardware_acceptance.py --help`. Do not run physical acceptance if another workstation owns acquisition.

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
ari-sofar export --device inverter_lab
ari-sofar export --device inverter_lab --raw --format csv
ari-sofar export --device inverter_lab --raw --format jsonl
```

Acquisition is read-only, uses only function code 03, and requests the three tested blocks serially per cycle. `--once` and `--cycles N` are bounded attempts and terminate even when connection establishment fails. `--raw` with `acquire` includes response words in terminal output. Each device resolves and validates its own catalogue; equal values on separate devices are not assumed to have equal semantics.

The database schema is versioned. Schema v5 adds read-only history indexes to schema v4; earlier migrations leave original raw words, signed decoded values, device IDs and timestamps unchanged, with auditable provenance-link metadata repair only. Back up valuable databases before upgrades. See [architecture](docs/architecture.md) for export and migration details.

The tracked laboratory fixture is a sanitized public test copy: its logger serial is replaced, while electrical register words and timestamps are retained. The unmodified original remains local under the ignored `.private-evidence/` directory. The original fixture was included in the already-published v0.1.0 commit; removing it from the current tree does not erase the old public Git object. Repository owners should treat that serial as previously exposed and rotate/assess it as appropriate. Git history is not rewritten automatically.

## Integrity and uncertainty

See [AGENTS.md](AGENTS.md), [measurement integrity](docs/measurement-integrity.md), [architecture](docs/architecture.md), [register validation](docs/register-validation.md), and [hardware evidence](docs/hardware-evidence.md). Register definitions marked candidate or provisional are not validated merely because reads succeeded.
