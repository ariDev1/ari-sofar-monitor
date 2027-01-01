# Archive: December 2026 unpublished development work

> **HISTORICAL, UNVERIFIED DEVELOPMENT WORK — NOT AN ACCEPTED IMPLEMENTATION.**
> This branch preserves draft research, source code, tests and documentation from
> December 2026 local Git stashes. It was not reviewed, accepted or validated
> against the current published architecture, safety boundaries, schema or user
> interface. Do not merge, deploy, restart services from, or otherwise treat this
> branch as production software. Any future reuse requires separate review,
> focused tests, safety review and explicit operator authorization.

## Provenance

- Archival branch: `archive/december-2026-unpublished-work`
- Historical base commit: `41c246d` (`feat: commission ARI remote on/off control`, 2026-12-19)
- Preserved from:
  - `stash@{1}` (`e91dbbeb`, untracked research files before update, tree `4082eef`)
  - `stash@{2}` (`1dd46618`, research local changes before update 2026-12-19)
- `stash@{0}` (`a47f4ac`) was inspected and contained no unique unpublished work
  (its only absent rows were stale values later superseded by the published
  energy-balance correction), so it was not archived here.
- All three stashes remain untouched and were not applied, popped, dropped or
  deleted. This branch is not merged into `feature/history-plot-worker` or any
  published branch.

The base commit is the historical commit on which `stash@{2}` was created. It is
retained unchanged so the preserved development snapshot remains reviewable and
reproducible. Some inherited base-commit text therefore contains references that
already existed in the public repository history; the restored work added by this
archival commit was sanitized as described below.

## Preserved unique work

### Receive-only CHINT capture

- `src/ari_sofar/chint/capture.py`
- `ari-sofar meters capture` CLI wiring in `src/ari_sofar/cli.py`
- `tests/test_chint_capture.py`
- Documentation in `docs/chint-capture-and-three-source-analysis.md` and
  `docs/research/pcc-feedback-path-commissioning-plan.md`

Bounded receive-only capture helper writing timestamped replay-compatible JSONL
plus a raw-chunk sidecar, with read-only source opening, explicit receive-only
confirmation and hard time/frame/byte bounds. Unverified draft hardware workflow.

### Offline three-source comparison

- `src/ari_sofar/three_source.py`
- `ari-sofar meters compare-three-source` CLI wiring in `src/ari_sofar/cli.py`
- `tests/test_three_source.py`
- Documentation in `docs/chint-capture-and-three-source-analysis.md` and
  `docs/research/pcc-feedback-path-commissioning-plan.md`

Offline Emonio/CHINT/SOFAR PCC comparison with explicit clock offsets, phase
mapping uncertainty, CT/PT provenance, aligned statistics and SVG plots.
Unverified draft analysis tooling.

### Data export preflight and enhanced export drawer

- `export_counts` in `src/ari_sofar/evidence_export.py`
- `/api/v1/export/summary` and multi-device selection in `src/ari_sofar/web/routes.py`
- Enhanced export drawer/API wrapper in `src/ari_sofar/web/frontend/` and
  `docs/web-api.md`
- Tests in `tests/test_web.py` and `tests/test_export_reliability_browser.py`

Adds browser-local timezone/DST validation and disclosure, quick export ranges,
pre-download sample/block counts, empty-data blocking, rolling refresh and
multi-installation export scope. The narrower local-time/empty-download repair was
independently published later on the official branches (commit `36e37d1`); this
branch preserves the separate, broader draft implementation, not that accepted
fix.

### EMS strategy preview (manual, not autonomous)

- `src/ari_sofar/web/frontend/js/inverter-control.js`
- `src/ari_sofar/web/frontend/css/control.css`, `layout.css`
- Documentation in `docs/interactive-physical-control.md`
- Browser regression in `tests/test_interactive_control_browser.py`

Adds a local preview that can copy proposed Passive schedule bounds into the
manual draft only, without issuing commands or session/mode changes. Historical
draft UI, never accepted or commissioned for production.

### Draft research corrections and documentation propagation

- `docs/chint-capture-and-three-source-analysis.md`
- `docs/research/pcc-feedback-path-commissioning-plan.md`
- Draft EPS/topology correction edits across several older research and
  integration documents (`docs/home-lab-configuration-comparison.md`,
  `docs/on-grid-transition-research.md`, `docs/chint-integration.md`,
  `docs/chint-physical-integration.md`, `docs/research/ari-labor-regulation-comparison.md`,
  and related research files).

## Research findings already superseded by published documentation

The following findings from the preserved drafts were later published (sometimes
in corrected or expanded form) on `origin/research/external-energy-management`
(`a8226f7` at the time of archival). They are recorded here for historical
provenance and are **not** new unpublished findings:

1. **ARI EPS physically enabled (2026-12-19 LCD observation).** The draft
   correction that stored `0x1029=0` is historical 2026-12-14 data and must not
   be treated as current configuration is published in
   `docs/research/advanced-ems-phase-regulation-investigation.md`,
   `docs/research/pcc-sample-mode-chint-synchronized-comparison-plan.md` §5,
   and correction notices in `docs/research/ari-labor-regulation-comparison.md`.
   The published record also retains Labor's `0x1029=1` as historical pending a
   fresh read. The draft edits still unapplied to some older documents are
   stale-document cleanup only.
2. **Operator-provided Emonio-upstream installation topology.** The draft
   topology note is superseded by the published 2026-12-19 installation-drawing
   and 2026-12-21 topology reconciliation in
   `docs/research/energy-balance-residual-and-regulation-investigation.md` §8.8,
   `docs/research/pcc-sample-mode-chint-synchronized-comparison-plan.md`, and
   the header notice in `docs/research/ari-labor-regulation-comparison.md`.
3. **Labor `0x1060=0` is not proof of a disabled/unused meter.** Some preserved
   draft text still describes Labor `0x1060=0` as "not used". Published
   firmware/documentation analysis supersedes that interpretation: `V112351`
   leaves the `0x1060` response word unpopulated, so raw zero does not establish
   that the PCC meter is disabled, unselected or absent. See the 2026-12-21
   corrections in `docs/research/pcc-sample-mode-chint-synchronized-comparison-plan.md`
   and `docs/research/ari-labor-regulation-comparison.md`.
4. **Fresh read-only `0x1029` probe and synchronized CHINT capture plan.** The
   draft commissioning plan's core correction and measurement approach was
   reworked and expanded in `docs/research/pcc-sample-mode-chint-synchronized-comparison-plan.md`
   §§5, 8. The preserved plan remains historical draft material; some host-
   adapter and combined-probe operational detail may not be reproduced there,
   but is unverified and non-authoritative.
5. **Export local-time/empty-download handling.** The accepted official repair
   was published independently as commit `36e37d1`; the preserved draft export
   drawer includes additional unaccepted UI/API ideas (preflight summary,
   quick ranges, both-installation scope) that remain unpublished.

The receive-only capture utility, offline three-source comparison tooling and
plots, export-summary endpoint/enhanced export UI, and EMS strategy preview
remain unpublished elsewhere on the inspected published branches.

## Sanitization and exclusions

- The operator's personal name in the preserved draft text was replaced with
  "the operator".
- Private evidence path references were removed from `tests/test_three_source.py`,
  along with optional tests that depended on preserved private evidence files.
- Generic `/path/to/private/...` documentation placeholders were changed to
  `/path/to/local/...` in the restored standalone documents.
- No raw measurement captures, private evidence databases, production
  configuration, credentials, tokens, serial numbers or private network details
  were committed from the stashes. Raw captures and private databases must stay
  outside Git.
- The historical base commit `41c246d` was not rewritten; pre-existing public
  history text in inherited files remains as it was in that commit.

## Validation status

This is an archival snapshot, not an accepted change set. It was preserved for
review and history only; no deployment, service restart, device access or
production-software modification was performed. Any targeted checks performed
during archival are noted in the archive commit/report and do not constitute
acceptance or operational verification.
