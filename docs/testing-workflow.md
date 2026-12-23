# Development and testing workflow

Authoritative operational guide for selecting validation after a change.
`AGENTS.md` is the concise entry point; this document defines the detailed
change-to-check mapping and the full-regression boundary.

## Core rules

1. Start with `git status --short` and `git diff --name-only HEAD` (plus
   untracked files). Do not scan the whole repository first.
2. Use the task → authority → tests table in `docs/README.md` to read only the
   mapped source, topic doc and focused tests. Do not re-read documentation
   already read in the same session.
3. Run the smallest sufficient validation for the changed functionality:
   ```bash
   scripts/test.sh changed          # default changed-file workflow
   scripts/test.sh changed --base origin/main   # branch validation vs base
   ```
   `scripts/test.sh` with no arguments is the same as `scripts/test.sh changed`.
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

## Change-to-validation matrix

| Change | Required validation | Not required |
|---|---|---|
| Read-only investigation / evidence review | None beyond reporting findings; no source changed | Application pytest, browser tests, compile |
| Documentation-only (`AGENTS.md`, `README.md`, `docs/`, `research/**/*.md`) | `scripts/test.sh docs` (`git diff --check` + relative-link check) | pytest, browser tests, Python compile |
| Research model (`research/models/*`) | `scripts/test.sh research` default changed mode: affected deterministic outputs and invariant tests | Application regression suite; unrelated research analyzers |
| Research measurement/firmware analyzer | `scripts/test.sh research` changed mode: affected synthetic test, and affected private-evidence reproduction when the input bundle exists | Other analyzers' private-evidence runs; application regression |
| Research handover/publication or new private evidence | Targeted affected checks during edits; `scripts/test.sh research --all` only when complete research reproduction is actually required (for example private-evidence transfer or full research handover) | Application regression suite |
| UI/frontend component (`src/ari_sofar/web/frontend/`) | Affected component browser test files selected by `scripts/test.sh changed` (plus `test_frontend_modules.py`) | Unrelated browser suites; full regression unless broad/uncertain |
| Backend module/API (non-frontend) | Affected subsystem unit/integration tests selected by `scripts/test.sh changed`; compile of changed Python files | Browser tests unless the UI contract or frontend also changed |
| Physical inverter control (control/command/gateway/RTU write path) | Relevant safety, authorization, transport, restoration, recovery and failure-handling tests; the selector includes the physical-control safety set and changed transport/gateway tests | Unrelated UI/research checks; full regression only for the triggers below |
| Shared test/packaging configuration or broad cross-cutting change | Full regression (`scripts/test.sh full`) | — |

## Entry points

```bash
scripts/test.sh changed
scripts/test.sh docs
scripts/test.sh research                    # same as research --changed
scripts/test.sh research --public           # all synthetic research checks
scripts/test.sh research --all              # all public + available private-evidence checks
scripts/test.sh targeted tests/test_interactive_control.py
scripts/test.sh fast                        # explicit control/config smoke (~3 s)
scripts/test.sh control                     # explicit control/auth/physical synthetic subset
scripts/test.sh unit                        # all non-browser pytest files
scripts/test.sh full                        # complete regression + browser (full triggers only)
```

`scripts/test.sh changed` classifies changed and untracked files:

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
- an unmapped application module, shared test/packaging configuration, or broad
  web API surface conservatively falls back to full regression.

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

Run `scripts/test.sh full` only for:

- official releases;
- integration into `main`;
- major architectural changes;
- broad cross-cutting changes with uncertain impact;
- explicit operator requests.

Physical-control changes keep all targeted safety coverage above; the full
suite is additional only when they meet one of these triggers as well.

## Performance notes

- Browser tests use a shared Chromium instance per pytest worker via
  `tests/conftest.py`, but fixed `wait_for_timeout` values encode animation,
  geometry, freshness and debounce assertions. Do not shorten them without
  evidence tied to the tested behavior; avoid running browser suites for
  backend-only, research-only or documentation changes.
- `scripts/test.sh full` uses `pytest-xdist` with `--dist loadfile` when
  installed (`pip install -e '.[test]'`); otherwise it runs serially.
- Do not repeat successful focused tests simply because unrelated docs or
  research files changed. Re-run only the checks affected by the later edit.
