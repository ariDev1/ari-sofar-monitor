# Repository maintenance and hygiene report

## Baseline and scope

- **Baseline release:** v0.9.2 — Database Performance and Architectural Hardening, released commit `fd3d937a2cb5c731bd6a04edd848d8f48e702651`.
- **Maintenance branch:** `maintenance/post-v0.9.2-repository-cleanup` (local only; no push, merge, tag, deployment or production migration).
- **Scope:** current tracked repository tree only. Git history, existing release tags, untracked operator files, ignored private files and generated artifacts outside the tree are not rewritten or deleted.
- **Application identity:** version remains **0.9.2**, database schema remains **v9**, and all release tags are unchanged.
- **Safety:** no production database, production configuration, production service, serial port, USB/RS485 adapter or physical inverter was accessed or operated. No physical request, Modbus write or RS485 communication occurred. All verification used isolated temporary databases and simulated devices.

## Repository inventory

Baseline tracked inventory: **272 files / 3,819,344 bytes**. The complete per-file baseline classification inventory is retained temporarily at `/tmp/opencode/cleanup/classification.tsv`.

Baseline composition:

| Area | Files | Notes |
|---|---:|---|
| `src/ari_sofar` | 73 | Python application, transport, web backend and packaged frontend |
| `tests` | 60 | Regression, migration, durability, browser and fixture files |
| `docs` | 67 | Current docs, register/acquisition evidence, research and historical reports |
| `benchmarks/v0.9.2` | 27 | Small sanitized machine-readable baseline/candidate/acceptance evidence |
| `tools` | 15 | 7 reproducible benchmark scripts and 8 operator/diagnostic tools |
| `registers` | 14 | Immutable live, historical, auxiliary, CHINT and research catalogues |
| `scripts` | 5 | Reusable offline analysis, fixture and demo scripts |
| `fixtures` + root | 11 | CHINT synthetic fixtures and root package/configuration/start files |

- **Source lines by language (all tracked files):** Python 41,101 lines/129 files; JavaScript 7,754 lines/18 files; CSS 1,037 lines/4 files; Markdown 13,120 lines/72 files.
- **Largest tracked files:** `docs/research/ari-labor-regulation-comparison.md` (202 KB), `benchmarks/v0.9.2/review-summary.json` (118 KB), `CHANGELOG.md` (102 KB), `scripts/analyze_electrical_consistency.py` (100 KB), `src/ari_sofar/web/queries.py` (80 KB).
- **Identical-content duplicates:** none by SHA-256.
- **Tracked generated/private artifacts:** none found (no SQLite databases, WAL/SHM, private configuration, logs, screenshots or caches). Ignored local operator artifacts were left untouched.
- **Sensitive content:** no new credentials, tokens, private network configuration or device serials were found in the current tracked tree. Local absolute user paths in two retained historical docs were sanitized; the existing README historical-exposure note is unchanged.
- **Repository object size:** baseline `.git` measured with `git count-objects -vH` and `du -sh .git`; cleanup does not rewrite history or remove historical objects.

## Removed files

All removals were explicit tracked-file removals after reference analysis. Historical copies remain accessible from the original release tags (indexed in [docs/README.md](README.md)). No register catalogue, migration, API route, active test or package resource was removed.

| File | Current purpose | Replacement | References | Removal rationale | Risk |
|---|---|---|---|---|---|
| `docs/v0.5.0-browser-acceptance.md` | Old synthetic browser acceptance report | `CHANGELOG.md` v0.5.0, tests, `tree/v0.5.0/docs` | README only | Superseded UI acceptance report; no unique semantics | Low |
| `docs/v0.6.0-offline-acceptance.md` | Old CHINT offline acceptance record | `CHANGELOG.md` v0.6.0, `docs/chint-integration.md`, tagged docs | README only | Superseded release acceptance narrative | Low |
| `docs/v0.6.1-ui-acceptance.md` | Old measurement-visibility UI report | `CHANGELOG.md` v0.6.1, `docs/web-api.md`, tagged docs | README only | Historical UI report, current behavior covered by code/tests/docs | Low |
| `docs/v0.6.3-visual-upgrade.md` | Old bars/trend visual report | `CHANGELOG.md` v0.6.3, current frontend/tests, tagged docs | README only | Presentation-only historical report | Low |
| `docs/v0.7.2-workspace-panels.md` | Old collapsible-panel report | `CHANGELOG.md` v0.7.2, `README.md` Focus Mode/workspace behavior, tests | README only | Historical presentation report | Low |
| `docs/v0.7.3-interface-hierarchy.md` | Old interface-hierarchy report | `CHANGELOG.md` v0.7.3, `docs/design-compatibility.md`, tests | README only | Superseded visual refinement report | Low |
| `docs/v0.7.4-emonio-visual-alignment.md` | Old Emonio alignment report | `docs/design-compatibility.md`, `docs/v0.9.0-theme-system.md`, `CHANGELOG.md` v0.7.4 | README only | Superseded by theme-system and licensing reference docs | Low |
| `docs/v0.7.5-measurement-color-language.md` | Old colour-language report | `CHANGELOG.md` v0.7.5, `docs/v0.9.0-theme-system.md`, CSS tokens, tests | README only | Palette rules are current code/tests and theme docs | Low |
| `docs/v0.7.7-performance-optimization.md` | Historical v0.7.7 performance report | `CHANGELOG.md` v0.7.7, `docs/configuration-evidence.md`, `docs/v0.9.2-performance-architecture.md`, tagged docs | README only | Superseded by v0.9.2 benchmarks; schema-v8 index/rollback evidence retained in CHANGELOG | Medium |
| `docs/v0.7.8.1-acquisition-state-ui-correction.md` | Old acquisition-state UI correction report | `CHANGELOG.md` v0.7.8.1, `docs/web-api.md`, `docs/v0.7.8-device-acquisition-control.md` | README only | Root-cause/fix summarized; current controls tested | Low |
| `docs/v0.8.0-focus-mode.md` | Historical Focus Mode design/acceptance report | `README.md` Focus Mode section, `CHANGELOG.md` v0.8.0, browser tests, tagged docs | README only | Current user behavior retained in README; detailed history at tag | Low |
| `docs/v0.8.1-dynamic-focus-geometry.md` | Historical focus-geometry report | `CHANGELOG.md` v0.8.1, CSS/geometry tests, tagged docs | README only | Presentation-only historical report | Low |
| `docs/v0.9.1-implementation-report.md` | Duplicate v0.9.1 implementation summary | `CHANGELOG.md` v0.9.1, `docs/architecture.md`, `docs/v0.9.1-quality-reliability.md` | README only | Duplicate of retained quality/architecture/changelog record | Low |
| `tools/bms_acceptance.py` | One-off BMS physical discovery probe | Production `MetadataDiscovery`/`bms_discovery`, `tests/test_metadata_discovery.py`, `tests/test_battery_metadata.py`; recoverable from tag `v0.9.2` | None in docs/tests/code | Superseded standalone probe; production discovery path is tested and documented | Medium |
| `tools/pcc_source_probe.py` | One-off PCC-source physical probe | Diagnostics `pcc_source` plan, `regulation_research`, `tests/test_regulation_probe.py`; recoverable from tag `v0.9.2` | None in docs/tests/code | Superseded standalone probe; current capability-gated path is tested | Medium |

### Added/consolidated documentation

- Added [docs/README.md](README.md) as a concise topic index linking current documentation, research evidence and historical tagged reports.
- Reduced `README.md` from a long cumulative release narrative to current install/startup/workstation/CLI/integrity documentation, preserving the interpretation limits and symbol legend; `CHANGELOG.md` remains the authoritative release history.
- Updated stale statements about opt-in diagnostics and physical acceptance in `docs/architecture.md`, `docs/firmware-compatibility.md`, `docs/diagnostics-acquisition.md`, `docs/acquisition-plan.md`, `docs/measurement-availability-inventory.md` and `docs/local-information-coverage.md`.
- Removed local absolute user paths from retained historical docs (`docs/research/ari-labor-regulation-comparison.md`, `docs/v0.9.1-quality-reliability.md`).

## Dead code and frontend cleanup

### Python dead code removed

- Unused imports/helpers across `src/ari_sofar` and tools/scripts (`cli.py`, `counters.py`, storage/web/query modules, diagnostics, evidence export, scheduling, CHINT modules, `scripts/analyze_electrical_consistency.py`, `scripts/chint_fixture_builder.py`).
- Unused functions/methods/constants with no callers or dynamic dispatch: `_resolve_config_path`, `_state_fields`, `json_safe`, `latest_internal_mask`, `latest_block`, `latest_session_observations`, `_same_identity_with_cycle`, `TOPOLOGY_READS` (orphaned after removing the one-off probe), `DIAGNOSTIC_CATALOGUE`, `CALCULATED_SCALAR_COLUMNS`, `STATES`, `POLICIES`, `PHASE_ADDRESSES`, `AC_ONLY_NAMES`, `u16`, and one duplicate exception-map literal.
- Removed unused test imports and one unused test-local helper; no test function or assertion was removed. All **617 passing / 6 skipped** regression tests remain.

### Frontend dead code removed

- Removed unused JS wrappers/helpers: `meterSession`, `meterCatalogue`, `history`, `QUANTITY_VAR`, `POWER_POSITIVE`, `POWER_NEGATIVE`, `quantityColor`, `powerSignName`, `counterGapSeconds`, `eligibilityText`, `appendIndicator`, `observationText`, `focusedPanelId`, the unused `linePath` import in `history.js`, the obsolete PCC `matrix-note` rendering chain, legacy `.positive`/`.negative` sign handling, and an unused `dataset.tooltip` fallback.
- Removed dead CSS selectors (`.validation-note`, `.measurement-row .uncertainty`, `.location-heading`, `.plot-legend`, obsolete `.pq-calc-*`/`.pq-warning`, `.history-outside`, `.matrix-note`, `.utility-button > span`) and three unused non-contract custom properties (`--text-control`, `--weight-title`, `--panel-gap`).
- Preserved all test-pinned theme/reference tokens, dynamically constructed classes (for example `internal-${status}`), shared display helpers (`linePath`, `counterIncrements`, `signClass`) and compatibility fallbacks. All 4 CSS files, 19 JS modules, HTML and package resources remain reachable and included.

## Updated ignore rules

`.gitignore` now additionally excludes (without matching any tracked required file):

- SQLite rollback journals and `.db`/`.db3` WAL/SHM sidecars; `*.backup.json`; `*.tmp`.
- Root-level private `/meters.toml` while preserving `fixtures/chint_dtsu666/meters.toml`.
- Local `.env`/credential files, `*.pem`/`*.key` and private diagnostic JSON reports.
- OS/editor metadata and swap/backup files; logs; browser test artifacts; root screenshots and `/docs/screenshots/`.
- Coverage/type-check/test caches and wheel archives.
- Local generated benchmark and diagnostic result directories.

`config.example.toml`, all register catalogues, tracked fixtures, tests and docs remain tracked.

## Before/after metrics

Metrics cover the current tracked tree only; Git history objects are unchanged.

| Metric | Before | After | Difference |
|---|---:|---:|---:|
| Tracked files | 272 | 259 | -13 |
| Tracked file bytes | 3,819,344 | 3,727,352 | -91,992 |
| Python source lines (all tracked `.py`) | 41,101 | 40,792 | -309 |
| JavaScript source lines | 7,754 | 7,689 | -65 |
| CSS source lines | 1,037 | 1,016 | -21 |
| Documentation files (all tracked `.md`) | 72 | 61 | -11 |
| Documentation bytes (all tracked `.md`) | 1,005,288 | 930,075 | -75,213 |
| Test fixtures (`fixtures/**` + `tests/fixtures/**`) | 5 | 5 | 0 |
| Benchmark scripts (`tools/benchmarks/*.py`) | 7 | 7 | 0 |
| Diagnostic/analysis scripts (`tools/*.py` non-benchmark + `scripts/*.py`) | 13 | 11 | -2 |
| Passing regression tests | 617 | 617 | 0 |
| Failed regression tests | 0 | 0 | 0 |

Additional verification: `src/ari_sofar` Python lines reduced from 14,741 to 14,657; the README body was reduced from 483 to 221 lines without removing current operational/security guidance.

## Verification and performance

- **Full regression suite:** **617 passed, 6 skipped, 0 failed** in **541.85 s** on the finalized cleanup tree (isolated temporary databases, simulated devices, no hardware access).
- **Browser acceptance:** **184 collected: 178 passed, 6 skipped, 0 failed** (included in the full suite); all three themes, history/Focus Mode, drawers, diagnostics, sample inspector, device switching and acquisition/chart controls covered.
- **Static/import checks:** Python `compileall` passed; every frontend module passed `node --input-type=module --check`; `git diff --check` passed.
- **Package/install check:** built `ari_sofar_monitor-0.9.2-py3-none-any.whl`; its **78 entries exactly match** the pre-cleanup wheel file list (no missing packaged resource). Installed-wheel imports were tested outside the source directory: package version `0.9.2`, schema constant `9`, all frontend resources present, isolated CLI `status` created a fresh schema-v9 database with all five v9 indexes and `integrity_check=ok`, and isolated installed-wheel HTTP startup returned `/api/v1/version` (`{"version":"0.9.2","api":"v1"}`), index and static JS with `Cache-Control: no-store`.
- **Migration/backup/restore:** existing schema-v8→v9, legacy chains, rollback, concurrent ownership, evidence hashes, FK/integrity and backup/restore tests all pass within the full suite.
- **Representative performance check** (isolated 10k full synthetic dataset, tmpfs; after cleanup vs published v0.9.2 candidate medians):

| Operation | Published v0.9.2 (ms) | After cleanup (ms) |
|---|---:|---:|
| Latest | 2.233 | 2.091 |
| Latest internal | 0.543 | 0.571 |
| Diagnostics | 2.666 | 2.657 |
| Calculated PF 2 min | 13.662 | 13.273 |
| Calculated PF 2 min compact | 13.687 | 13.430 |
| Energy 60 min | 28.344 | 29.330 |
| Storage report | 0.448 | 0.461 |
| Retention plan | 1.565 | 1.575 |

Compact/full payload bytes remain identical to the published baseline (live full 178,029 B / compact 150,803 B; calculated 2 min 265,627 / 117,289 B; calculated 60 min 5,700,959 / 3,110,329 B); differences are within expected sub-millisecond/cache noise.

## Preserved historical resources and deferred decisions

- **Preserved unchanged:** all 14 register catalogues (including historical `sofar_hyd_g3_0_1_0.toml` and research catalogues), calculation formulas/signs/units/phase identities, schema v9 and supported migration chains, backup/restore, transport registry (SOLARMAN v5 only), acquisition and retention behavior, full/compact API contracts and provenance, exports, all three themes, History/Focus Mode, and the complete 617-test regression/browser coverage.
- **No high-risk deletion implemented.** No register catalogue, migration, public API route, installation step or test coverage was removed.
- **Deferred/owner review:** `Store.retention_plan` remains as a compatibility/test-facing query duplicate of `retention.plan_retention`; `web.capability` and CLI runtime wrappers remain for compatibility; `scripts/analyze_ac_evidence.py` remains documented but could later delegate to shared mask/catalogue helpers; `tools/benchmarks/api_probe.py` is retained as part of the published benchmark suite; the HTML `settings-filter` `Internal` option appears to have no matching auxiliary category branch and needs a behavioral decision rather than blind removal; write-only frontend debug dataset attributes and test-pinned generic helpers were retained intentionally.
- **Git/publication boundary:** the maintenance branch is local and unmerged; no tag was moved or created, no push occurred, and v0.9.3 was not started.
