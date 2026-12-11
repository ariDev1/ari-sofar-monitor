# ARI SOFAR Monitor

Version 0.1.2 is a local-first, read-only acquisition and research foundation. Raw response blocks are committed before decoding; decoded evidence references its block and carries per-device catalogue and decoder provenance. No GUI or cloud integration is included.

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
ari-sofar export --device inverter_lab --raw --format csv
ari-sofar export --device inverter_lab --raw --format jsonl
```

Acquisition is read-only, uses only function code 03, and requests the three tested blocks serially per cycle. `--once` and `--cycles N` are bounded attempts and terminate even when connection establishment fails. `--raw` with `acquire` includes response words in terminal output. Each device resolves and validates its own catalogue; equal values on separate devices are not assumed to have equal semantics.

The database schema is versioned. Opening a schema-v1/v2/v3 database runs additive transactions which leave original raw words, signed decoded values, device IDs and timestamps unchanged; schema v4 audits and repairs only provenance-link metadata. Back up valuable databases before upgrades. See [architecture](docs/architecture.md) for export and migration details.

The tracked laboratory fixture is a sanitized public test copy: its logger serial is replaced, while electrical register words and timestamps are retained. The unmodified original remains local under the ignored `.private-evidence/` directory. The original fixture was included in the already-published v0.1.0 commit; removing it from the current tree does not erase the old public Git object. Repository owners should treat that serial as previously exposed and rotate/assess it as appropriate. Git history is not rewritten automatically.

## Integrity and uncertainty

See [AGENTS.md](AGENTS.md), [measurement integrity](docs/measurement-integrity.md), [architecture](docs/architecture.md), [register validation](docs/register-validation.md), and [hardware evidence](docs/hardware-evidence.md). Register definitions marked candidate or provisional are not validated merely because reads succeeded.
