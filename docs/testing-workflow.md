# Development and testing workflow

Authoritative operational guide for selecting validation after a change.
`AGENTS.md` is the concise entry point; this document defines the detailed
change-to-check mapping, the three validation levels and the full-regression
boundary.

## Three validation levels

| Level | Command | Scope | Use |
|---|---|---|---|
| 1 — fast focused | `scripts/test.sh focused [pytest path/node ...]` (no args: quick control/config smoke) | Small synthetic/focused test selection; no browser or server lifecycle by default | Inner development loop while iterating on one behavior; rerun only the affected focused test after each edit |
| 2 — affected-component regression | `scripts/test.sh component [--base REF]` (`changed` is a compatibility alias; also the default) | Changed-file selector: affected subsystem tests, changed frontend component browser files, documentation/research checks and changed-Python compile; architectural changes always retain the mandatory control-safety regression set | Normal validation of every working-tree or branch change before commit/handoff |
| 3 — full release validation | `ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release` (`full` is a compatibility alias) | Complete pytest regression including all browser suites, using pytest-xdist `--dist loadfile` with conservative workers (default 2, max 4) and a single-run lock | Official releases, integration into `main`, major architectural changes, broad cross-cutting changes with uncertain impact, or explicit operator request — always with explicit operator approval |

The levels are cumulative in confidence, not in automatic execution: do not
run level 3 after every small modification. Fast focused checks catch the
immediate edit; affected-component checks cover the subsystem contract and
mandatory control safety; full release validation is reserved for its triggers
below. Compatibility entry points `fast`, `control`, `targeted`, `unit`,
`docs`, `research`, `changed` and `full` remain available.

## Core rules

1. Start with `git status --short` and `git diff --name-only HEAD` (plus
   untracked files). Do not scan the whole repository first.
2. Use the task → authority → tests table in `docs/README.md` to read only the
   mapped source, topic doc and focused tests. Do not re-read documentation
   already read in the same session.
3. Run the smallest sufficient validation for the changed functionality:
   ```bash
   scripts/test.sh focused tests/test_ram_first_storage.py  # level 1 during edits
   scripts/test.sh component                  # level 2 default affected-component workflow
   scripts/test.sh component --base origin/main   # branch validation vs base
   ```
   `scripts/test.sh` with no arguments is the same as
   `scripts/test.sh component` (`changed` is a compatibility alias).
   Without `--base`, changed/staged/unstaged files and untracked files are
   validated against `HEAD`. With `--base REF`, the selector compares against
   `merge-base(REF, HEAD)`, so committed branch changes plus staged, unstaged and
   untracked changes are all covered; the base branch's own later commits are
   excluded.
4. Report the selected checks, rationale and results. Do not repeat passing
   tests when neither the relevant source nor its dependencies changed (for
   example do not rerun pytest after a docs-only edit).
5. Never delete tests, weaken assertions, suppress failures, reduce safety
   coverage or change application behavior to save time.
6. Never bypass `scripts/test.sh` with unrestricted/bare `pytest` or
   `python -m pytest` commands, ad-hoc `-n`/`--dist` overrides or direct full
   suite invocation. Full release validation requires explicit operator
   approval (`ARI_FULL_REGRESSION_APPROVED=1` or
   `--approve-full-regression`), refuses concurrent runs, requires
   `pytest-xdist` and caps workers at 4 (default 2 via `PYTEST_WORKERS`).

## Change-to-validation matrix

| Change | Required validation | Not required |
|---|---|---|
| Read-only investigation / evidence review | None beyond reporting findings; no source changed | Application pytest, browser tests, compile |
| Documentation-only (`AGENTS.md`, `README.md`, `docs/`, `research/**/*.md`) | `scripts/test.sh docs` (`git diff --check` + relative-link check) | pytest, browser tests, Python compile |
| Research model (`research/models/*`) | `scripts/test.sh research` default changed mode: affected deterministic outputs and invariant tests | Application regression suite; unrelated research analyzers |
| Research measurement/firmware analyzer | `scripts/test.sh research` changed mode: affected synthetic test, and affected private-evidence reproduction when the input bundle exists | Other analyzers' private-evidence runs; application regression |
| Research handover/publication or new private evidence | Targeted affected checks during edits; `scripts/test.sh research --all` only when complete research reproduction is actually required (for example private-evidence transfer or full research handover) | Application regression suite |
| UI/frontend component (`src/ari_sofar/web/frontend/`) | Affected component browser test files selected by `scripts/test.sh component` (plus `test_frontend_modules.py`) | Unrelated browser suites; full regression unless broad/uncertain |
| Backend module/API (non-frontend) | Affected subsystem unit/integration tests selected by `scripts/test.sh component`; compile of changed Python files | Browser tests unless the UI contract or frontend also changed |
| Physical inverter control (control/command/gateway/RTU write path) | Relevant safety, authorization, transport, restoration, recovery and failure-handling tests; the selector includes the physical-control safety set and changed transport/gateway tests | Unrelated UI/research checks; full regression only for the triggers below |
| Architecture/boundary change (acquisition, storage/migrations, local acquisition, transports, gateway, EMS runtime, core web/API routing) | Affected-component tests plus the mandatory control-safety regression set; full release validation only for major architectural/broad triggers below | Unrelated browser suites by default |
| Shared test/packaging configuration (`tests/conftest.py`, `tests/nav_helpers.py`, `pyproject.toml`) or broad cross-cutting change | Full release validation (`scripts/test.sh release`) | — |

## Entry points

```bash
scripts/test.sh focused                     # level 1: quick control/config smoke (~3 s)
scripts/test.sh focused tests/test_interactive_control.py  # level 1: explicit focused tests
scripts/test.sh component                   # level 2: affected-component regression (default)
scripts/test.sh component --base origin/main
ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release  # level 3: approved full regression + browser
scripts/test.sh docs
scripts/test.sh research                    # same as research --changed
scripts/test.sh research --public           # all synthetic research checks
scripts/test.sh research --all              # all public + available private-evidence checks
scripts/test.sh targeted tests/test_interactive_control.py
scripts/test.sh fast                        # compatibility alias: quick control/config smoke
scripts/test.sh control                     # explicit control/auth/physical synthetic subset
scripts/test.sh unit                        # all non-browser pytest files
scripts/test.sh changed                     # compatibility alias for component
scripts/test.sh full                        # compatibility alias for release
```

`scripts/test.sh component` (and `changed`) classifies changed and untracked files:

- documentation changes run `git diff --check` and `scripts/verify_docs.py`
  (active docs link check; historical `CHANGELOG.md` links to removed release
  reports are excluded);
- research changes run `research/verify_research.sh --changed` (with `--base`
  when branch validation is requested), which selects only affected
  model/analyzer/firmware groups and skips unrelated expensive private-evidence
  reproductions;
- changed Python files are syntax-compiled individually; unchanged trees are
  not recompiled wholesale;
- affected pytest files are selected by subsystem, and changed tests run
  directly; frontend changes select the corresponding browser component tests;
- physical-control source changes select the safety/authorization/transport/
  restoration/failure tests plus the relevant control, command, gateway and
  evidence tests;
- architectural source changes (including core web/API routing, storage,
  acquisition, local acquisition, transports, gateway and EMS runtime) select
  their affected component tests and retain the mandatory control-safety
  regression set without automatically running unrelated browser suites;
- shared test/packaging configuration escalates to release validation because
  it can affect every suite; without explicit operator approval the runner
  refuses and reports the required approved command; an unmapped application
  module uses direct test references or the architecture check instead of
  unconditionally running the complete release suite.

## Research verification modes

`research/verify_research.sh` never contacts a device, service, database or
network. Generated files use a temporary directory.

- `--changed` (default): maps changed/untracked files under `research/` to
  affected checks; add `--base REF` to include committed research changes since
  `merge-base(REF, HEAD)` when validating a branch against its base. Model changes validate model expected output
  and its invariant tests; analyzer changes validate their synthetic test and
  only that analyzer's private-evidence reproduction; unrelated heavy
  preserved-evidence analyses are not run.
- `--public`: all deterministic/synthetic model, inventory, invariant and
  synthetic analyzer checks, including firmware helper tests; no private
  evidence.
- `--all`: all public checks plus every available preserved-evidence
  reproduction. On the current workstation the preserved R/C/Self-use
  analyses make this take roughly two minutes; use it for complete research
  reproduction, not every small edit.
- `--models`, `--measurement`, `--firmware`: explicit group validation when a
  change spans a group or evidence needs a focused recheck.

Private evidence under `.private-evidence/` is optional and outside Git; checks
whose bundles are absent are reported as skipped, not passed.

## Full regression triggers

Run `ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release` (alias `full`)
only for:

- official releases;
- integration into `main`;
- major architectural changes;
- broad cross-cutting changes with uncertain impact;
- shared test/packaging configuration changes that affect every suite;
- explicit operator requests.

Physical-control and architectural changes keep all targeted/mandatory safety
coverage above at level 2; the full release suite is additional only when they
meet one of these triggers as well. The runner refuses unapproved full runs,
refuses concurrent full runs via a single-run lock, rejects ad-hoc `-n`/`--dist`
parallel overrides, requires pytest-xdist and enforces conservative worker
limits (default 2, maximum 4 via `PYTEST_WORKERS`). Never bypass the runner
with unrestricted pytest commands.

## Performance notes

- Browser tests use a shared Chromium instance per pytest worker via
  `tests/conftest.py`, but fixed `wait_for_timeout` values encode animation,
  geometry, freshness and debounce assertions. Do not shorten them without
  evidence tied to the tested behavior; avoid running browser suites for
  backend-only, research-only or documentation changes.
- `scripts/test.sh release` (`full`) requires `pytest-xdist` (`pip install -e
  '.[test]'`) and uses `--dist loadfile --max-worker-restart=0` with workers
  controlled by `PYTEST_WORKERS` (default 2, maximum 4). A lock file prevents
  accidental concurrent full regression runs.
- A complete serial run takes about 13–14 minutes because browser suites create
  fresh service/database fixtures and wait for animation/freshness timing; the
  longest individual browser cases can take ~10–22 s. Keep browser suites at
  affected-component scope and use focused tests during iteration.
- Do not repeat successful focused tests simply because unrelated docs or
  research files changed. Re-run only the checks affected by the later edit.
