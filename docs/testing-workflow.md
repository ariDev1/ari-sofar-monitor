# Development and testing workflow

Authoritative operational guide for selecting validation after a change.
`AGENTS.md` is the concise entry point; permanent cross-cutting rules are in
[engineering/system-invariants.md](engineering/system-invariants.md). This
document defines the change-to-check mapping, validation levels and approval
boundaries.

## Validation levels and approval

| Level | Command | Scope | Use |
|---|---|---|---|
| 1 — targeted tests | `scripts/test.sh focused [pytest path/node ...]` or `scripts/test.sh targeted <path/node ...>` (focused without args: quick control/config smoke) | Smallest directly affected synthetic tests; no browser or server lifecycle by default; `targeted` rejects empty/selector-less arguments instead of running unrestricted pytest | Mandatory default during development; rerun only directly affected tests after edits |
| 2 — affected-component selector | `ARI_COMPONENT_REGRESSION_APPROVED=1 scripts/test.sh component [--base REF]` (`changed` alias; no-argument `scripts/test.sh` defaults to this selector and refuses without approval) | Changed-file selector: affected subsystem tests, changed frontend component browser files, documentation/research checks and changed-Python compile; architectural changes retain the mandatory control-safety regression set | **Requires explicit operator approval for each run via `ARI_COMPONENT_REGRESSION_APPROVED=1` or `--approve-component-regression`.** Never start automatically from repository guidance or diff scope |
| 3 — full release validation | `ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release` (`full` alias) | Complete pytest regression including all browser suites, using pytest-xdist `--dist loadfile` with conservative workers (default 2, max 4) and a single-run lock | **Requires explicit operator approval for each run** plus the approval variable/flag, and only for the triggers below |

Targeted tests are mandatory by default. The levels are cumulative in
confidence, not in automatic execution: do not run level 2 or 3 without
explicit operator approval; do not run level 3 after every small modification.
Compatibility entry points `fast`, `control`, `targeted`, `unit`, `docs`,
`research`, `changed` and `full` remain available. (`fast`, `control` and
`unit` are explicit targeted suites; `changed`/`full` are approval-gated.)

## Core rules

1. Start with `git status --short` and `git diff --name-only HEAD` (plus
   untracked files). Do not scan the whole repository first.
2. Use the task → authority → tests table in `docs/README.md` to read only the
   mapped source, topic doc and focused tests. Do not re-read documentation
   already read in the same session.
3. Run the smallest sufficient targeted validation for the changed
   functionality:
   ```bash
   scripts/test.sh focused tests/test_ram_first_storage.py
   scripts/test.sh targeted tests/test_interactive_control.py
   ```
   Compile changed Python files when code changed. For documentation-only
   changes run `scripts/test.sh docs` (`git diff --check` + relative-link check)
   only; do not run pytest or Python compile.
4. Before `scripts/test.sh component`, `changed` or no-argument
   `scripts/test.sh`, obtain explicit operator approval for that run; pass that
   approval with `ARI_COMPONENT_REGRESSION_APPROVED=1` or
   `--approve-component-regression` (the runner exits 77 and runs no tests
   otherwise). These selectors inspect changed/staged/unstaged/untracked files
   and run affected subsystem tests, changed-Python compile and
   documentation/research checks; architectural changes retain the mandatory
   control-safety regression set. Without `--base`, files are validated
   against `HEAD`. With `--base REF`, the selector compares against
   `merge-base(REF, HEAD)`, covering committed branch changes plus staged,
   unstaged and untracked changes while excluding the base branch's own later
   commits. The selector remains a valid tool when the operator explicitly
   approves it; it is never the automatic default. `scripts/test.sh targeted`
   requires at least one non-empty test path/node selector and refuses empty
   or selector-less invocations rather than running the unrestricted suite.
5. Before `scripts/test.sh release` or `full`, obtain explicit operator
   approval for that run and use `ARI_FULL_REGRESSION_APPROVED=1` or
   `--approve-full-regression`. Full release validation is reserved for its
   triggers below, refuses concurrent runs, requires `pytest-xdist`, caps
   workers at 4 (default 2 via `PYTEST_WORKERS`) and is never bypassed with
   unrestricted/bare `pytest`, `python -m pytest`, ad-hoc `-n`/`--dist`
   overrides or direct full-suite invocation.
6. Report the selected checks, rationale and results. Do not repeat passing
   tests when neither the relevant source nor its dependencies changed (for
   example do not rerun pytest after a docs-only edit). Rerun only checks
   directly affected by later corrections.
7. Never delete tests, weaken assertions, suppress failures, reduce safety
   coverage or change application behavior to save time.

## Change-to-validation matrix

| Change | Default required validation | Not required / approval-gated escalation |
|---|---|---|
| Read-only investigation / evidence review | None beyond reporting findings; no source changed | Application pytest, browser tests, compile |
| Documentation-only (`AGENTS.md`, `README.md`, `docs/`, `research/**/*.md`) | `scripts/test.sh docs` (`git diff --check` + relative-link check) | pytest, browser tests, Python compile |
| Research model (`research/models/*`) | `scripts/test.sh research` default changed mode: affected deterministic outputs and invariant tests | Application regression suite; unrelated research analyzers |
| Research measurement/firmware analyzer | `scripts/test.sh research` changed mode: affected synthetic test, and affected private-evidence reproduction when the input bundle exists | Other analyzers' private-evidence runs; application regression |
| Research handover/publication or new private evidence | Targeted affected checks during edits; `scripts/test.sh research --all` only when complete research reproduction is actually required (for example private-evidence transfer or full research handover) | Application regression suite |
| UI/frontend component (`src/ari_sofar/web/frontend/`) | Directly affected browser tests via `focused`/`targeted` (plus affected `test_frontend_modules.py`); compile changed Python | Unrelated browser suites; component selector only with explicit operator approval |
| Backend module/API (non-frontend) | Directly affected subsystem unit/integration tests via `focused`/`targeted`; compile changed Python files | Browser tests unless the UI contract or frontend also changed; component selector only with explicit approval |
| Physical inverter control (control/command/gateway/RTU write path) | Directly affected safety, authorization, transport, restoration, recovery and failure-handling tests; compile changed Python | Unrelated UI/research checks; component selector includes the physical-control safety set only when approved; full regression only with approval and trigger |
| Architecture/boundary change (acquisition, storage/migrations, local acquisition, transports, gateway, EMS runtime, core web/API routing) | Directly affected subsystem tests plus relevant control-safety regression tests; compile changed Python | Unrelated browser suites by default; component selector only when approved; full release only with approval and major/broad trigger |
| Shared test/packaging configuration (`tests/conftest.py`, `tests/nav_helpers.py`, `pyproject.toml`) or broad cross-cutting change | Targeted directly affected checks while requesting explicit operator approval | Never automatic; `scripts/test.sh release` only with explicit operator approval |

## Entry points

```bash
scripts/test.sh focused                     # targeted default (no args: quick control/config smoke)
scripts/test.sh focused tests/test_interactive_control.py  # targeted affected test
scripts/test.sh targeted tests/test_interactive_control.py
scripts/test.sh docs                        # docs-only: git diff --check + relative-link check
scripts/test.sh research                    # same as research --changed
scripts/test.sh research --public           # all synthetic research checks
scripts/test.sh research --all              # all public + available private-evidence checks
scripts/test.sh fast                        # compatibility alias: quick control/config smoke
scripts/test.sh control                     # explicit control/auth/physical synthetic subset
scripts/test.sh unit                        # all non-browser pytest files
scripts/test.sh component                   # approval-gated selector (refuses unless approved)
ARI_COMPONENT_REGRESSION_APPROVED=1 scripts/test.sh component  # approved selector
scripts/test.sh component --approve-component-regression --base origin/main  # approved branch selector
scripts/test.sh changed                     # compatibility alias for component (approval required)
scripts/test.sh targeted tests/test_interactive_control.py  # explicit non-empty selector required
ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release  # approval-gated full regression + browser
scripts/test.sh full                        # compatibility alias for release (approval required)
```

When explicitly approved, `scripts/test.sh component` (and `changed`) classifies changed and untracked files:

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
- shared test/packaging configuration requests explicit operator approval for
  release validation because it can affect every suite; the release runner
  refuses unapproved full runs and reports the required approved command; an
  unmapped application module uses direct test references or the architecture
  check instead of unconditionally running the complete release suite.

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
only with explicit operator approval and one of these triggers:

- official releases;
- integration into `main`;
- major architectural changes;
- broad cross-cutting changes with uncertain impact;
- shared test/packaging configuration changes that affect every suite;
- explicit operator requests.

Physical-control and architectural changes keep all directly affected targeted
and mandatory safety coverage; the full release suite is additional only when
they meet one of these triggers and the operator explicitly approves it. The
runner refuses unapproved full runs, refuses concurrent full runs via a
single-run lock, rejects ad-hoc `-n`/`--dist` parallel overrides, requires
pytest-xdist and enforces conservative worker limits (default 2, maximum 4 via
`PYTEST_WORKERS`). Never bypass the runner with unrestricted pytest commands.

## Performance notes

- Browser tests use a shared Chromium instance per pytest worker via
  `tests/conftest.py`, but fixed `wait_for_timeout` values encode animation,
  geometry, freshness and debounce assertions. Do not shorten them without
  evidence tied to the tested behavior; avoid running browser suites for
  backend-only, research-only or documentation changes.
- `scripts/test.sh release` (`full`) requires explicit operator approval and
  `pytest-xdist` (`pip install -e '.[test]'`) and uses `--dist loadfile
  --max-worker-restart=0` with workers controlled by `PYTEST_WORKERS` (default
  2, maximum 4). A lock file prevents accidental concurrent full regression
  runs.
- A complete serial run takes about 13–14 minutes because browser suites create
  fresh service/database fixtures and wait for animation/freshness timing; the
  longest individual browser cases can take ~10–22 s. Use directly affected
  targeted browser tests during iteration and avoid unrelated suites.
- Do not repeat successful focused tests simply because unrelated docs or
  research files changed. Re-run only the checks affected by the later edit.
