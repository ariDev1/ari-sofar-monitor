# AGENTS.md

Local-first read-only SOFAR HYD monitor: Python 3.12/aiohttp, SQLite schema v9, vanilla JS UI; transports `solarman_v5`, local `modbus_rtu`, `remote_rtu` via authenticated ARI gateway. Version is in `pyproject.toml`.

## Invariants

- Measurement first; preserve raw words, decoded signs/timestamps/timing/repeats/unusual values/missingness without adjustment or fabrication. Separate raw, decoded and calculated/estimated layers with catalogue/decoder provenance; persist raw before decode; decode/storage failure is not communication failure.
- FC03 read-only only: no writes, broadcasts, scans, unapproved registers, selector writes or device/logger configuration changes. Only reviewed allowlists + capability masks authorize optional reads; a catalogue entry is not authorization.
- Preserve historical causality, physical device/catalogue identities, formulas/signs/units, durability, provenance, retention, backup/restore, API contracts, themes and independent workers. Communication validity, freshness and qualification are distinct; failures never fabricate values and one device failure never stops another.
- Schema v9; migrations must be additive/versioned with evidence-preservation tests (`storage.py`, `backup.py`, `migration_lock.py`). Service owns acquisition once per local channel; browser/WebSocket is query/display only.
- Preserve RS485 20 ms gap, channel/gateway ownership, auth/allowlist, bounded timeouts, quarantine/late-response safeguards and no automatic retries. Inactive interfaces are never polled; no fallback/runtime switching.
- Never commit config/credentials/databases/backups/serials/private network/reports/screenshots; never expose logger/gateway/serial ports publicly; do not copy license-restricted Emonio source.

## Authoritative locations

- `docs/README.md`: topic → source/test map. `docs/architecture.md`: ownership/runtime flow. Topic contracts live in `docs/`.
- `research/`: version-controlled reusable research tools, offline models, methodology, conclusions and workstation sync procedure; detailed findings live in `docs/research/`. Private evidence, firmware binaries/listings and raw measurements remain outside Git.
- Modules: `devices.py` config/interfaces; `runtime.py`+`transport/` reads/construction/ownership/errors; `gateway/` standalone RS485 service; `acquisition*.py`+`scheduling.py`+`identity.py` workers; `catalogue.py`/`decoder.py`/`auxiliary*.py`/`metadata_discovery.py`/`diagnostics.py` domain; `calculations.py`/`derived.py`/`counters.py`/`capability.py`/`evidence*.py` math/views; `storage.py`/`backup.py`/`retention.py` persistence; `web/` API + `web/frontend/` UI; `cli.py`/`chint/` CLI/passive meter.
- Tests in `tests/` are named by subsystem (`test_modbus_rtu*`, `test_remote_rtu*`, `test_flexible_communication*`, `test_acquisition*`, `test_v092_*`, `test_*_browser.py`). Preserve assertions; add focused synthetic coverage.

## Commands

```bash
.venv/bin/python -m pip install -e '.[test,solarman,rtu]'
.venv/bin/python -m pytest -q                         # full suite; only for triggers below
.venv/bin/python -m pytest -q tests/test_modbus_rtu.py tests/test_remote_rtu.py
.venv/bin/python -m compileall -q src tests tools scripts && git diff --check
```

Use isolated temp databases and fake serial/loopback gateway fixtures. Never touch production config/databases/services, real serial ports, inverters/loggers or Omarchy; never restart production services.

## Risk-based testing policy

The full regression suite is not the default for every development task, commit,
push or research deployment. Avoid repeatedly executing the entire suite after
small changes.

Default development workflow:

1. Identify changed files and affected functionality.
2. Select relevant unit, integration and browser tests by subsystem.
3. Include directly affected dependencies and contracts.
4. Run `compileall` where Python/package files are applicable.
5. Run `git diff --check`.
6. Report the selected tests, rationale and results in the final response.

Run the complete regression suite only for:

- Official releases.
- Integration into `main`.
- Major architectural changes.
- Broad cross-cutting changes with uncertain impact.
- Explicit operator requests.

In addition:

- Physical control changes must always receive appropriate safety,
  authorization, transport, restoration and failure-handling regression
  coverage (targeted plus full suite only when the changes are broad/cross-cutting
  or otherwise fall under the triggers above).
- Documentation-only changes do not require Python regression; still check
  `git diff --check` and documentation links where applicable.
- Do not repeat successful tests when neither the relevant source code nor its
  dependencies have changed.
- Do not weaken existing tests, remove coverage, suppress failures or modify
  acceptance criteria to reduce runtime.
- Preserve all existing safety invariants and acceptance criteria.

## Workflow and publication

Inspect `git status`; edit the smallest authoritative module(s); update focused tests and one authoritative doc when a contract changes; apply the risk-based testing policy above and report the selected tests; preserve compatibility wrappers/legacy config.

### Research publication (Git)

- Completed research findings, `docs/research/` updates and reusable research tools/models in `research/` must be committed and pushed to the active research branch (`research/external-energy-management` unless the owner changes it) as part of normal task completion, using descriptive logical commits.
- Research publication and production deployment are independent operations. Committing/pushing research docs or tools does not authorize deployment, service restart, firmware/inverter changes, electrical modification or gateway reconfiguration.
- Research-only changes require appropriate focused validation (for example `bash research/verify_research.sh`, Python compile checks for changed scripts, documentation/link checks and `git diff --check`), not a full application regression suite.
- Before reconciling workstations, back up modified/untracked research documents outside Git, preserve findings from both sides and never force-push or rewrite published history/tags. Review and stage explicit files individually; never blindly stage directories.
- Keep credentials/authorization files/tokens, production configs, private databases, raw experimental evidence, manufacturer firmware binaries/disassembly dumps, personal/device-identifying details and third-party binaries/dependencies outside Git. Follow `research/WORKSTATION_SYNC.md`.

Application code changes retain the safety and publication rules above: local commits only when requested; no merge/tag/re-tag/deployment without owner authorization; never rewrite history/published tags. Historical release reports stay in Git history/tags, not the active tree.
