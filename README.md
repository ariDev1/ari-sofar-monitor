# ARI SOFAR Monitor

Version 0.1.0 is a local-first, read-only acquisition and research foundation. It preserves raw register words and signed decoded quantities without imposing a solar-production interpretation. No GUI or cloud integration is included.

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
```

Acquisition is read-only, uses only function code 03, and requests the three tested blocks serially per cycle. Use `--raw` with `acquire` to include hexadecimal-addressed raw words in terminal output.

## Integrity and uncertainty

See [AGENTS.md](AGENTS.md), [measurement integrity](docs/measurement-integrity.md), [architecture](docs/architecture.md), [register validation](docs/register-validation.md), and [hardware evidence](docs/hardware-evidence.md). Register definitions marked candidate or provisional are not validated merely because reads succeeded.
