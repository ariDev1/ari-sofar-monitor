# AGENTS.md

Local-first SOFAR HYD monitor: Python 3.12/aiohttp, SQLite schema v9, vanilla JS UI; transports `solarman_v5`, local `modbus_rtu`, `remote_rtu` via authenticated ARI gateway. Version is in `pyproject.toml`.

Permanent cross-cutting safety, ownership, restoration, recovery, measurement,
firmware, energy, lightweight-operation and deployment invariants are in
[docs/engineering/system-invariants.md](docs/engineering/system-invariants.md).

## Permanent engineering and development rules

- Preserve working functionality, architecture and existing safety boundaries; make minimal, scoped changes.
- Reproduce defects with a focused synthetic regression test before correcting them. Every confirmed incident requires a relevant regression test.
- Targeted tests are mandatory by default. `scripts/test.sh component` and `full`/`release` require explicit operator approval; do not start them automatically based on repository guidance or a broad diff.
- Never repeat successful tests when neither relevant source nor dependencies changed. Documentation-only changes require `scripts/test.sh docs` and `git diff --check` only.
- Distinguish **implemented**, **tested**, **deployed** and **operationally verified** status precisely in docs and reports.
- Never access `/mnt` for backups, evidence, cleanup, temporary files or any purpose; use approved temporary paths outside the repository.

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
- Do not open real serial ports, gateways, inverters/loggers, production databases/configs, or deploy/restart services during development or testing. Use synthetic temp databases and fake/loopback fixtures only. Never access `/mnt`.
- Never commit config/credentials/databases/backups/serials/private network/reports/screenshots; never expose logger/gateway/serial ports publicly; do not copy license-restricted Emonio source.

## Authoritative locations

- `docs/README.md`: topic → source/test map. `docs/architecture.md`: ownership/runtime flow and the read-only/physical-control boundary. Topic contracts live in `docs/`.
- `research/`: version-controlled reusable research tools, offline models, methodology, conclusions and workstation sync procedure; detailed findings live in `docs/research/`. Private evidence, firmware binaries/listings and raw measurements remain outside Git.
- Modules: `devices.py` config/interfaces; `runtime.py`+`transport/` reads/construction/ownership/errors and guarded write primitives; `gateway/` standalone read-only RS485 service and optional exact-rule command mode; `acquisition*.py`+`scheduling.py`+`identity.py` workers; `catalogue.py`/`decoder.py`/`auxiliary*.py`/`metadata_discovery.py`/`diagnostics.py` domain; `calculations.py`/`derived.py`/`counters.py`/`capability.py`/`evidence*.py` math/views; `storage.py`/`backup.py`/`retention.py`/`migration_lock.py` persistence; `control/` audit, readiness, parameter/evidence catalogues, Activity/System Log and interactive control orchestration; `command/` restricted physical command policy/planning/preflight/gateway client/recovery; `web/` API + `web/frontend/` UI; `cli.py`/`chint/` CLI/passive meter; `tools/` benchmarks and offline research utilities.
- Tests in `tests/` are named by subsystem (`test_modbus_rtu*`, `test_remote_rtu*`, `test_flexible_communication*`, `test_acquisition*`, `test_control_*`, `test_interactive_control*`, `test_unbalanced_support_physical*`, `test_v092_*`, `test_*_browser.py`). Preserve assertions; add focused synthetic coverage.

## Commands

```bash
.venv/bin/python -m pip install -e '.[test,solarman,rtu]'
scripts/test.sh focused [pytest args]       # targeted tests; mandatory default during development
scripts/test.sh targeted tests/test_modbus_rtu.py tests/test_remote_rtu.py
scripts/test.sh docs                        # docs-only: git diff --check + relative-link check
scripts/test.sh research                    # affected research checks; --all/--public/--models/--measurement/--firmware
scripts/test.sh component                   # affected-component selector; REQUIRES explicit operator approval
scripts/test.sh component --base origin/main  # branch selector when approved
scripts/test.sh changed                     # compatibility alias for component (approval required)
scripts/test.sh release                     # full regression + browser; REQUIRES explicit operator approval
scripts/test.sh full                        # compatibility alias for release (approval required)
scripts/test.sh fast                        # compatibility alias: control/config smoke subset
scripts/test.sh control                     # explicit control/auth/physical synthetic suite
```

Use isolated temp databases and fake serial/loopback gateway fixtures. Never touch production config/databases/services, real serial ports, inverters/loggers or Omarchy; never restart production services.

## Engineering and testing policy

Targeted testing is mandatory by default. Use `scripts/test.sh focused` or
`scripts/test.sh targeted` for the smallest directly affected tests, compile
changed Python files, and report selected checks, rationale and results. Start
with `git status --short` and `git diff --name-only HEAD`; use the task →
authority → tests map in `docs/README.md` and read only mapped source, topic
docs and focused tests. Do not scan all docs/tests or re-read docs already read
in the same session. See `docs/testing-workflow.md` for the detailed matrix.

- **Approval-gated selectors:** `scripts/test.sh component` (including
  `changed` and no-argument `scripts/test.sh`) and `scripts/test.sh full` /
  `release` require explicit operator approval for each run. Never start them
  automatically because a diff is broad, architectural, shared-config or
  covered by repository guidelines. `release` also requires
  `ARI_FULL_REGRESSION_APPROVED=1` or `--approve-full-regression`; never bypass
  the runner with unrestricted pytest, ad-hoc `-n`/`--dist` or direct full-suite
  invocations.
- **Documentation-only:** run `scripts/test.sh docs` (`git diff --check` +
  relative-link check) only; no pytest or Python compile.
- **Read-only investigation with no code change:** report findings; no
  application regression.
- **Code changes:** reproduce a confirmed defect with a focused synthetic
  regression test, make minimal scoped changes, run directly affected tests and
  compile changed Python. Preserve assertions/safety coverage; never delete
  tests, weaken checks, suppress failures or alter acceptance criteria.
- **Specific scope:** UI changes need directly affected browser/component tests;
  backend changes need their subsystem tests; physical-control changes retain
  directly affected safety, authorization, transport, restoration, recovery and
  failure tests; architectural/boundary changes retain directly affected
  control-safety tests. Research changes use `scripts/test.sh research` for
  affected checks only; `--all` only when complete reproduction is required.
- **No redundant reruns:** after successful tests, rerun only checks directly
  affected by later corrections; docs-only edits do not require pytest.
- **Escalation:** component/full regression is never automatic. The operator
  may explicitly approve it when appropriate; full release triggers are
  official releases, integration into `main`, major architectural or broad
  uncertain changes, shared test/packaging configuration, or explicit operator
  request.

Default development workflow:

1. Identify changed files, affected functionality and the mapped contract/tests.
2. Reproduce confirmed defects with a focused synthetic test; make the smallest
   scoped implementation change.
3. Run targeted affected tests and compile changed Python files. Run
   `scripts/test.sh docs` only for documentation-only changes.
4. Ask for explicit operator approval before any component or full regression.
5. Report selected checks, rationale, results and exact implemented/tested/
   deployed/operationally verified status.

## Workflow and publication

Inspect `git status`; edit the smallest authoritative module(s); update focused tests and one authoritative doc when a contract changes; apply the engineering and testing policy above and report the selected checks; preserve compatibility wrappers/legacy config.

### Research publication (Git)

- Completed research findings, `docs/research/` updates and reusable research tools/models in `research/` must be committed and pushed to the active research branch (`research/external-energy-management` unless the owner changes it) as part of normal task completion, using descriptive logical commits.
- Research publication and production deployment are independent operations. Committing/pushing research docs or tools does not authorize deployment, service restart, firmware/inverter changes, electrical modification or gateway reconfiguration.
- Research-only changes require appropriate focused validation (`bash research/verify_research.sh` defaults to affected changed-file checks; use `--all` only for complete research reproduction, plus changed-script compile/link checks and `git diff --check`), not a full application regression suite.
- Before reconciling workstations, back up modified/untracked research documents outside Git, preserve findings from both sides and never force-push or rewrite published history/tags. Review and stage explicit files individually; never blindly stage directories.
- Keep credentials/authorization files/tokens, production configs, private databases, raw experimental evidence, manufacturer firmware binaries/disassembly dumps, personal/device-identifying details and third-party binaries/dependencies outside Git. Follow `research/WORKSTATION_SYNC.md`.

Application code changes retain the safety and publication rules above: local commits only when requested; no merge/tag/re-tag/deployment without owner authorization; never rewrite history/published tags. Historical release reports stay in Git history/tags, not the active tree.
