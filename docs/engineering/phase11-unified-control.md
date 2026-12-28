# Phase 11 — Unified Inverter Control and EMS redesign

Status: **implemented and synthetically verified in isolated branch
`phase11/unified-control`** (plus isolated frontend branch
`phase11/unified-frontend` merged into it), based on verified Phase 10C
revision `eb1a4a0`. No production deployment, service change, physical
command, EMS operating-state change, ownership handover, production database
change or interference with the running Phase 10B 24 h endurance test
(`5ed237e`) occurred. Labor remains read-only.

## 1. Architecture and operator model

### What was simplified

- A **single Control workspace** replaces the separate Inverter Control and
  EMS Controller operator interfaces. It presents one ownership/operation
  header, live measurements, applied versus pending settings, editable
  automatic operating profile, named operating profiles, explicit
  review/confirm apply, command feedback, exact Stop & Restore destination
  preview, and collapsible technical diagnostics/advanced manual controls.
- The Omarchy EMS controller remains the single authoritative local service
  for automatic regulation state, ownership, active/desired/pending profiles,
  restoration obligation/preview and reviewed profile changes. The Viewer
  remains a proxy/query layer; the browser never talks directly to Omarchy or
  the gateway.
- **In-place active profile changes:** while automatic Fixed Passive
  regulation is active, an operator can edit Blo 100→150, review the exact
  change and confirm it. The controller validates authorization/profile
  bounds, verifies the active profile and fresh snapshot, runs existing
  preflight, performs only the change-only six-word Passive schedule write
  (`0x1187/6`), verifies immediate and fresh readback, updates active and
  stored desired profile, and continues automatic regulation. There is no
  manual takeover, session recreation, operating-mode write or intermediate
  restoration to 0/0/0.
- **Named operating profiles:** owner-only controller-side presets
  (`operating_profiles.json`, `/v1/profiles`) can be saved, loaded and deleted.
  Saving/loading/deleting never activates settings and never writes the
  inverter; values must pass through explicit review/confirm apply.
- **Manual takeover/return** remains the same controller state machine:
  manual takeover persists handover intent before releasing ownership (Phase
  10C crash-safety correction preserved), preserves inverter settings and the
  automatic restoration obligation, and performs no physical write. Returning
  to automatic targets the intended active profile (zero-write when settings
  already match) and never adopts a saved/pending draft silently.
- **Stop & Restore preview** publishes the exact immutable destination
  settings (mode/Gdes/Blo/Bup/timeout/action) and ordered restoration steps
  simulated from the current state before execution; explicit execution still
  revalidates fresh preflight, ownership and authorization live.
- Phase 9C active/stored/pending distinctions and legacy mixed-version
  controller guard are preserved. All existing supported manual Inverter
  Control command families, authorization/session flows, gateway exact rules
  and safety boundaries remain available in the unified workspace.

### Scope boundary retained / remaining limitation

The controller now owns the unified operator control state and all automatic
profile/ownership/restoration transitions described above. Advanced manual
experimentation commands (AC regulation, feed-in, remote on/off, Peak Shaving,
unbalanced support) continue through the existing Viewer-authorized manual
session/command engine with the shared local-owner/gateway ownership,
preflight, readback, audit and restoration safeguards. Extracting those
remaining manual command families into one shared transaction-engine package
on Omarchy is documented as follow-up architecture work; it was not performed
in this isolated pass to avoid broadening command authority or weakening
commissioned manual restrictions.

## 2. Sustainable write-management model

### Why the legacy model was unsuitable

The old `max_writes_per_boot=8` counter was persisted across restarts and
acted as a lifetime cap. The deployed controller had `write_count_boot=7`,
reserve `1`, headroom `0`; any normal profile change required
`7 + 1 normal + 1 reserve = 9 > 8` and was refused permanently unless a
special budget lifecycle was invented. Recovery writes also compared against
the same historical counter.

### Implemented model (explicit reviewed opt-in)

Config `[execution]` adds:

- `write_management_mode = "rolling_window"` (explicit opt-in; fail-closed
  default remains `"per_boot_legacy"` for existing/old configs),
- `write_window_s = 3600.0`,
- `max_normal_writes_per_window = 60`,
- existing `write_cooldown_s` enforced transaction-level and persisted via
  `last_write_at`.

Semantics:

- Normal activation/profile/recovery writes are bounded by persisted rolling
  window timestamps (pruned bounded history in execution state) and persisted
  cooldown checked once per ordered transaction (multi-step plans do not fail
  mid-plan due to their own first write).
- Legacy `write_count_boot` and `restart_recovery_writes` remain monotonic
  historical telemetry; production-shaped 7/8 no longer blocks normal writes
  once rolling mode is explicitly reviewed/enabled.
- Authorization `max_commands` and its restoration reserve remain unchanged
  and enforced.
- **Restoration is a separate guaranteed emergency allowance:** explicit
  Stop & Restore is exempt from the normal rolling window/cooldown but still
  executes exact ordered steps with fresh preflight, ownership, authorization
  command limit, immediate/fresh readback, immutable original snapshot and
  no automatic retry. Normal writes can never consume restoration capacity.
- Uncertain/failed writes still register `unresolved_write`, block normal
  writes/restoration until explicit reconciliation, and are never retried.
- Cooldown future/invalid persisted timestamps fail closed (cooldown remains
  active rather than bypassing).

## 3. Controller/API contract changes

- `GET /v1/control` (Viewer `GET /api/v1/ems-controller/control`) — compact
  unified payload: execution/ownership/active profile/desired profile/pending
  fields/actions/restoration preview/write management/evidence/profiles.
  Synthetic payload ~29 KB, measured p50 ~1.8 ms (loopback synthetic).
- `GET/PUT/DELETE /v1/profiles` (Viewer equivalents) — owner-only named
  operating profiles; mutations require separate configuration token and
  never activate/transmit.
- `POST /v1/actions/preview-profile` — read-only review returning exact
  changes, write impact flags, blockers, restoration preview and
  deterministic `preview_digest`.
- `POST /v1/actions/apply-profile` — requires `confirm=true`,
  `preview_digest`, `expected_active`; rejects missing/stale confirmation,
  changed active profile, external inverter change, preflight/ownership/
  authorization/rate/cooldown blockers with no write; applies change-only and
  verifies readback.
- `execution.status()` additive `restoration_preview` and `write_management`;
  existing fields retained. `configuration_payload` desired bounds and
  config-file `[desired]` bounds now align with reviewed Fixed Passive bounds
  (mode 3, timeout/action 0/0, Gdes -500..400, Blo -200..400, Bup 0..400,
  Blo <= Bup).
- Existing actions (`start`, `manual-control`, `stop-restore`, `pause`,
  `activate-reference`, `transfer-activate`, `reconcile`) remain compatible.
- `docs/web-api.md`, `docs/ems-controller.md`, `docs/ems-controller-viewer.md`,
  `docs/engineering/system-invariants.md` and the example config updated.

## 4. Verification performed

Isolated synthetic backend tests (`tests/test_phase11_unified_control.py` 10
tests plus directly affected suites):

- 199 passed, 3 subtests passed across controller/autonomous/plan-scope/
  recovery/Phase 9C/Phase 9B/Viewer/manual/Phase 10 compatibility/performance/
  restoration sequencing/Phase 10C fault injection.
- Phase 8.7C acceptance integrity: 26 passed.
- Specific acceptance regression: exact production-shaped 7/8 state plus
  explicit rolling model, active 3/0/100/400 → Blo 150 applies exactly one
  `0x1187/6` schedule write, no mode write/restore/takeover/session, state
  stays `active_regulation`, original snapshot bytes unchanged; manual
  takeover preserves 150 W; return resumes 150 W with zero writes.
- Named profile save/list/delete never changes desired/active or writes;
  stale confirmation/missing confirm/bad digest/external-change/uncertain
  writes refused safely; Stop & Restore preview exact destination/steps;
  synthetic control payload ~29 KB, p50 ~1.8 ms, profile preview ~4.1 ms,
  apply ~6.0 ms (in-memory synthetic gateway, not production).

### Frontend/browser verification and screenshots

- Unified browser acceptance suite (`tests/test_phase11_unified_control_browser.py`):
  **3 passed**, including the end-to-end synthetic acceptance using the real
  Viewer proxy + real loopback controller API + synthetic execution/gateway:
  active 0/100/400, edit Blo→150, live measurement update while editing, review
  modal with exact change/write impact/digest, confirm apply writes exactly one
  `0x1187/6` schedule command (no mode write, takeover, session or intermediate
  restore), active stays `active_regulation`, original snapshot bytes unchanged.
  Named profile save/load/delete performs no activation/write; Stop & Restore
  modal shows exact destination/steps; single visible Control entry; technical
  diagnostics collapsed; responsive themes; hidden/closed workspace makes zero
  control/EMS polls.
- Integrated targeted browser/backend suite after merge: **42 passed** across
  unified browser/backend, Phase 9C operator workflow, EMS panel, Phase 10B
  compatibility, Phase 10 performance browser/API, compact console, EMS browser
  and controller-viewer tests. Additional browser interaction/manual/operator
  header/response/capability/preset/Phase 9C tests after the unified merge:
  **45 passed**. Legacy hidden EMS compatibility selectors remain only for
  static/old-contract tests; the visible operator interface has one Control
  entry. One pre-existing restore-render timing race in
  `test_interactive_control_browser.py` was stabilized by waiting for the
  already-expected restored mode DOM state; no assertion was weakened.
- Screenshots (synthetic fixture; outside Git):
  `/tmp/opencode/phase11-screenshots/unified-workspace-automatic.png`,
  `unified-profile-review-modal.png`, `unified-stop-restore-modal.png`,
  `unified-workspace-responsive-light.png`,
  `unified-workspace-ownership-locked.png`.
- Synthetic performance measurements (`/tmp/opencode/phase11-measurements/`;
  committed JSON evidence under
  `docs/engineering/phase11-performance-evidence/`):
  unified controller `/v1/control` payload **29,290 B**, status p50 **1.81 ms**,
  p95 **2.87 ms**; preview/apply p50 **4.08/6.00 ms** (in-memory synthetic
  gateway). Viewer benchmark (browser 8 s): 15 requests, 214,561 B transferred,
  1.875 requests/s, JS heap 17.1 MB (flat), panel toggle 0.6 ms, no page errors;
  compact `/control?view=summary` remains 48,305 B (−94% vs full), unified
  proxy payload 5,066 B (fake proxy fixture; real controller ~29 KB), profiles
  207 B. Phase 10 hidden/closed zero-polling and conditional/summary reductions
  are preserved; unified workspace adds one compact control payload alongside
  existing status/events without a second polling interval.

## 5. Deployment recommendation and remaining limitations

- **No production deployment is authorized or performed.** Keep production at
  Viewer `08c3f8a`/controller `4b1f801` until owner review.
- Recommended rollout after explicit authorization: deploy coordinated Viewer
  + controller from this branch with backups/rollback bundles; review and
  enable `write_management_mode = "rolling_window"` in controller config;
  verify `/api/v1/application` runtime identity and unified `/v1/control`
  payload; keep the old snapshot for rollback. Software rollback is not
  physical restoration.
- Phase 10B 24 h endurance remains on frozen `5ed237e` and does **not** cover
  Phase 11 runtime changes; a new frozen candidate/endurance run is required
  before claiming long-duration verification for Phase 11.
- Advanced manual command families remain on their existing separately
  authorized engine/shared lower layers rather than fully extracted into a
  new shared Omarchy transaction package; this is follow-up work.
- Legacy write model remains default until owner explicitly reviews and
  opts in; existing persisted counters are preserved and never silently reset.
- Production RSS high-water investigation and remaining frontend incremental
  rendering items from Phase 10B remain independent follow-ups.
