# AGENTS.md

Local-first SOFAR HYD monitor: Python 3.12/aiohttp, SQLite schema v9, vanilla JS UI; transports `solarman_v5`, local `modbus_rtu`, `remote_rtu` via authenticated ARI gateway. Version is in `pyproject.toml`.

## System boundary: read-only acquisition vs physical control

- **Read-only acquisition is the default and remains FC03-only.** Acquisition, periodic diagnostics/metadata, CHINT passive capture, the browser/API query views and the EMS research runtime never write to an inverter or logger. No broadcasts, scans, selector writes, unapproved registers or device/logger configuration changes are added to those paths. Only reviewed allowlists + capability masks authorize optional reads; a catalogue entry is not authorization.
- **Independently authorized physical inverter control is a separate, opt-in path.** It requires explicit per-device configuration, a commissioned command-specific profile, active verified `remote_rtu` transport, owner-only short-lived physical authorization, separate gateway write rules/tokens, fresh preflight evidence, acquisition pause/drain, reviewed scope binding, immediate FC03 readback and hash-chained audit/restoration/recovery obligations. SOLARMAN v5 is never a write transport; there is no generic register write or unrestricted gateway endpoint. Physical commands never retry automatically and remain forbidden unless every gate is satisfied. Read-only state/review/preflight APIs remain safe to query without granting authority.
- **Experimental EMS/Passive research** (`ems/`, `ems_research.py`) remains shadow/simulation/read-only with a separate database; it does not authorize or autonomously perform physical control. Historical research documents and findings under `docs/research/` remain preserved as evidence, including superseded phases.

## Invariants

- Measurement first; preserve raw words, decoded signs/timestamps/timing/repeats/unusual values/missingness without adjustment or fabrication. Separate raw, decoded and calculated/estimated layers with catalogue/decoder provenance; persist raw before decode; decode/storage failure is not communication failure.
- Preserve historical causality, physical device/catalogue identities, formulas/signs/units, durability, provenance, retention, backup/restore, API contracts, themes and independent workers. Communication validity, freshness and qualification are distinct; failures never fabricate values and one device failure never stops another.
- Schema v9; migrations must be additive/versioned with evidence-preservation tests (`storage.py`, `backup.py`, `migration_lock.py`). Service owns acquisition once per local channel; browser/WebSocket is query/display only except explicit operator-authorized physical-control requests through the bound control API/command gateway.
- Preserve RS485 20 ms gap, channel/gateway ownership, auth/allowlist, bounded timeouts, quarantine/late-response safeguards and no automatic retries. Inactive interfaces are never polled; no fallback/runtime switching.
- Physical-control safety is non-negotiable: do not weaken authorization/session/review/apply binding, per-device locks, safe shutdown, dispatch revalidation, restoration obligations, recovery capture durability, immediate readback, no-retry or audit-chain integrity. Never change register definitions, limits, command policies, authorization requirements or device permissions without separate explicit approval.
- Do not open real serial ports, gateways, inverters/loggers, production databases/configs, or deploy/restart services during development or testing. Use synthetic temp databases and fake/loopback fixtures only.
- Never commit config/credentials/databases/backups/serials/private network/reports/screenshots; never expose logger/gateway/serial ports publicly; do not copy license-restricted Emonio source.

## Authoritative locations

- `docs/README.md`: topic → source/test map. `docs/architecture.md`: ownership/runtime flow and the read-only/physical-control boundary. Topic contracts live in `docs/`.
- `research/`: version-controlled reusable research tools, offline models, methodology, conclusions and workstation sync procedure; detailed findings live in `docs/research/`. Private evidence, firmware binaries/listings and raw measurements remain outside Git.
- Modules: `devices.py` config/interfaces; `runtime.py`+`transport/` reads/construction/ownership/errors and guarded write primitives; `gateway/` standalone read-only RS485 service and optional exact-rule command mode; `acquisition*.py`+`scheduling.py`+`identity.py` workers; `catalogue.py`/`decoder.py`/`auxiliary*.py`/`metadata_discovery.py`/`diagnostics.py` domain; `calculations.py`/`derived.py`/`counters.py`/`capability.py`/`evidence*.py` math/views; `storage.py`/`backup.py`/`retention.py`/`migration_lock.py` persistence; `control/` audit, readiness, parameter/evidence catalogues, Activity/System Log and interactive control orchestration; `command/` restricted physical command policy/planning/preflight/gateway client/recovery; `web/` API + `web/frontend/` UI; `cli.py`/`chint/` CLI/passive meter; `tools/` benchmarks and offline research utilities.
- Tests in `tests/` are named by subsystem (`test_modbus_rtu*`, `test_remote_rtu*`, `test_flexible_communication*`, `test_acquisition*`, `test_control_*`, `test_interactive_control*`, `test_unbalanced_support_physical*`, `test_v092_*`, `test_*_browser.py`). Preserve assertions; add focused synthetic coverage.

## Commands

```bash
.venv/bin/python -m pip install -e '.[test,solarman,rtu]'
scripts/test.sh focused [pytest args]       # level 1: fast focused tests (default: control/config smoke ~3 s)
scripts/test.sh component                   # level 2 default: affected-component regression from changed files
scripts/test.sh component --base origin/main  # branch validation incl. committed changes
scripts/test.sh release                     # level 3: full regression + browser; requires explicit operator approval below
scripts/test.sh changed                     # compatibility alias for component
scripts/test.sh docs                        # docs-only: git diff --check + relative-link check
scripts/test.sh research                    # affected research checks; --all/--public/--models/--measurement/--firmware
scripts/test.sh targeted tests/test_modbus_rtu.py tests/test_remote_rtu.py
scripts/test.sh fast                        # compatibility alias: control/config smoke subset (~3 s)
scripts/test.sh control                     # explicit control/auth/physical synthetic suite (~50 s)
scripts/test.sh full                        # compatibility alias for release (approval required)
```

Use isolated temp databases and fake serial/loopback gateway fixtures. Never touch production config/databases/services, real serial ports, inverters/loggers or Omarchy; never restart production services.

## Risk-based testing policy

Three validation levels are established in `scripts/test.sh` and
`docs/testing-workflow.md`:

1. **Fast focused** (`scripts/test.sh focused [pytest args]`): quick targeted
   tests or the default control/config smoke subset for the inner edit loop.
2. **Affected-component regression** (`scripts/test.sh component [--base REF]`,
   default and alias `changed`): inspects `git diff HEAD` plus untracked files,
   compiles only changed Python files, runs relevant documentation/research
   checks, and selects affected subsystem/component tests. Architectural
   changes retain the mandatory control-safety regression set, but do not
   automatically run unrelated browser suites or the full release suite.
3. **Full release validation** (`ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh
   release`, alias `full`): complete regression + browser suite only for the
   explicit triggers below AND only with explicit operator approval. The runner
   refuses unapproved runs, enforces a single-run lock, requires pytest-xdist
   and caps workers (default 2, maximum 4 via `PYTEST_WORKERS`).

Do not bypass the approved test runner with bare/unrestricted `pytest` or
`python -m pytest` commands, ad-hoc `-n`/`--dist` overrides, or direct
full-suite invocations. Use `scripts/test.sh focused` during edits and
`scripts/test.sh component` for affected-component validation. Do not
repeatedly execute the entire suite after small changes, and do not start an
unrelated full suite to validate a focused edit. Start with
`git status --short` and `git diff --name-only HEAD`. Use the task → authority →
tests map in `docs/README.md` and read only the mapped source, topic doc and
focused tests; do not scan all docs/tests or re-read docs already read in the
same session. See `docs/testing-workflow.md` for the change-to-check matrix.

Default development workflow:

1. Identify changed files and affected functionality.
2. Run focused tests during edits, then `scripts/test.sh component` (or select
   the smallest sufficient subset with `scripts/test.sh focused/targeted`,
   `docs` or `research`) for the affected component.
3. Include directly affected dependencies and contracts; run affected browser
   component tests only when UI/frontend changed; architectural changes keep
   mandatory control-safety coverage.
4. Compile changed Python files and run `git diff --check` where applicable.
5. Report the selected checks, rationale and results in the final response.

Specific change classes:

- Read-only investigations require no application regression when no code
  changed.
- Documentation-only changes require `scripts/test.sh docs` (`git diff --check`
  and relative-link consistency); no pytest or Python compile.
- Research model changes validate the affected model reproduction and invariant
  tests plus directly affected dependencies via `scripts/test.sh research`
  (default changed-selection; use `--public`/`--all` only when complete
  reproduction is actually required).
- Research-only changes do not require the application regression suite. A
  normal research edit runs only affected research groups; unrelated expensive
  preserved-evidence analyses are skipped.
- UI changes validate the affected browser components selected for the changed
  frontend files; backend-only changes do not need browser suites.
- Physical control changes must always retain all relevant safety,
  authorization, transport, restoration and failure-handling regression
  coverage; architectural changes also retain the mandatory control-safety
  regression set in component validation, with full release validation
  additional only for the triggers below.
- Do not repeat successful tests when neither the relevant source code nor its
  dependencies have changed (including when later edits are docs-only).
- Do not weaken existing tests, remove coverage, suppress failures or modify
  acceptance criteria to reduce runtime. Preserve all existing safety
  invariants and acceptance criteria.

Run the complete regression suite (`ARI_FULL_REGRESSION_APPROVED=1
scripts/test.sh release`, alias `full`) only for:

- Official releases.
- Integration into `main`.
- Major architectural changes.
- Broad cross-cutting changes with uncertain impact.
- Shared test/packaging configuration changes affecting every suite.
- Explicit operator requests.

The runner enforces explicit operator approval, refuses concurrent full runs,
requires pytest-xdist, uses `--dist loadfile` with conservative workers
(default 2, maximum 4) and preserves mandatory control-safety regression
coverage in component validation. Never bypass it with unrestricted pytest
commands.

## Workflow and publication

Inspect `git status`; edit the smallest authoritative module(s); update focused tests and one authoritative doc when a contract changes; apply the risk-based testing policy above and report the selected checks; preserve compatibility wrappers/legacy config.

### Research publication (Git)

- Completed research findings, `docs/research/` updates and reusable research tools/models in `research/` must be committed and pushed to the active research branch (`research/external-energy-management` unless the owner changes it) as part of normal task completion, using descriptive logical commits.
- Research publication and production deployment are independent operations. Committing/pushing research docs or tools does not authorize deployment, service restart, firmware/inverter changes, electrical modification or gateway reconfiguration.
- Research-only changes require appropriate focused validation (`bash research/verify_research.sh` defaults to affected changed-file checks; use `--all` only for complete research reproduction, plus changed-script compile/link checks and `git diff --check`), not a full application regression suite.
- Before reconciling workstations, back up modified/untracked research documents outside Git, preserve findings from both sides and never force-push or rewrite published history/tags. Review and stage explicit files individually; never blindly stage directories.
- Keep credentials/authorization files/tokens, production configs, private databases, raw experimental evidence, manufacturer firmware binaries/disassembly dumps, personal/device-identifying details and third-party binaries/dependencies outside Git. Follow `research/WORKSTATION_SYNC.md`.

Application code changes retain the safety and publication rules above: local commits only when requested; no merge/tag/re-tag/deployment without owner authorization; never rewrite history/published tags. Historical release reports stay in Git history/tags, not the active tree.
