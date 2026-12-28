# Phase 10B — Independent verification and production readiness

Status: **independent verification complete for the interim report; 24 h
synthetic endurance test running on frozen candidate `5ed237e`; production
deployment NOT authorized and not performed.**
Date: 2026-12-28 UTC.

## 1. Verified deployment baseline and live revision evidence

Read-only production inspection (no production restart, config change,
ownership handover, physical command, or database maintenance performed):

| Component | Documented revision | Live evidence / finding |
|---|---|---|
| Workstation Viewer | `08c3f8a904eb5ddf1134ab6938504b191838a645` (deployment `20261228T155858Z-08c3f8a904eb-64e3cd933ab0-ea4628`) | Confirmed via `/api/v1/application` and immutable manifest |
| Omarchy EMS controller | `3b1f6cf8b73e5e152ca1bfd038e70fb02a45e043` in `docs/deployment-revisions.md` | **Live `/api/v1/ems-controller/status` contradicts the documented revision record:** live execution payload includes `active_profile`, `pending_reference_change`, `pending_reference_change_fields`, `restoration_write_reserve`, `normal_write_headroom`, `restart_recovery_writes_note`, and `actions["activate-reference"]`. Those fields/action do not exist in `3b1f6cf` source; they were introduced by the Phase 9C commits (`4b1f801` / `802bd26` semantic surface). Live service reports version `0.11.0`. Exact remote Git revision cannot be confirmed through the status API, and no remote filesystem inspection was performed. |
| Omarchy local acquisition owner | `73dc63c134b4ca2d55f0007731affda1a27fb490` | Recorded in `docs/deployment-revisions.md`; live services report version `0.11.0` and compatible snapshot/history/ownership contracts |
| Omarchy RS-485 gateway | `73dc63c134b4ca2d55f0007731affda1a27fb490` | Recorded in `docs/deployment-revisions.md`; live services report version `0.11.0` and protocol `ari-rtu-gateway/1` |
| Toshiba acquisition/gateway (read-only) | No live Toshiba component was touched or newly inspected beyond read-only registry/status surfaces | No production access or modification |

**Important readiness conclusion:** the deployment revision record is stale or
incorrect for the EMS controller. Live evidence indicates the controller is
running the Phase 9C semantic contract, but that must be confirmed against the
actual Omarchy project/venv manifest during an authorized maintenance check
before relying on the recorded SHA. Version `0.11.0` alone is not sufficient
evidence of compatibility.

## 2. Cross-version compatibility matrix

### A. Proposed Viewer vs documented `3b1f6cf` controller source

Static source/contract comparison (controller source from
`git show 3b1f6cf:...`) found:

- Missing endpoints: `POST /v1/actions/activate-reference` (404
  `unknown_action` in `3b1f6cf`).
- Missing fields: `execution.active_profile`, `pending_reference_change`,
  `pending_reference_change_fields`, `restoration_write_reserve`,
  `normal_write_headroom`, `restart_recovery_writes_note`,
  `actions.activate-reference`, `configuration.pending_reference_activation_required`.
- Semantic differences:
  - stored-reference save while active is immediately used as controller
    supervision/recovery reference in `3b1f6cf` (rather than pending until
    explicit activation); it can trigger `external_operator_change_detected`
    and ownership release;
  - Start/Return rejects stored profiles other than `0/100/400` in `3b1f6cf`;
  - `3b1f6cf` has no restoration write-reserve prechecks before Start/Transfer/
    Stop & Restore;
  - `3b1f6cf` restart recovery uses stored desired, has no active-profile
    migration, and unconditionally increments `restart_recovery_writes`;
  - controller-side snapshot integrity checks are weaker than the proposed
    candidate (no strict request/address/quantity/session binding/timestamp
    validation in `3b1f6cf`).

| Flow | Documented `3b1f6cf` | Live observed controller | Candidate Viewer behavior / verdict |
|---|---|---|---|
| Start EMS | Endpoint supported; fixed `0/100/400` only; readiness can advertise start when action later fails | Endpoint supported, active-profile-aware with current Fixed Passive | Basic start compatible with live; **not sufficient with 3b1f6cf after stored edits** |
| Stop & Restore | Supported; old sequencing; no reserve precheck | Supported with Phase 9C reserve/reconciliation semantics | Compatible with live; controller deployment required for reserve guarantees |
| Manual takeover | Supported; `/v1/execution` compatible | Supported; live exposes ownership/readiness fields | Compatible; reserve placeholder `—` on old controller |
| Return to automatic regulation | Start uses stored desired; non-fixed/pending edits fail | Resumes active profile with confirmed reference/ownership | Compatible with live; partial/incompatible with documented old controller |
| Stored reference editing | PUT supported; no active-vs-pending separation; edit can stop supervision | PUT supported with active/pending separation | **Viewer now disables stored-reference editing for legacy controller shape and warns explicitly** |
| Active reference activation | **Unsupported endpoint** | `actions.activate-reference` available when pending | Live compatible; old controller hidden/fail-closed; explicit legacy warning added |
| Active-profile persistence | Missing field/state | Present; persisted/restart semantics | Compatible with live; old controller unsupported |
| Pending reference handling | Missing fields; old controller treats stored edit as immediate | Present | Live compatible; legacy editing guard prevents misleading save |
| Write budget / restoration reserve | Missing reserve/headroom fields; no reserve precheck | Present; normal headroom/restore reserve reported | Live compatible; old controller displays `—` and is warned as legacy |
| Recovery reconciliation | `/reconcile` supported; old missing active-profile/evidence coherence semantics | Supported with Phase 9C reconciliation contract | Basic read-only reconciliation compatible; full guarantees need live/current controller |
| Ownership release/acquisition | Controller actions + 73dc63c lease endpoints compatible | Compatible; ownership fields present | Compatible; no new ownership/arbitration path introduced |
| Status/readiness contracts | Common contracts present; six additive fields missing | Live exposes Phase 9C fields | Live compatible; old controller warning/guard covers missing capability |
| Authorization/permission | Common auth contract compatible; old lacks newer reserve/scope prechecks | Live exposes Phase 9C auth/permissions | Compatible for existing auth; controller deployment required for newer guarantees |
| Controller restart recovery | Old uses stored desired; counter increments unconditionally | Live reports Phase 9C restart fields | Live compatible; old controller lacks active-profile isolation |
| Shared acquisition evidence | 73dc63c supplies required snapshot/ownership fields; old controller validation weaker | Same shared owner; live controller uses it | Normal shared-snapshot/partial-mask paths compatible; candidate Viewer fails closed on missing gateway session/timestamps |
| Communication timeout handling | Timeout/stale status and emergency path work; old controller treats degradation differently | Live Phase 9C transient/communication behavior | Viewer timeout/fallback compatible; controller semantics require live/current revision |

### B. Isolated integration verification against exact controller source

- Hybrid worktree `/tmp/opencode/ari-phase10b-compat-4b1f801` (candidate
  Viewer/frontend at current work + exact `4b1f801` controller package):
  `test_ems_controller_viewer.py`, `test_phase9c_operator_workflow.py`,
  `test_ems_plan_scope.py`, `test_phase10b_compatibility.py`:
  **42 passed, 3 subtests passed**. This verifies the proposed Viewer proxy,
  frontend guard and HTTP interactions with the exact Phase 9C controller
  implementation matching the live observed schema.
- Attempt to replace the package with exact `3b1f6cf` source fails import of
  candidate Viewer's own `ems_controller.timestamp_integrity` dependency in a
  single-package harness; therefore the old-controller comparison is based on
  exact-source static contract analysis plus the exact legacy-shape browser
  compatibility test (`test_phase10b_compatibility.py`), which passes with
  stored edits disabled and warning displayed.
- **Viewer-only deployment verdict:** functionally compatible with the **live
  observed Phase 9C controller semantic surface**; **not sufficient** if the
  target controller is truly `3b1f6cf`, and not sufficient to deliver the
  candidate controller's newer security hardening (`write_all`, constant-time
  token compare) or exact documented revision consistency. Recommended
  deployment is coordinated Viewer + controller deployment after confirming
  the live controller source manifest, or an explicit documented exception if
  only Viewer is updated.

## 3. Memory investigation

Production read-only observations:
- RSS ~905,040 kB / VmHWM 919,620 kB, RssAnon 886,172 kB, 14 threads;
  RSS changed by only ~3.5 MB over ~46 minutes of idle operation (stable
  high-water, not continuing leak).
- 23 anonymous mappings >10 MB, with several exact ~64 MB regions consistent
  with glibc thread arena high-water; ~11 sqlite connections/FDs; no unbounded
  application cache found in source review (snapshot cache TTL-bounded,
  activity cache 8 entries, System Log/event buffers bounded).

Isolated workload: `tools/memory_phase10_workload.py`, 6 concurrent clients ×
40 full/summary requests against temporary synthetic Viewer (no production
access), evidence in `phase10b-performance-evidence/memory/`:

| Case | RSS before → after burst | ΔRSS | Anon before → after | Peak traced serialization |
|---|---:|---:|---:|---:|
| Previous `08c3f8a` full, default allocator | 77,496 → 87,524 kB | +10.0 MB | 58,828 → 68,792 kB | — |
| Previous `08c3f8a` full, `MALLOC_ARENA_MAX=2` | 73,352 → 77,452 kB | +4.1 MB | 54,640 → 58,676 kB | — |
| Integrated baseline `07ebc4c` full, default | 102,788 → 112,104 kB | +9.3 MB | 84,136 → 93,356 kB | 39.1 MB |
| Integrated baseline `07ebc4c` full, arena=2 | 72,700 → 77,752 kB | +5.1 MB | 54,064 → 59,020 kB | — |
| Optimized `38a1bd7` full, default | 106,432 → 115,428 kB | +9.0 MB | 87,736 → 96,636 kB | 39.2 MB |
| Optimized `38a1bd7` full, arena=2 | 73,360 → 79,036 kB | +5.7 MB | 54,700 → 60,280 kB | — |
| Optimized `38a1bd7` summary, default | 72,264 → 77,732 kB | +5.5 MB | 53,612 → 59,016 kB | 34.4 MB |
| Optimized `38a1bd7` summary, arena=2 | 71,468 → 76,212 kB | +4.7 MB | 52,832 → 57,480 kB | — |

All runs: threads 11→11, sqlite FDs 3 (stable), total process FDs 11→~21
after HTTP sockets opened, no request errors, RSS flat after explicit
`gc.collect()` and 1 s idle. Python allocated-block counts rose only ~1.5–2.2k
across the burst and remained effectively flat after GC; object counts/GC
stats are in each evidence JSON. Tracemalloc current allocations ~34–35 MB
dominated by imported module globals (~21 MB importlib) rather than
application object retention; temporary serialization peak was ~39 MB for full
and ~34 MB for summary. Source review found bounded event/measurement buffers
(System Log 5,000 events/2,500 rows/4 catch-up passes; control response 600
events; inverter samples 240/traces 64; snapshot TTL cache; activity cache 8;
SQLite WAL connections bounded). Browser heap from Phase 10 benchmark was
17.1 MB baseline vs 14.3 MB optimized, and the 20 s soak stayed flat at
11.2 MB (active 24 h soak checkpoints provide the longer flat-growth check).

**Findings:** allocator arena configuration has a measurable effect on full
serialization workloads (~30–35 MB lower absolute RSS with arena=2 on this
host), but the short synthetic burst does not reproduce the ~900 MB production
high-water; production RSS is stable after startup, pointing to a one-time
allocator/thread/transient allocation high-water event (magnitude not yet
reproduced), not an ongoing leak. **350 MB steady-state budget is plausible but
unproven for production; proposed justified budget: ≤350 MB steady-state RSS,
review threshold 500 MB, zero sustained growth over 24 h.** No production
environment/allocator/service change was made. Production measurement after an
authorized restart and the 24 h endurance run are required before finalizing.

## 4. Simulated failure scenarios

Evidence map (details authored from existing suites and new Phase 10B tests):

| Scenario | Expected behavior / observed evidence |
|---|---|
| Browser refresh during command execution | Existing backend lifecycle/recovery and device-switch tests show one write/no retry; Phase 10B adds visibility-during-inflight test; full reload-mid-command gap noted for deployment acceptance |
| Visibility change during command | New browser test: one POST, one write, no cancel/retry; hidden pauses polling; visible reconciles before controls re-enable |
| Delayed API responses | `test_viewer_reliability_browser.py` delayed control/latest tests; Phase 10B scheduler/queue tests |
| Out-of-order responses | Generation/sequence guards in Viewer control/response; existing delayed response/progress tests |
| Lost command acknowledgement | `test_command_phase5`, `test_command_phase6`, `test_phase9b_lifecycle`, `test_control_lifecycle`: `outcome_unknown`, no retry |
| Temporary controller unavailability | `test_ems_controller_viewer`, transient resilience tests; Phase 10B legacy proxy UI warning/guard |
| Repeated disconnect/reconnect | Existing gateway/owner/controller reconnect tests; System Log bounded jittered backoff unit test |
| Stale BMS evidence | Existing control/EMS resilience suites: fail-closed, no write |
| Missing fault evidence | Existing control/command/EMS suites: fail-closed, no write |
| Device switch during refresh | `test_viewer_reliability_browser` delayed ARI→Labor + slow-write tests |
| Multiple tabs | Phase 10B and existing multi-tab browser/control tests |
| Pending config edits during live updates | Phase 10B EMS editing test + Phase 9C pending-reference tests |
| Controller restart with restoration obligations | Phase 9B/EMS recovery/restart tests |
| Acquisition owner restart | Shared-acquisition owner publication/lease tests; full owner process restart acceptance remains a pre-deployment rehearsal item |
| Gateway restart | Remote RTU/gateway ownership/restore tests |
| Expired authorization | Command/control expiry/revocation/browser tests |
| Exhausted write budget | Restoration sequencing/Phase 9B/Phase 9C/control header tests |
| Conditional HTTP with expired safety evidence | New Phase 10B test: old ETag → fresh 200/new ETag/blockers, never 304 |
| Interrupted manual takeover | Existing lifecycle/recovery tests cover failure/restart after takeover; direct transition fault-injection test remains an acceptance gap |
| Interrupted return to autonomous | Existing post-return gateway/recovery tests; direct transition fault-injection test remains an acceptance gap |
| External operating-mode changes | EMS autonomous/supervised/manual tests: yields to manual ownership, no overwrite |
| Uncertain physical command outcomes | Phase 9B/gateway/command tests: uncertain classification, no retry, restoration required |
| Cached response bypassing fresh preflight | Backend action endpoints always rebuild evidence; conditional summary test confirms no stale 304 when safety evidence expires; legacy controller edits disabled |

No new automatic physical retry, ownership conflict, hidden write, pending
reference activation or stale safety acceptance was introduced.

## 5. Remaining frontend workload audit and corrections

Corrective isolated changes made after audit:
- `control-extensions.js`: removed unconditional 6 s timer; uses shared
  visibility-aware scheduler started only while drawer open, aborts on
  hide/close, in-flight guard, payload-signature DOM update suppression.
- `storage.js`: removed eager startup fetch; shared scheduler only polls while
  settings drawer visible; in-flight/abort/sequence; confirmation/selection
  preservation; no hidden polling.
- `app.js`: acquisition transition poll now hidden-gated, overlap-guarded,
  abortable; WebSocket reconnect uses bounded jittered backoff, pauses/recovers
  through visibility, guards malformed JSON; reconnect/closes cleaned.
- `measurements.js`: Battery comparison and PCU energy history polls are
  hidden/collapsed-panel gated, abortable, sequence-guarded.
- `meter.js`: removed duplicate `meters()` request on drawer open.
- `drawers.js`: closing drawers invalidates in-flight render generation.
- `system-log.js`: `loadOlder` reload-sequence guard; `catchUp` in-flight
  guard/sequence.
- `ems-controller.js`: configuration is fetched only on open/change/save
  signature rather than every 5 s; legacy controller (no active-profile
  contract) disables stored-reference editing and displays an explicit
  coordination warning.
- Existing good behavior retained: shared scheduler visibility/coalescing,
  bounded System Log 5,000/2,500/4-pass caps, incremental charts in control
  response, abort/generation in history/control/measurements, no physical
  request on panel open or initialization.

Remaining lower-priority work/gaps (not safety regressions):
- `control-response.js` still rebuilds channel chips/legend/inspector on live
  refresh; `history.js` SVG redraw and `activity.js` body rebuild remain
  non-incremental.
- `system-log.js` full table rebuild per live event batch remains heavy at
  large volumes despite bounded size.
- `meter.js` nested history/raw `setTimeout` requests lack full abort/sequence
  coverage; `history.js` `refreshEnergy` lacks an in-flight/sequence guard.
- Acquisition-owner process-restart and mid-transition manual/return fault
  injection tests remain pre-deployment acceptance items.

## 6. Endurance test configuration and checkpoints

Harness: `tools/soak_phase10_performance.py` (synthetic temporary app + SQLite
under `/tmp/opencode`, ephemeral loopback port, headless Chromium; no
production service/hardware/database/config access). Checkpoints written
atomically every 60 s to `progress.json`; final report `final.json`; launcher
metadata/pid in evidence directory.

### Superseded partial candidate — revision `38a1bd7`

- Started `2026-12-28T16:40:51Z`; PID `207264`.
- Evidence directory: `/tmp/opencode/phase10-endurance-38a1bd7`.
- Superseded at `2026-12-28T16:52:10Z` after justified Phase 10B runtime
  frontend corrections produced candidate `5ed237e`. Evidence preserved
  without overwrite (`progress.json`, `final.json` not written due forced
  stop, `superseded.json`, `endurance.log`, `harness.sha256`).
- Last checkpoint: elapsed `662.65 s` (~11 min), **1,988 API requests, 0
  errors**, process RSS `128,972 kB`, browser heap `11,900,000 B` flat.
- Source revision `38a1bd7457df3d0a7883fc5e1651f2557dda1d68`, source
  fingerprint `b9993a7a522d6e3e477946c1e402ab314988d1141f65c70ad4e7f0ac3ba7b944`;
  harness SHA-256 recorded in evidence dir.

### Active final frozen candidate — revision `5ed237e`

- Frozen worktree: `/tmp/opencode/ari-phase10b-endurance-5ed237e`
- Runtime source revision: `5ed237ee1032677c8c902213cef04ce4da1ddbeb` (clean
  working tree).
- Source fingerprint: `6fe2f3aaa9f6ab91df324f831cf29acaefaafd1632a17feecc89c343b6734412`.
- Harness SHA-256:
  `1bfdc7c5221bf13b35572955c0f0272231ebaff78ccfe5bb2437ff96fb536f24`.
- Evidence directory: `/tmp/opencode/phase10-endurance-5ed237e`.
- Process: PID `223756`, SID `223756` (`setsid` detached); launcher PID file
  `launcher.pid`.
- Started `2026-12-28T16:52:15Z`; expected completion
  `2026-12-29T16:52:15Z` (86,400 s).
- Isolated synthetic fixture database:
  `/tmp/opencode/ari-phase10-soak-*/production.sqlite`; ephemeral Viewer
  URL port; headless Chromium; no production config/DB/service/hardware
  access.
- Periodic checkpoint every 60 s; metadata includes PID/revision/source
  fingerprint/isolation/temp paths; checkpoint includes API request/error
  counts, p50/p95 latency, payload sizes, RSS/anon/tree RSS/threads/GC counts,
  browser heap, recent samples. Final 24 h report written to `final.json`.
- Progress/retrieval commands (use with exact evidence path):
```bash
python3 -m json.tool /tmp/opencode/phase10-endurance-5ed237e/progress.json
ps -o pid,sid,stat,etime,rss,cmd -p "$(cat /tmp/opencode/phase10-endurance-5ed237e/launcher.pid)"
tail -n 40 /tmp/opencode/phase10-endurance-5ed237e/endurance.log
# final report after completion:
python3 -m json.tool /tmp/opencode/phase10-endurance-5ed237e/final.json
```
- Initial startup checkpoint verified: `status=running`, synthetic fixture on
  loopback, 0 errors at launch; progress checkpoints continue for 24 hours.
- Snapshot copies committed in evidence directory:
  `endurance-38a1bd7-superseded.json`, `endurance-5ed237e-initial.json`.

## 7. Deployment dependencies, rollout and rollback

Do not deploy until the 24 h endurance run completes and compatibility
baseline is confirmed. Recommended sequence:
1. Confirm actual Omarchy controller source/venv revision and update
   `docs/deployment-revisions.md`; obtain explicit owner approval.
2. Back up Viewer deployment + SQLite/audit/controller state/rollback bundle;
   confirm no active manual session/unresolved restoration.
3. Preferred coordinated rollout: deploy Viewer final candidate and
   controller `4b1f801`/Phase 9C-compatible revision with candidate security
   hardening, preserving gateway/local-acquisition 73dc63c; restart only
   services authorized by owner. Viewer-only rollout is fail-closed for legacy
   controller edits but does not deliver controller reserve/active-profile
   guarantees unless live controller already has them.
4. Read-only smoke checks: revisions, devices online, EMS active regulation
   healthy, no ownership/write counters changed, summary/full API compatible,
   hidden/visible browser behavior, no new physical acquisition traffic.
5. Observe resource budget over 24 h.
6. Rollback: restore previous Viewer deployment snapshot and previous
   controller project/venv/state bundle; no schema or physical-command format
   migration is introduced by Phase 10/10B Viewer changes. Never treat
   software rollback as physical restoration.

## 8. Test results against frozen candidate `5ed237e`

Changed-file affected selection (`changed_checks.py --base 08c3f8a`) selected
**123 test files** covering physical control, authorization, ownership,
restoration/recovery, local/shared acquisition, gateway, EMS controller/
execution/profiles, manual control, frontend/browser integration, System Log,
API/web, performance, installation/version and documentation checks. Because
changed test files triggered the shared-test/packaging escalation in
`changed_checks.py`, that selector requested full-release approval; the
complete selected 123-file affected suite was executed explicitly with
`scripts/test.sh focused <123 selected files> -q` against the frozen candidate.

**Result: 1,558 tests executed — 1,549 passed, 5 failed, 4 skipped.**
Every failure was investigated:

1. `tests/test_authorization_integration.py::test_isolated_service_authorization_contract_workflow`
   — environment-only failure in the worktree: test launches
   `ROOT/.venv/bin/python`, and the isolated worktree had no `.venv` symlink.
   After creating the standard isolated environment symlink
   `.venv -> /home/rene1/ari-sofar-monitor/.venv` (no repository source
   change), rerunning this test: **1 passed**. Not a candidate regression.
2. `tests/test_electrical_visualization_browser.py::test_themes_layouts_and_responsive_widths_preserve_geometry`
   — asserts 9 visible `[data-panel-summary]` rows; observed 10. Reproduced
   identically on the deployed pre-Phase-10 baseline `08c3f8a` and Phase 10
   baseline `38a1bd7`: **pre-existing UI/test drift, not a Phase 10/10B
   regression.**
3. `tests/test_ems_browser.py::test_ems_shadow_research_workspace_removed_preserving_monitoring_and_control`
   — expects removed recording POST endpoints to return 404; observed 415
   because security middleware rejects non-JSON media type before route
   matching. Reproduced identically on deployed `08c3f8a` and `38a1bd7`:
   **pre-existing test expectation mismatch, not a candidate regression.**
4–5. `tests/test_numerical_reference_phase8_2b.py::test_reference_clock_rollback_and_forward_never_negative_or_bridged`
   and `::test_reference_rollback_overlap_and_disjoint_merge_last_value` —
   two energy-integrator reference expectations fail with identical values on
   deployed `08c3f8a` and `38a1bd7`: pre-existing relative to Phase 10
   (not a Phase 10/10B regression). **Phase 10C follow-up:** the actual root
   cause was identified as state-machine regression in commit `980286c`
   (ancestor of both `08c3f8a` and `38a1bd7`); both reference tests are correct
   and the correction/independent verification is recorded in
   [Phase 10C](phase10c-measurement-integrity.md).

Additional focused results:
- Final Phase 10B API/conditional/legacy compatibility tests: **2 passed**.
- New visibility-during-inflight-apply browser regression: **passed**.
- Browser Phase 10/Phase 9C/storage/capability suites passed after fixes for
  the storage warning regression (startup bounded fetch restored while hidden
  polling remains zero).
- Hybrid Viewer + exact `4b1f801` controller source: **42 passed, 3 subtests
  passed**.
- Docs validation: **184 files, 1,011 links OK**; Python compile and Node
  ES-module syntax checks passed for changed files.
- Worktree environment note: `.venv` symlink is ignored/untracked test harness
  setup and is not part of candidate runtime source.
