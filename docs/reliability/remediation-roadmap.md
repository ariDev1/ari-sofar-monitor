# Remediation Roadmap — Phase 8.1

Status: **audit and planning only, 2026-12-26**, baseline `0c0ff37`. No
production code, configuration, database, service or physical control is changed
by this roadmap. Each work package requires separate implementation review,
synthetic regression coverage, deployment authorization and (for any physical
path) explicit operator approval.

Sources:

- [Production reliability audit](production-readiness-audit.md)
- [Measurement integrity audit](measurement-integrity-audit.md)
- [Reliability acceptance plan](reliability-acceptance-plan.md)

## 1. Prioritization rules

1. **WP-00 containment is immediate:** keep automatic dual-PCU selector
   switching disabled, keep current Fixed Passive restoration obligation and
   state intact, do not start new physical experiments, and avoid controller
   restarts while EMS is in `starting`/`restoring` until WP-02 is complete.
2. **Safety P0 first.** EMS-01 must be fixed and regression-tested before any
   re-trial of automatic PCU switching; no amount of final-state green status
   substitutes for temporal gate proof.
3. **Measurement/energy truth before scientific conclusions.** P1 energy
   boundary/coverage and sign errors, plus PCU attribution/inconsistent-selector
   withholding, must be fixed before using Viewer energy/PCU data as scientific
   evidence.
4. **Operational durability before unattended acceptance.** Storage/backup,
   deployment, crash recovery and acceptance harness must be complete before
   claiming 24/7 production readiness.
5. **No weakening of safety invariants.** Corrections must preserve read-only
   FC03 boundary, exact gateway rules/tokens, no automatic retry, raw-before-
   decode durability, audit chains, restoration obligations and no fabrication.
6. **Physical-control changes are separately authorized.** WP-01/WP-02/WP-03/
   WP-08 touch control/selector paths; deployment or re-trial requires explicit
   owner approval and physical safety readiness.

## 2. Work packages

### WP-00 — Immediate containment (operational, no code change)

- **Findings addressed defensively:** EMS-01 and related EMS safety findings.
- **Actions:** confirm `[pcu_dual] enabled=false`, gateway
  `pcu_telemetry.configured=false`/no selector rules, selector `[1]` verified,
  no pending selector restoration; preserve current EMS `active_regulation`
  Fixed Passive `3/0/100/400`, timeout/action `0/0`, original restoration
  snapshot; do not restart controller during start/restore windows; do not run
  further physical experiments or change configs/services until WP-01/WP-02
  gates are verified. Preserve evidence and current autonomous operation.
- **Verification:** read-only status/config/restoration-journal/selector/
  gateway audit confirmation; no writes.
- **Exit:** containment confirmed by operator and read-only evidence.
- **Deployment implication:** none; this is the current safe state.

### WP-01 — EMS safety gating and status truthfulness

- **Findings:** EMS-01 (P0), EMS-02, EMS-03, EMS-04, EMS-09, EMS-10, EMS-11,
  EMS-12.
- **Objective:** make "active regulation" a verified, fresh, generation-bound
  state and make every safety gate consume that truth rather than lease presence.
- **Changes:**
  - PCU dual startup and pre-write gate must require fresh controller-confirmed
    `state == active_regulation` with completed activation/readback,
    overall/readiness matching, controller generation matching lease owner, and
    fresh publication; fail closed on stale/unavailable/fault/starting/
    activating/restoring/communication-lost.
  - Make execution publication timestamp/age independent from snapshot refresh;
    preserve true execution evaluation time and mark execution stale when not
    freshly evaluated.
  - Make `active_regulation` true only for verified `active_regulation` state
    (or add strict `regulation_confirmed`); expose transitional states
    separately.
  - Replace sequential on-demand preflight/restore/recovery reads in snapshot
    mode with validated snapshot reader; release/avoid lease if activation
    cannot complete; bound preflight latency/freshness.
  - Gate PCU actions on decoded protection/fault/BMS eligibility values, not
    just block freshness.
  - Require bounded trial caps or explicit separately authorized continuous
    mode/per-run authorization; emit activation audit event.
  - Renew/verify/release ownership through communication-loss recovery; never
    set active without valid local/gateway lease.
  - Surface supervision exceptions as fail-closed events/stale status; no
    `except Exception: pass`.
- **Verification/regression:** extend `test_pcu_dual_startup_gating.py`
  (lease-only/fault/starting/activating/restoring/comm-loss/stale/generation/
  protection-value/uncertain cases); controller publication-freshness tests;
  active-flag state matrix; slow-reader latency/lock tests; communication-loss
  lease-expiry tests; exception-injection tests; config authorization tests.
  Temporal test asserts first physical write timestamp > confirmed activation
  timestamp.
- **Exit:** no selector/PCC action before confirmed active EMS; published status
  never marks stale execution fresh; all blocker states fail closed; tests pass.
- **Deployment implication:** controller + local acquisition + possibly gateway/
  Viewer semantics; separate owner approval and supervised re-trial required.
  Keep physical path disabled until exit verified.

### WP-02 — EMS crash, recovery and restoration state integrity

- **Findings:** EMS-05, EMS-06, EMS-07, EMS-08, EMS-13.
- **Objective:** every persisted state and failure path fails closed with
  durable evidence and a reachable explicit recovery path; no blind replay or
  bypass.
- **Changes:**
  - Normalize restart from `starting`, `activating`, `restoring`,
    `communication_lost`, `recovery_required` to explicit fail-closed recovery;
    clear ownership, block Start/Transfer, preserve obligation.
  - Every restoration failure (including final readback failure and timeout/
    action mismatch) records durable unresolved/restoration failure, releases
    ownership, and requires explicit read-only reconciliation/fresh-preflight
    restoration; `start_ems`/transfer refuse recovery/non-terminal states.
  - Add checksummed/versioned execution state; distinguish absent vs corrupt;
    fail closed on corruption; make safety-critical persistence failures
    visible/blocking; preserve supervised single-attempt and restoration
    obligations independently.
  - Distinguish pre-transmission target refusal from uncertain target write:
    fresh selector `[2]` readback allows one bounded reserved restore; `[1]`
    verifies completion; unexpected states remain operator-gated; never retry
    target select.
  - Decouple mandatory selector restoration/recovery from trial-ledger
    persistence failure; stop only new transactions on ledger error.
- **Verification/regression:** restart matrix for all states; final-readback/
  timeout/action mismatch; corrupt/unreadable/unwritable state; repeated
  supervised authorization; target `fail_after_apply_next`/uncertain branch;
  restore budget; trial-ledger `OSError` injection. Assert no blind retry, no
  active without authority, selector returns `[1]`, obligations survive.
- **Exit:** defined behavior for every persisted state; recovery paths reachable;
  all failure injections fail closed with durable evidence; tests pass.
- **Deployment implication:** controller/local-acquisition code and state-format
  upgrade; back up state/original snapshot; keep writes disabled during upgrade;
  separate approval.

### WP-03 — Measurement attribution, provenance, mask and unit correctness

- **Findings:** MI-01, MI-03, MI-04, MI-05, MI-06, MI-07, MI-08.
- **Objective:** preserve scientific attribution/provenance and ensure no
  unsupported or unverified read/decode/value appears as fresh/qualified.
- **Changes:**
  - Add fresh self-bit-valid mask gating to local acquisition owner for LOAD/
    EPS/DC-bus/control blocks; explicit skip/capability state; match central
    acquisition semantics.
  - Withhold fresh selected-module PCU measurements/history/session/Viewer
    values/energy on inconsistent selector bracket while preserving raw
    evidence/selector_check; clear module attribution in UI.
  - Expose `0x900E` unit as raw/unresolved (never `%`) in local recorder/API/
    summaries with explicit legacy-row labeling.
  - Preserve/validate snapshot catalogue/version/config/gateway/block
    provenance in Viewer projection; withhold decode on mismatch; set
    `decode_outcome=not_run` for non-success blocks; retain labelled stale
    last-success evidence without duplication.
  - Merge live and persisted last-verified PCU modules consistently in Battery
    Energy Balance without promoting last-verified to live/combined.
  - Validate mask self-bits in auxiliary/metadata paths; retain reviewed
    plan-block identity for partial-mask diagnostics queries.
- **Verification/regression:** synthetic mask-clear/self-bit/malformed;
  inconsistent selector in live/history/session/UI/energy; unit checks;
  catalogue-mismatch provenance; failed-block decode status; PCU restart merge;
  partial-mask query. Add browser coverage for withheld attribution/unit.
- **Exit:** no unsupported request; no fresh/misattributed/percent-mislabeled
  value; provenance survives round-trip; all tests pass.
- **Deployment implication:** Omarchy local acquisition + Viewer/frontend
  deploy/restart; no gateway write changes; evidence historical rows preserved
  with explicit version/label.

### WP-04 — Energy accounting and summary correctness

- **Findings:** MI-02, EN-01, EN-02, EN-03, EN-04, EN-05, EN-06, EN-07.
- **Objective:** make integrated energy, coverage, quality and residuals
  exact for requested windows/restarts/missing data and sign-consistent.
- **Changes:**
  - Fix shared-snapshot `/energy` sign semantics and zero-crossing/per-sign
    integration to match central contract (`negative<0`, `net=positive+
    negative`).
  - Resolve bucket boundary semantics: explicit alignment with effective span
    or clipped intersections; never count whole buckets outside requested
    window; coverage truthful on intersection (no cap masking mismatch).
  - Compute coverage/gaps from valid source observations; PCU coverage from
    actual captures/max gap; quality based on true coverage; no complete with
    missing source.
  - Persist atomic bucket/checkpoint state with device/schema/checksum;
    idempotent partial-bucket merge across restart; explicit corrupt-checkpoint
    recovery event; reset continuity on boot; deep-copy counters under lock.
  - Reject value-as-delta fallback, detect duplicate timestamps, quality/coverage-
    gate partial buckets; paginate or fail closed on 5000-row truncation; make
    rollups full-duration with missing minutes gaps; common timeline for
    battery/PCU/combined/residual arithmetic.
  - Fix offline trial analyzer gap handling or report bridged/unbridged
    explicitly.
- **Verification/regression:** add energy boundary/mid-minute/end-now/hour/day
  tests; trial 873.73 s fixture expected 24.270 Wh; negative sign tests across
  ARI/Labor; missing-source/PCU-sparse coverage; same-minute restart/crash/
  corrupt checkpoint; >5000 rows; residual equality; duplicate/value-only;
  analyzer gap test.
- **Exit:** deterministic constant-power and sign/boundary/restart tests pass;
  residual arithmetic consistent; no silent truncation/false coverage.
- **Deployment implication:** Viewer backend/frontend + Omarchy summaries/
  checkpoint upgrade/restart; no Modbus/control change; historical summaries
  keep explicit pre-fix labels (no evidence rewrite).

### WP-05 — Acquisition and concurrency resilience

- **Findings:** ACQ-01, ACQ-02, ACQ-03, ACQ-04.
- **Objective:** eliminate intrinsic lock waits, retry amplification and
  connection/thread churn while preserving serial timing and failure isolation.
- **Changes:**
  - Shared-snapshot transport: set cache timestamp after fetch completion;
    single-flight/negative cache; classify snapshot timeout/unavailable as
    transport-lost to stop cycle after first failure while preserving raw blocks
    and bounded backoff.
  - Owner publishes immutable completed snapshot buffer; serve snapshot/status
    without cycle lock; short lock for state swap.
  - HTTP/1.1 keep-alive, bounded connection workers/semaphore, socket timeouts,
    safe backlog; pooled client connections.
  - Single cycle driver during commissioning (no concurrent handler loop).
- **Verification/regression:** latency >TTL/4 s timeout tests; concurrent
  snapshot threads during 0.8–0.9 s cycle; multi-client bounded workers/timeouts;
  commissioning cadence test; existing serial/gateway safety tests retained.
- **Exit:** snapshot API p95 <50 ms/max <100 ms during normal cycle; failed
  snapshot cycle ≤1 fetch/near timeout; bounded workers; no cadence regression.
- **Deployment implication:** Viewer + Omarchy local acquisition deploy/restart;
  no device config/write changes.

### WP-06 — Network and resource efficiency

- **Findings:** NET-01, NET-02, NET-03, NET-04, NET-05, RES-01, RES-02, RES-03.
- **Objective:** reduce tunnel traffic, CPU/memory, flash/journal wear for
  low-power/SSH operation without losing payload semantics.
- **Changes:**
  - Compact snapshot payload (remove duplicate last_success/last-verified data,
    compute provenance once) and add gzip/ETag/sequence negotiation; optional
    SSH compression.
  - Viewer shared snapshot cache/single-flight/pooled client; coalesce requests;
    offload decode/serialization; incremental pushed updates.
  - System Log remote polling with sequence cursor/delta, indexed/tail event
    read, stop polling with no subscriber/release hidden stream; same for EMS
    events; bounded cursor catch-up.
  - Persistent history incremental cursors, omit raw unless needed, only visible
    series, summaries for wide windows, combine balance queries/reuse snapshot.
  - Profile/fix Viewer memory plateau and set service budget; optimize gateway
    RTU thread-per-op/log volume; reduce per-block ownership checks/fsyncs or
    prove slow-flash bounds; tunnel blackhole recovery bound/host-key verification.
- **Verification/regression:** payload-size/compression contract tests; multi-
  client fetch-rate test; event-delta/large-log performance/reconnect; history
  incremental/payload tests; memory/thread/fd soak; serial timing invariant and
  slow-fsync tests; tunnel stall test.
- **Exit:** active tunnel traffic reduced ≥5× from measured baseline; steady-
  state event poll <2 KB; snapshot p95/event-loop targets; RSS plateau below
  agreed budget; thread/log/fd bounds; no protocol semantics loss.
- **Deployment implication:** Viewer/frontend + Omarchy local acquisition +
  gateway/tunnel units; staged/authorized deployment; no physical control.

### WP-07 — Storage footprint, write amplification and read-only safety

- **Findings:** STG-01, STG-06, STG-07.
- **Objective:** bound disk footprint/write wear and guarantee read-only
  queries have no filesystem side effects while preserving evidence.
- **Changes:**
  - Add backup destination free-space preflight; document/provide external or
    alternate target path.
  - Characterize/reduce continuous write amplification (Labor continuous mirror,
    transactions/indexes/WAL/checkpoint policy); set explicit disk budget/
    retention equilibrium; for legacy/new stores evaluate bounded compaction/
    incremental auto-vacuum under operator-approved maintenance without
    weakening durability.
  - Add missing-WAL-SHM sidecar guard to all read-only SQLite open paths; return
    explicit unavailable without creating sidecars.
- **Verification/regression:** low-disk backup refusal; synthetic steady-state
  write-byte and allocated-size budget tests; retention/compaction integrity/
  evidence-hash equality; missing-sidecar filesystem non-mutation tests.
- **Exit:** free space reserve maintained; write rate reduced to agreed budget;
  DB footprint bounded under retention; read-only queries create no files.
- **Deployment implication:** Requires operator-approved maintenance/backup
  target and offline compaction only after verified backup; never auto-VACUUM
  live production or delete WAL/SHM manually.

### WP-08 — Event journal, System Log and physical audit integrity

- **Findings:** STG-02, STG-03, STG-04, STG-05.
- **Objective:** no silent event/audit loss and complete tamper-evident physical
  selector write history.
- **Changes:**
  - EventLog scan newest valid row across segments; repair/truncate corrupt tail
    or start new segment; loop writes; dir fsync on segment creation; report
    skipped corruption; fix rotation deletion ordering.
  - System Log writer retries store initialization with backoff; counts/reports
    dropped events on storage failure; exposes recovery state.
  - With separate explicit physical-control approval, persist every selector
    write attempt/ack/readback/failure/restoration into durable hash-chained
    audit (or chained extended journal) and project read-only into System Log;
    do not fabricate backfill.
  - Remote event recovery uses existing sequence cursors with bounded multi-page
    fetch; explicit gaps; retain RAM-only limitation clearly or persist under
    approved policy.
- **Verification/regression:** truncated tail/corrupt segment/crash rotation;
  open-failure recovery/drop counts; per-write chain verification/System Log
  projection; >1000-event cursor catch-up; sequence/hash/order tests.
- **Exit:** no silent loss, strict sequence/hash continuity, all physical selector
  writes auditable, remote catch-up complete or explicit gap.
- **Deployment implication:** Viewer + Omarchy local acquisition + gateway/
  controller journals; physical audit changes require explicit approval/restart;
  preserve existing journal/audit compatibility.

### WP-09 — Complete backup, restore and emergency recovery

- **Findings:** DEP-05 (interacts with STG-01 and WP-07).
- **Objective:** a verified, repeatable complete-host recovery set and restore
  drill for all operational/evidence stores and sidecars.
- **Changes:**
  - Define per-host manifest covering measurement, System Log, control audit,
    EMS research, local summaries/energy checkpoints/protection state/events,
    EMS controller state/original snapshot/journal/trial ledger, PCU last-
    verified, configs, deployed manifests, restoration journals/control
    snapshots, and token backup/rotation policy (without printing secrets).
  - Add capacity preflight, external/off-site target support, no-hardlink
    fallback or explicit refusal, scheduled verified backup (separately
    authorized), periodic restore rehearsal.
- **Verification/regression:** synthetic/sandbox multi-store backup/restore
  round-trip with hash chains/sidecars; low-disk/no-hardlink; missing-store
  detection; restored host integrity checks and restoration obligation tests.
- **Exit:** verified complete backup set exists; restore to new paths passes all
  checks/hash equality within documented window; backup refuses safely without
  capacity; host recovery procedure proven.
- **Deployment implication:** Requires separate storage/capacity reclamation and
  operator approval; no production DB destructive operation.

### WP-10 — Deployment, configuration, lifecycle and access hardening

- **Findings:** DEP-01, DEP-02, DEP-03, DEP-04, DEP-06, DEP-07, DEP-08, DEP-09,
  DEP-10.
- **Objective:** make boot/update/rollback reproducible, immutable, fail-closed
  and least-privilege on all supported hosts.
- **Changes:**
  - Align systemd templates/example configs or document user-unit deployment;
    add gateway `--check`; ensure sandbox paths writable/readable.
  - Execute immutable snapshot launcher; remove mutable root from child
    `PYTHONPATH`; include launcher in fingerprint.
  - Prune unreferenced deployment snapshots with active/previous retention;
    clean failed staging.
  - Lock dependencies with hashes, reinstall project on version/packaging change,
    record freeze/Python version, validate exact versions, use per-deployment/
    transactional venv.
  - Reject unknown main config/`[service]` keys; make schema guard fail closed
    when DB exists but unreadable; verify before activation/rollback.
  - Add snapshot/controller tunnel ordering, reconcile hardened units (pinned
    host key/dedicated identity), readiness distinguishes offline/paused,
    checkout linger and auto-start/Labor-tunnel intent.
  - Apply `UMask=0077`/0600 permissions to all evidence/config/state files;
    operator-approved chmod existing files and rotate/remove obsolete backup.
  - Define/report cross-host compatibility matrix/version contract checks.
- **Verification/regression:** template/config sandbox tests; dirty-root restart/
  import-path test; snapshot pruning/rollback; version-only reinstall/constraint
  test/failed-update rollback environment; unknown-key/schema-fail-closed tests;
  tunnel ordering/readiness/unit drift; file-mode/runtime umask tests; version
  matrix status.
- **Exit:** shipped templates start cleanly; reboot from dirty tree runs exact
  snapshot; bounded snapshots; reproducible dependencies; strict config/schema
  guards; correct unit set/order/linger; private files ≤0600; versions declared.
- **Deployment implication:** lifecycle/unit/config/packaging changes require
  authorized deploy/restart; permission cleanup and Labor-tunnel decision need
  operator approval; no production change in this audit.

### WP-11 — Acceptance harness, observation and scientific sign-off

- **Findings:** DEP-11 (plus verifies all other work packages).
- **Objective:** turn the acceptance plan into a committed, repeatable,
  synthetic-first validation and live read-only observation capability.
- **Changes:**
  - Implement deterministic reference suite (including trial 873.73 s fixture,
    sign/boundary/restart/mask/PCU attribution/provenance cases), accelerated
    long-duration simulator, synthetic failure-injection suite, concurrent API
    stress harness, restart/crash/power-loss/disk-full tests, resource/storage
    monitor, backup/restore and deployment/reboot drills.
  - Implement read-only 72 h/7-day observation runner with pre-registered
    thresholds, explicit gap classification, machine-readable pass/fail and
    no Modbus/write/config/service mutation.
  - Add missing focused tests listed per work package; keep existing safety/
    evidence tests intact; run risk-based validation per `docs/testing-workflow.md`.
- **Verification/regression:** acceptance harness self-tests; synthetic suite
  passes reproducibly; live observation produces complete evidence with no
  unexplained threshold failures; independent reviewer sign-off.
- **Exit:** 72 h read-only observation passes; seven-day acceptance plus
  restart/backup/reboot drills passes; unproven items explicitly listed;
  scientific measurement/energy conclusions restricted to supported semantics.
- **Deployment implication:** Tooling/docs/fixtures; no production stress or
  physical writes. Any production maintenance/restart drill separately
  authorized.

## 3. Finding-to-work-package coverage

| Work package | Findings (all covered once) |
|---|---|
| WP-01 | EMS-01, EMS-02, EMS-03, EMS-04, EMS-09, EMS-10, EMS-11, EMS-12 |
| WP-02 | EMS-05, EMS-06, EMS-07, EMS-08, EMS-13 |
| WP-03 | MI-01, MI-03, MI-04, MI-05, MI-06, MI-07, MI-08 |
| WP-04 | MI-02, EN-01, EN-02, EN-03, EN-04, EN-05, EN-06, EN-07 |
| WP-05 | ACQ-01, ACQ-02, ACQ-03, ACQ-04 |
| WP-06 | NET-01, NET-02, NET-03, NET-04, NET-05, RES-01, RES-02, RES-03 |
| WP-07 | STG-01, STG-06, STG-07 |
| WP-08 | STG-02, STG-03, STG-04, STG-05 |
| WP-09 | DEP-05 |
| WP-10 | DEP-01, DEP-02, DEP-03, DEP-04, DEP-06, DEP-07, DEP-08, DEP-09, DEP-10 |
| WP-11 | DEP-11 |
| **Total** | **58 findings** (P0 1, P1 21, P2 28, P3 8) |

Each finding has a unique ID and is assigned to exactly one primary work
package; all finding fields (classification, source, evidence, consequences,
correction, regression coverage, acceptance criteria, deployment implications)
are documented in the two audit reports.

## 4. Suggested sequence and gates

1. **Gate G0 (now):** WP-00 containment verified; no new physical experiments.
2. **Gate G1 (safety/truth):** WP-01 and WP-02 complete and synthetic
   regression-verified; keep physical writes disabled; external review of
   first-write-after-activation temporal test. Only after this may a separately
   authorized supervised selector trial be considered (with WP-03/WP-08 audit/
   attribution fixes also required before trusting PCU evidence).
3. **Gate G2 (scientific measurement/energy):** WP-03, WP-04, WP-08 relevant
   audit/attribution fixes complete; deterministic reference + trial fixture
   pass; independent scientific reviewer signs off supported/unresolved
   classifications.
4. **Gate G3 (operational durability):** WP-05, WP-07, WP-09, WP-10 complete;
   storage reserve/backup/restore/deployment/config/access checks pass.
5. **Gate G4 (efficiency):** WP-06 complete or explicitly risk-accepted with
   measured traffic/memory budgets; low-power target decision made.
6. **Gate G5 (acceptance):** WP-11 harness + 72 h read-only observation passes;
   then seven-day acceptance with authorized staging restart/backup drills;
   final readiness statement lists remaining unproven items.

Dependencies: WP-01/02 are prerequisite to any physical re-trial; WP-07/09
storage/backup must precede WP-11 live observation because observation without
a verified backup/rollback set is not acceptable; WP-03/04 must precede
scientific energy sign-off; WP-05/06/10 can proceed in parallel with synthetic
testing but must be deployed before G5. P3 items (ACQ-04, MI-06, EN-07, NET-05, RES-02/03, STG-06, DEP-10)
are scheduled last or alongside their related package; MI-08 is P2 and is
handled in WP-03, but remain required unless the operator explicitly and
knowingly risk-accepts a specific item with documented rationale.

## 5. Current disposition

Until G1–G5 are passed, the platform should be treated as **read-only
monitoring/research evidence under active supervision, not accepted unattended
production or scientific authority**. Keep the current autonomous Fixed Passive
state and restoration obligation untouched; do not enable automatic PCU
selector switching; do not perform physical writes or experiments; and use the
[reliability acceptance plan](reliability-acceptance-plan.md) as the objective
gate for any future readiness claim.
