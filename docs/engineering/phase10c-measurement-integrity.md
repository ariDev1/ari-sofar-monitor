# Phase 10C measurement integrity and remaining verification

Status: **isolated implementation and verification work on branch
`phase10c/measurement-integrity`**, 2026-12-28 UTC. Production deployment,
service restarts, physical writes, ownership handovers, EMS operating-state
changes, gateway/acquisition configuration changes and database maintenance
were **not** performed. The Phase 10B 24 h endurance candidate `5ed237e` and its
evidence remain frozen and untouched.

Related records:

- [Phase 10B independent verification](phase10b-readiness-verification.md)
- [Deployed component revisions](../deployment-revisions.md)
- [Energy accounting contract](../reliability/energy-accounting-contract.md)
- [Phase 10 performance and reliability](phase10-performance-reliability.md)

## 1. Energy integration failures — exact root cause

The two failing tests in `tests/test_numerical_reference_phase8_2b.py` are
**correct**. The shared numerical mathematics
(`segment_directional_energy_wh`, `accumulate_energy_samples`,
`prepare_channel_records`) is also correct and matched an independent exact
`fractions.Fraction` reference to `<1e-12` for constant positive/negative/zero
power, ramps, zero crossings, irregular intervals and the analytical
`+100 W 30 min` / `-100 W 30 min` instantaneous-transition case
(`E+ = 50 Wh`, `E- magnitude = 50 Wh`, net `0 Wh`).

The defect is a state-machine regression in `EnergyIntegrator` introduced by
commit `980286c` (`fix(acquisition): preserve energy, PCU and transport
integrity`, 2026-12-28 15:55:29 +0100):

1. **Normal rollback (`dt < 0`)** cleared `last_sample_at`/`last_source_value`
   and popped `_integrated_until[source_name]`. The rollback sample was lost as
   a baseline and the next forward interval was treated as a fresh first
   baseline instead of integrating new time:
   - `tests/test_numerical_reference_phase8_2b.py::test_reference_clock_rollback_and_forward_never_negative_or_bridged`
     expected `0.111111111111 Wh` (4 s at 100 W), obtained
     `0.055555555556 Wh` (2 s: post-rollback interval dropped).
   - `test_reference_rollback_overlap_and_disjoint_merge_last_value` expected
     `0.083333333333 Wh` (3 s union), obtained `0.055555555556 Wh` (2 s).
2. **Normal fully-covered replay (`clipped is None`)** popped the integrated
   watermark while still advancing the baseline, allowing a later segment past
   the old watermark to double-count overlap (probe `0,2,1,1.5,3` at 100 W:
   `3.5 s` instead of `3.0 s`).
3. **PCU `clipped is None`** popped the watermark and cleared the baseline,
   under-counting covered replays and diverging from normal counters
   (`0,2,1,1.5,3`: `2 s` instead of `3 s`).
4. **Legacy `LocalAcquisitionRecorder`** changed rollback from retaining the
   covered baseline (`keep_baseline = True`) to `clear_baseline = True`,
   dropping the first post-rollback interval in derived research-session
   energy counters (`recorder.py`).

Specification status: the prose contract was under-specified for
rollback-then-forward clipping and replay-below-watermark semantics; the
original Phase 8.2B reference tests encoded the intended union-of-coverage
behavior. The [energy accounting contract](../reliability/energy-accounting-contract.md)
now states the rollback, watermark, replay and cross-minute reset rules
explicitly. The cross-minute rollback `_integrated_until.clear()` is retained:
finalized minute/channel rows remain tombstoned, while clearing the stale
future watermark lets a disjoint earlier unseen timeline integrate normally.

The Phase 10B report classified these failures as pre-existing relative to
deployed `08c3f8a` because both `08c3f8a` and Phase 10 baseline `38a1bd7`
descend from `980286c`; Phase 10C identifies the actual regression commit.

## 2. Consumers and independent integration mechanisms

| Path | Implementation | Shared with `EnergyIntegrator`? |
|---|---|---|
| Directional math/API summary accumulation | `energy_accounting.py` | Shared numerical policy; correct |
| RAM-first live/persisted energy | `EnergyIntegrator` + `SummaryStore` (`ram_first.py`) | Uses shared math; rollback/watermark state machine regressed at `980286c`, corrected here |
| Legacy recorder and operator/research session derived counters | `LocalAcquisitionRecorder` (`recorder.py`) | Independent SQLite continuity state using shared `segment_directional_energy_wh`; rollback baseline restoration corrected here |
| Legacy/Labor raw-energy query and CHINT comparison | `calculations.integrate_signed_energy` | Independent; rejects descending timestamps |
| Interactive control research-policy energy budgets | `control/research_policy.py`, `control/interactive.py` | Independent trapezoidal integration, 15 s gap |
| Historical EN-07 analyzer | `research/measurement/historical_energy_integrity.py` | Independent Decimal/trapezoid analyzer |
| Battery Energy Balance / `/energy` API | `web/energy_balance.py`, `web/routes.py` → `accumulate_energy_samples` | Shared post-integration aggregation; does not rerun live integration |

All directional channels were verified against the shared policy: inverter AC
total/L1/L2/L3, PCC import/export/net total/L1/L2/L3, AC LOAD/EPS total/L1/L2/L3,
battery charge/discharge/net, PV1/PV2/PV total, and PCU module
charge/discharge/net. Phase counters are independent of reported total channels;
a differing total is never reconstructed by summing phases. Unsigned PV negative
values are invalid/gaps, not negative energy. API signed values remain
`positive_kwh >= 0`, `negative_kwh <= 0`, `net_kwh = positive_kwh + negative_kwh`.
Duplicates, conflicts, missing sources, gaps, restarts/checkpoints, partial
coverage, boundary interpolation, overlapping summary windows, device/module
switching and summary persistence are covered by existing and new tests.

## 3. Implemented numerical corrections

- `src/ari_sofar/local_acquisition/ram_first.py`
  - restore rollback baseline rebasing and watermark retention for normal
    counters (`dt < 0`);
  - retain watermark on fully-covered replay (`clipped is None`) for normal and
    PCU paths while advancing continuity baseline;
  - retain intentional cross-minute watermark reset with tombstoned frames;
  - keep the PCU finalized-minute locking/sealing fix from `980286c`.
- `src/ari_sofar/local_acquisition/recorder.py`
  - restore `keep_baseline = True` on clock rollback so the next forward
    interval is not dropped and overlaps are not double-counted.
- `docs/reliability/energy-accounting-contract.md`
  - explicitly document rollback, overlap, watermark clipping, cross-minute
    reset and legacy-recorder behavior.

Known limitation retained: the legacy `LocalAcquisitionRecorder` remains an
independent continuity implementation without minute tombstones; a future
schema-additive watermark/tombstone or unification with `EnergyIntegrator` is
recommended before relying on legacy/session integrated energy under
cross-minute clock resets.

## 4. Historical research impact

**No published historical electrical research result requires recalculation.**
The defect was introduced at `980286c` (2026-12-28 14:55:29 UTC). Preserved
historical evidence bundles predate it; deployed Omarchy and Toshiba/Labor
acquisition owners are at `73dc63c`/`f66170e` (older than `980286c`), and the
deployed Workstation Viewer (`08c3f8a`) does not execute `EnergyIntegrator`,
using unchanged `accumulate_energy_samples` over summaries from older owners.
Documented research conclusions (Labor sustained energy balance, ~16.5 W
residual, passive reproduction, dual-PCU EN-07 `23.546 Wh` corrected result,
etc.) used independent offline analyzers or raw/counter evidence and are
unaffected. Overlapping preserved Labor cross-source duplicates were already
deduplicated by `cycle_id` in the offline analyzer, not by the production
integrator.

Conditional only: if an undocumented dataset was produced by
`EnergyIntegrator`/`LocalAcquisitionRecorder` at revision `>= 980286c` with
out-of-order/rollback/overlapping timestamps, recompute it from raw evidence
with the independent analyzer. No production clock rollback/out-of-order event
was evidenced in read-only inspection. The dual-PCU `24.993` vs `24.270` vs
`23.546 Wh` discrepancy remains attributed to documented EN-01/EN-07 legacy
bucket/gap issues, not `980286c`.

## 5. Remaining regression failures resolved

- `tests/test_electrical_visualization_browser.py::test_themes_layouts_and_responsive_widths_preserve_geometry`:
  intended panel count is **10** (Battery Energy Balance was added by
  `ccd6721` to authoritative `PANELS` and other workspace tests; this test was
  not updated). Updated to assert `len(PANELS)` and the exact visible
  `dataset.panelSummary` set. No UI weakening.
- `tests/test_ems_browser.py::test_ems_shadow_research_workspace_removed_preserving_monitoring_and_control`:
  removed endpoints are truly absent; security middleware intentionally rejects
  non-JSON POST bodies with 415 before routing. Updated the request to send
  `Content-Type: application/json` (expects 404) and added verification that a
  non-JSON body still returns 415, preserving security validation.
- Both energy integration failures fixed and covered as above.

Four skipped tests in the Phase 10B affected run are intentional complementary
fixture guards, not missing dependencies:
`test_focus_mode_browser.py::...[contiguous]`,
`test_history_layers_browser.py::...[gapped]` and `...[contiguous]`, and
`test_measurement_origins_browser.py::...[contiguous]`. Each skips because the
`history_service` fixture is parametrized over `contiguous`/`gapped` and the
complementary parameter executes the intended coverage. They remain expected
skips; no unexplained failures remain.

## 6. Verified deployed component identities and controller discrepancy

Read-only inspection on 2026-12-28 (approx. 18:40 CET) verified the live
identities; full matrix and fingerprints are in
[deployment-revisions.md](../deployment-revisions.md):

| Component | Verified revision | Key verification |
|---|---|---|
| Workstation Viewer | `08c3f8a904eb5ddf1134ab6938504b191838a645` | managed snapshot, fingerprint matches manifest, start 16:59:02 CET |
| Omarchy gateway | `73dc63c134b4ca2d55f0007731affda1a27fb490` | active unit/process/snapshot runtime subset match |
| Omarchy local acquisition owner | runtime matches `f66170e23ae8fe51e209411d7d24c2a62ae02a24` | active unit/venv/runtime paths; no `.git` in snapshot, full-tree cleanliness unproven |
| Omarchy EMS controller | **`4b1f801d48b2d28e16b78d4c1e6d36aab33daf93`** | full 767-file snapshot byte-identical to commit `4b1f801`; venv matches snapshot |
| Toshiba/Labor gateway | `e378cf80e120b2239f317323e249df3704741929` | clean editable repo HEAD |
| Toshiba/Labor local acquisition owner | runtime matches `f66170e23ae8fe51e209411d7d24c2a62ae02a24` | snapshot/venv runtime match; no `.git` in snapshot |

The documented controller `3b1f6cf` record was stale: the active unit points to
`~/Projects/ari-sofar-ems-controller-4b1f801`, the old `3b1f6cf` snapshot is
present but inactive, and `4b1f801` explains all observed Phase 9C fields and
`activate-reference`. No deployment manifest exists for remote components;
several have stale `direct_url.json` metadata or run from mutable/clean
repository code (Toshiba gateway), reinforcing the need for permanent runtime
identity reporting.

## 7. Permanent runtime identification implementation proposal

Implemented in the isolated Viewer candidate:

- `/api/v1/application` now includes `identity_contract`
  (`ari_sofar_runtime_identity_v1`), `application_version`, `git_revision`,
  `deployment_id`, `source_fingerprint`, `api_contract_version`,
  `supported_capabilities`, `process_start_time` (Linux `/proc` best effort,
  UTC ISO), and `component_compatibility_status` (viewer contract/version,
  compatibility, minimum version, errors/warnings, managed-manifest vs
  unmanaged-revision identity status).
- Existing fields (`running_revision`, `running_version`, local/upstream repo
  metadata) remain for compatibility. The private deployment manifest path is
  no longer exposed by the API.
- The existing Diagnostics drawer "Application revision" card displays all new
  fields including compatibility status and supported capabilities.
- No credentials, tokens, private keys or unnecessary private paths are
  exposed; manifest contents beyond approved identity fields are ignored.

## 8. Outstanding control failure scenarios

Implemented in isolated synthetic tests
`tests/test_phase10c_control_fault_injection.py` (11 scenarios):

1. Full browser page reload during command execution: server-side command
   completes once, one physical write and one audit command; fresh page
   reconciles; restoration required.
2. Browser/context closure during command execution: admitted command completes
   once; no duplicate on reopen; restoration preserved; no active dispatch.
3. Manual takeover interrupted before ownership release: release failure keeps
   both leases intact and fails closed (`fault` / `manual_handover_release_failed`);
   no writes; explicit retry succeeds.
4. Manual takeover interrupted after ownership release: both leases released
   before crash; restart reports `manual_ownership`, no reactivation, no writes,
   restoration/original snapshot preserved.
5. Return to automatic regulation interrupted during preflight: persisted
   `starting` normalizes to `recovery_required`; no startup/tick writes; explicit
   reconcile pauses; explicit return is zero-write no-change.
6. Return to automatic regulation interrupted during execution: durable
   inflight marker preserved; restart reports unresolved write, no retry or
   reactivation; read-only reconcile confirms; explicit return completes with no
   duplicate write.
7. Acquisition-owner restart during active command: restarted owner preserves
   manual lease, pauses acquisition and refuses on-demand reads; command
   completes once; release clears lease and local acquisition resumes.
8. Gateway restart between physical write and readback: outcome reported
   uncertain, no retry, uncertain write blocks session end; reconnect
   reconciliation reads applied value; restore writes original once.
9. Controller restart during restoration: partial restoration reports
   `controller_restarted_during_restoration`; no automatic retry/writes;
   explicit Stop & Restore performs only the remaining exact write.
10. Lost acknowledgement after successful simulated write: uncertain state
    persisted, no retry; read-only reconcile confirms; explicit restoration is
    exact with no duplicate.
11. Simultaneous operator requests from two browser tabs: first succeeds,
    second refused with no transmission; one physical write/audit command and
    no stuck dispatch.

Defect found and fixed in isolated branch `phase10c/control-fault-tests`
(cherry-picked as `89b1f8b`): **manual takeover interrupted after ownership
release could auto-reactivate autonomous regulation on restart**. The prior
code released local/gateway leases before durable execution state recorded
`manual_ownership`; a crash between release and state persistence left durable
`active_regulation`, so restart normalization/recovery could reacquire
ownership. `src/ari_sofar/ems_controller/execution.py::manual_control` now
persists the `manual_ownership` handover intent while ownership is still held,
then releases ownership, then persists the ready state; persistence failures
return blocked/failed results instead of claiming handover success or
transmitting writes. No other implementation defects were found in these 11
scenarios.

## 9. Endurance test checkpoint (Phase 10B candidate frozen)

Candidate `5ed237ee1032677c8c902213cef04ce4da1ddbeb` in
`/tmp/opencode/ari-phase10b-endurance-5ed237e` remained untouched (clean)
through Phase 10C development. The test continues running detached (PID
`223756`) with synthetic isolated infrastructure and no production access.
Example measured checkpoint (see `progress.json` for current values):
elapsed ~3,553 s (1 h), 11,018 API requests, 0 errors, p50 ~1.11 ms,
p95 ~32.9 ms, process RSS ~130.0 MB (process tree including headless Chromium
~1.07 GB), browser heap ~10 MB, 12 threads; `/tmp` free ~7.0 GiB.
No Phase 10C runtime changes are claimed as covered by the running endurance
candidate.

A detached read-only watcher is prepared to copy the completed evidence
directory atomically to the approved private evidence location
`.private-evidence/phase10b-endurance-5ed237e-24h-20261228T165215Z` with
`COPY_MANIFEST.txt` and `SHA256SUMS` after PID `223756` exits and `final.json`
exists. `/mnt` was not used.

## 10. Validation and remaining deployment blockers

Isolated validation selected during development (all with `PYTHONPATH=src` on
the Phase 10C worktree):

- New energy integrity suite + existing Phase 8.2B/reference/PCU suites:
  **75 passed** (including 214-test broader energy/measurement/browser selection
  run **214 passed**).
- New runtime identity unit/browser tests + lifecycle/browser revision tests:
  **6 passed**.
- Electrical visualization geometry and EMS removed-endpoint browser tests:
  **2 passed**.
- Control fault-injection suite + directly affected control/EMS/Phase 9B/9C/
  browser tests on integrated branch: **158 passed** (includes 11 new
  fault-injection tests; the new browser-closure test was adjusted to wait for
  dispatch drain deterministically after observing a brief state/dispatch race).

Remaining production deployment blockers:

1. No production deployment/restart is authorized; all fixes are isolated
   branch commits only.
2. Deployed Omarchy/Toshiba identities lack deployment manifests; permanent
   runtime identity implementation must be deployed consistently and verified
   on all hosts before relying on version fields.
3. Actual live controller is `4b1f801`, not documented `3b1f6cf`; coordinate
   Viewer/controller deployment and update deployment records/invariants after
   authorized maintenance.
4. 24 h endurance on `5ed237e` has not yet completed; final production
   readiness awaits completion and durable evidence verification.
5. Production RSS ~900 MB high-water root cause remains unproven and the
   proposed 350 MB steady-state budget requires authorized restart/profiling.
6. Legacy recorder cross-minute rollback limitation and lower-priority frontend
   workload items from Phase 10B remain follow-up work, not production blockers
   for the corrected measurement paths.

## 11. Recommended next engineering steps

1. Keep Phase 10B endurance candidate `5ed237e` evidence separate. After the
   current run completes and its durable private copy is SHA-256 verified, start
   a new frozen endurance candidate containing the Phase 10C energy and runtime
   identity fixes if a fresh 24 h verification is required for the next rollout.
2. Before any production rollout, obtain explicit owner authorization for a
   coordinated Viewer + Omarchy/Toshiba component deployment, complete with
   backups/rollback bundles and post-deploy verification. Do not treat software
   rollback as physical restoration.
3. Adopt `ari_sofar_runtime_identity_v1` on every component (Viewer, local
   acquisition, EMS controller, gateway), persist deployment identifiers and
   source fingerprints in manifests, and validate component versions/contracts
   at startup instead of relying on `0.11.0` strings or stale venv metadata.
4. Investigate the recurring ~900 MB production RSS high-water with an
   authorized restart/heap profiling session; verify the proposed 350 MB
   steady-state budget before setting alerts.
5. Address remaining follow-up items: legacy recorder cross-minute rollback
   watermark/tombstone unification or migration, lower-priority frontend
   incremental rendering work, and independent fault-injection/rollback tests
   identified by Phase 10C control work.
