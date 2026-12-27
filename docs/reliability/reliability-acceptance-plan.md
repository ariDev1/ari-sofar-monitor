# Reliability Acceptance Plan — Phase 8.1

Status: **plan only**, 2026-12-26, baseline `0c0ff37`. This plan defines how
to prove the corrections from the [remediation roadmap](remediation-roadmap.md)
before resuming unattended scientific operation or any further physical
experiment.

Audit context:

- [Production reliability audit](production-readiness-audit.md)
- [Measurement integrity audit](measurement-integrity-audit.md)

Implementation note (Phase 8.3): the committed synthetic/read-only observation
harness, resource/measurement/gap/recovery checks and failure-injection suite
are documented in the [Phase 8.3 validation record](phase8-3-validation.md);
exact production prerequisites and the current NO-GO/conditional-GO decision
are in the
[consolidated production readiness assessment](production-readiness-assessment.md).
No live 72-hour or seven-day observation has been run in this work; the plan
below remains the authoritative acceptance procedure.

Implementation note (Phase 8.5C): the harness now also supports the deployed
split architecture directly (`--architecture owner_snapshots` /
`--owner-config`). Each independent RAM-first acquisition owner is observed
through its authenticated read-only `/v1/health`, `/v1/snapshot` and
`/v1/status` APIs with per-owner PID, summary store, watch path and energy
checkpoint configuration on ARI Omarchy and Labor Toshi. Per-device acquisition
continuity, block/measurement integrity, selected/dual PCU attribution,
integrated-energy counter/checkpoint continuity, communication gaps, resource
usage and SQLite/checkpoint recovery are evaluated from those owner APIs and
local read-only evidence. Continuous Viewer SQLite measurement recording and
Viewer uptime are not required; an optional Viewer URL probe is recorded as
informational only and Viewer shutdown/restart is tolerated. The existing
`viewer_sqlite` mode remains selectable as a legacy rollback/acceptance path,
and existing acceptance threshold keys/defaults and fail-closed rules are
preserved. Offline/synthetic verification and independent-review disposition
are recorded in the
[Phase 8.5C lightweight acceptance harness review](../research/phase8-5c-lightweight-acceptance-harness-review-20261227.md).

Implementation note (Phase 8.7C acceptance-integrity fixes, AUD-13–AUD-17):
the harness now treats the energy/counter, owner-event and EMS-controller
evidence as independently validated evidence rather than trusting sample-level
flags:

- **Signed net energy (AUD-13):** a decrease in a signed net-energy counter
  (`*_net_wh`, PCU `net`) is accepted only when the paired positive and
  negative-magnitude directional counters are present, non-decreasing and
  exactly explain `net = positive - negative` over the interval. Unexplained
  signed net decreases, unsigned/component decreases and resets of all
  components remain fail-closed counter-reset violations (or explicitly
  annotated external maintenance classifications).
- **Between-sample cycle failures (AUD-14):** the observer also reads each
  owner's retained `/v1/events` journal incrementally and uses cumulative
  `cycle_count`/`successful_cycles`/`failed_cycles` deltas plus independently
  recomputed event hash-chain continuity to detect failed acquisition cycles
  that occurred between observer samples. Detected failures are surfaced as
  cycle episodes; unexplained failures and event/counter inconsistencies fail
  closed, and retained event hash/sequence tampering is a failure.
- **Independent snapshot validation (AUD-15):** required essential block
  presence, per-block capture timestamps relative to the owning cycle/snapshot,
  freshness/age bounds, full block provenance (device/owner/gateway/protocol/
  session/sequence/catalogue/config/read-only markers) and capability-mask
  exception evidence (fresh, self-bit-valid mask words, actual unsupported
  address bits) are independently checked. Missing or fabricated skips,
  unsupported-by-mask misclaims and stale/unknown masks fail closed.
- **Read-only ARI EMS supervision (AUD-16):** an owner manifest may optionally
  include an EMS controller entry (`"ems_controller": {"url": ..., "token_file":
  ...}` or equivalent `ems`/`ems_url` form). When present, the read-only GET
  observer validates `/v1/status`, `/v1/execution` and `/v1/events`:
  supervision health/freshness, independently recomputed regulation
  confirmation prerequisites, ownership/generation and local-acquisition lease
  coherence, normal/failed restoration obligations and immutable original
  snapshot digest continuity, and hash-chained physical-write history against
  `write_count_boot`. Labor (or any owner without an EMS entry) reports
  `ems.configured=false` / `applicable=false` without being penalized.
- **Bounded streaming evaluation (AUD-17):** persisted observation samples are
  parsed once as a bounded-memory stream in `observe` (including
  restart/resume) and `validate`; per-endpoint latencies use bounded quantile
  tracking, evidence lists are bounded, and full-file sample lists are no
  longer accumulated. Observer resume preserves sample numbering and owner/EMS
  event cursors from streamed evidence.

Focused synthetic regressions for these fixes are in
`tests/test_phase8_7c_acceptance_integrity.py` (plus the existing Phase 8.3 /
8.5C acceptance suites).

Implementation note (Phase 8.7F acceptance-integrity fixes, AUD-22–AUD-24):

- **Signed net-energy consistency in both directions (AUD-22):** every signed
  net-energy change (increase or decrease) is validated, not only decreases.
  Paired positive/negative-magnitude components must be present and
  non-decreasing, both samples must satisfy `net = positive - negative`, and
  the net delta must exactly equal `delta(positive) - delta(negative)`.
  Fabricated increases, component resets and unexplained decreases fail closed;
  legitimate increases are tracked separately from decreases.
- **EMS gateway lease presence, expiration and renewal continuity (AUD-23):**
  while EMS ownership is held, the controller's gateway lease must be present
  with matching lease/owner/mode, valid bounded TTL/timestamps/remaining
  metadata and must not be expired relative to the evidence publication or
  observation time. Across samples the lease identity and acquisition time
  stay coherent, `renewed_at` never regresses and renewals may not skip past
  the previous lease TTL; malformed, missing, expired or discontinuous leases
  fail closed under `ems_ownership`.
- **Exact threshold decisions and bounded descriptive percentiles (AUD-24):**
  P95 acceptance decisions use exact streaming threshold counters: the check
  passes only when `count_at_or_below_threshold * 100 >= total_count * 95`
  against the configured `max_api_p95_ms` threshold. Bounded 1 ms histogram
  buckets retain count and maximum sample value and remain descriptive only,
  explicitly labelled approximate in summaries; constant values still
  round-trip without a ceiling jump when evaluation switches from exact
  retention to the histogram. Memory stays independent of observation
  duration, and exact threshold decisions match the independent nearest-rank
  reference without false acceptance or false rejection.

Focused synthetic regressions for these fixes are in
`tests/test_phase8_7f_signed_net_energy.py`,
`tests/test_phase8_7f_ems_gateway_lease.py` and
`tests/test_phase8_7f_quantile_continuity.py`; test-runner approval/default
policy regressions are in `tests/test_phase8_7f_test_runner_policy.py`.

## 1. Principles

1. **Synthetic and isolated first.** All failure injection, crash, disk-full,
   concurrency, reboot and restore tests run on isolated temp databases,
   fake/loopback transports, fixtures and staging hosts. No disruptive test is
   run on the production acquisition/EMS/hardware.
2. **Pre-register thresholds per installation.** Thresholds below are derived
   from configured cadence/budgets, document contracts, tolerance bounds or the
   measured pre-run baseline. Record the baseline and exact threshold before an
   observation window. Never relax a threshold after seeing a failure to make a
   run pass.
3. **Fail on unexplained deviation.** A single unexplained gap, lost sample,
   wrong attribution, silent truncation, failed persistence or unverified
   restoration is a failure even if most metrics are green. External outages
   are accepted only when explicitly detected, classified and reported without
   fabricating data.
4. **Read-only production observation.** The 72-hour and seven-day acceptance
   runs must not add Modbus requests, writes, selector actions, configuration
   changes, service restarts or database maintenance. Restart/crash/reboot
   drills belong in isolated staging unless separately authorized maintenance
   with an approved restoration/rollback plan.
5. **Preserve raw evidence.** Acceptance runners store machine-readable
   pass/fail summaries plus referenced raw evidence; they never overwrite
   production evidence or credentials.
6. **Separate physical authority.** Passing this plan does not authorize
   physical writes. Any future automatic dual-PCU or EMS physical trial needs
   its own explicit operator authorization, physical safety readiness and
   bounded commissioning procedure.

## 2. Validation layers

### Layer A — Deterministic reference measurements

**Goal:** prove register decode, units/signs, catalogue identity, timestamp and
snapshot/history/energy derivation against fixed synthetic vectors.

Required cases:

- Known raw words → expected decoded values for AC/PV/battery, signed LOAD/EPS,
  PCU state/electrical/identity, BMS protection/alarms/version, `0x900E`
  unresolved unit (`raw`/unresolved, never `%`), energy counters high-word-first.
- Catalogue mismatch/unsupported/capability-mask clear/self-bit-clear/missing
  mask → no request and explicit `unsupported`/`unknown`, never zero.
- Selector bracketing mismatch `[1]→[2]` → attribution withheld in snapshot,
  history, session recording, Viewer and energy; raw evidence retained.
- Missing/failed/stale blocks → no fabricated values; failed block never claims
  `decode_outcome=success`; stale last-success labelled.
- Histories and exports byte/value identical across restart/restore; snapshot
  projection preserves catalogue/config/gateway provenance.
- Energy reference cases:
  - constant 100 W over 873.730 s → 24.270 Wh within quantization;
  - partial-start/partial-end/current-minute/hour/day boundaries;
  - same-minute restart preserving partial bucket exactly once;
  - crash between checkpoints losing at most declared checkpoint interval with
    explicit gap/counter-reset;
  - corrupt/truncated/wrong-device checkpoint fail-closed/visible;
  - missing source, sparse PCU captures, duplicate timestamps, value-only
    samples, >5000-row windows, rollup missing-minute cases;
  - signed E+/E−/net identity across ARI/Labor routes (`net = positive +
    negative`), zero-crossing split, residual arithmetic.

**Exit:** every case matches expected values with no exception; deterministic
suite reruns identically.

### Layer B — Accelerated long-duration simulation

**Goal:** exercise retention, energy buckets, event rotation, scheduler and
resource bounds without waiting days.

- Virtual-clock/accelerated 72 h and 7 day simulation using production cadence
  settings (`poll_interval_s=1.0`, `cycle_budget_s=0.90`,
  `max_control_blocks_per_cycle=3`, PCU 30/60 s, protection 5 s, energy max gap
  90 s, 6 h retention or configured retention, System Log budget 50 MB).
- 7,200-cycle and 600,000-cycle synthetic runs with observed serial latency
  distributions including jitter and occasional timeout/failure injection.
- Assertions: essential/protection freshness, max control blocks/cycle, cycle
  budget/overrun accounting, energy bucket continuity, summary rollup coverage,
  event rotation/retention, SQLite/WAL bounded growth, deterministic reference
  values unchanged after long run.
- Include slow-fsync (200–500 ms) and slow-disk tests for PCU/ownership paths.

**Exit:** all invariants hold with no unexplained overrun, staleness, energy or
coverage error; resource/file growth bounded.

### Layer C — Synthetic communication and failure injection

**Goal:** prove fail-closed behavior and recovery for every failure class.

- Gateway/serial/network: timeout, CRC/frame error, truncated response, late
  response, quarantine/recovery, no retry, 20 ms gap, ownership expiry/revoke/
  restart/conflict, duplicate/nonce refusal.
- Snapshot tunnel: timeout, stale/unavailable block, identity mismatch,
  degraded latency >cache TTL, dropped connection, partial JSON, slow SSH
  blackhole; assert ≤1 snapshot fetch per failed cycle, backoff/recovery, no
  fabricated values and explicit gap reporting.
- EMS: fault, starting/activating/restoring, communication loss, manual
  takeover, lease expiry, lock contention, state corruption, persistence
  failure, uncertain write, final restoration readback failure, timeout/action
  mismatch, crash during every persisted state.
- PCU selector: startup gate with lease-only/EMS-fault/stale/wrong-generation,
  active protection/fault/BMS, selector mismatch, uncertain target write with
  selector 2, restore pre-transmission refusal, restore failure/extinction,
  trial-ledger persistence error, corrupt restoration journal.
- System Log/event journal: truncated tail, corrupt last segment, store open
  failure, queue overflow, WAL checkpoint blocked, remote >1000-event cursor
  recovery, Viewer offline/restart.
- Energy/storage: disk full, read-only filesystem, missing WAL/SHM sidecar,
  checkpoint corruption, retention clock jumps, backup low space/no hardlink.

**Exit:** every failure is detected and classified; no write/fabricated value
after failure; recovery path verified; no silent loss; audit/restoration
obligations preserved.

### Layer D — Concurrent API stress

**Goal:** verify responsiveness and isolation under multiple clients.

- Synthetic isolated service with 2–5 browser-like clients plus ≥10 concurrent
  readers/export/WS clients for 10–15 minutes and an accelerated 24 h run.
- Endpoints: `/latest`, `/diagnostics`, `/battery-energy-balance`,
  history/local-history, System Log HTTP/WS, exports, storage overview.
- Metrics: request p50/p95/p99/max, 5xx/timeouts, status per endpoint,
  snapshot fetch rate, bytes/s, event-loop lag, thread/fd/RSS, DB busy/locks.
- Pass thresholds (also in §4): no unexplained 5xx/timeout; event-loop p95
  <100 ms; snapshot API p95 <50 ms/max <100 ms during normal cycle; Viewer→
  Omarchy snapshot fetch rate ≤~2/s independent of 5 clients; bounded workers;
  thread/fd/RSS flat.

**Exit:** stable metrics, bounded memory/threads, no acquisition cadence or
energy/attribution regression.

### Layer E — Restart, crash and recovery tests

**Goal:** prove durability and safe state transitions.

- Graceful SIGTERM stop/start; SIGKILL mid-write/mid-cycle/mid-retention; SQLite
  WAL reopen; integrity/foreign-key checks; no lost committed raw block, no
  duplicate cycle/measurement, partial evidence preserved/labelled.
- EMS state transitions across restart for all persisted states including
  `starting`, `activating`, `restoring`, `communication_lost`,
  `recovery_required`; assert fail-closed, no blind replay/retry, restoration
  obligation reachable, ownership released/reacquired correctly.
- Local acquisition restart: energy partial bucket merge, checkpoint fallback
  event, PCU continuity reset, last-verified capture reload labelled
  `last_verified`.
- Viewer restart: remote event first-reception metadata reset explicit, cached
  snapshot rebuilt, no stale data labelled fresh.
- Isolated host reboot/power-loss drill: approved services start in intended
  order, linger/unit behavior, no duplicate owners, restoration obligations
  block unsafe start/stop.

**Exit:** all recovery assertions pass; no silent loss/duplication; every stuck/
corrupt condition has explicit recovery state and operator/read-only path.

### Layer F — Resource and storage monitoring

**Goal:** prove suitability for continuous operation and future low-power host.

- Sample every 10–30 s (or via bounded psutil/proc reader) during accelerated
  and live read-only runs: RSS/PSS, peak RSS, threads, fds, CPU, event-loop lag,
  process I/O bytes, main/WAL/SHM sizes, freelist/reusable bytes, filesystem
  free bytes, retention state, System Log size/queue/dropped, backup metadata.
- Track write amplification, SSD/flash write rate and DB physical growth after
  retention window established.
- Synthetic load profiles: 1 Hz acquisition + 1 Viewer + 5 Viewers + System Log
  open/closed + history visible/hidden + exports.

**Exit:** thresholds in §4 hold over duration; no monotonic leak or unbounded
growth; write amplification reduced to pre-agreed budget.

### Layer G — Read-only 72-hour observation

**Preconditions:** all P0/P1 work packages deployed in isolated acceptance first
and verified; production configuration validated (strict config, unit/tunnel
alignment, permissions); automatic dual-PCU disabled; no pending restoration
unresolved; fresh verified backup/rollback bundle available on external/adequate
storage; operator approval.

**Procedure:**

- Observe existing production services without adding Modbus requests, writes,
  selector activity, service restarts, config changes, DB maintenance or stress.
- Record start/end UTC, host manifests/version/schema/contract, configuration
  digests, baseline metrics, and all sources; collect existing logs/events/
  summaries snapshots read-only at start/end and periodically without mutating
  production.
- Run a read-only external collector at a bounded cadence that reads owner
  `/v1/health`, `/v1/snapshot` and `/v1/status` APIs plus local `/proc`/summary
  store/checkpoint metadata only (document its added request rate and ensure it
  does not distort thresholds; prefer existing monitor cadence or minimal
  1/5 s). Do not require continuous Viewer SQLite recording or Viewer uptime;
  the lightweight shared-snapshot Viewer is an optional, non-gating probe.
- Include at least one naturally occurring tunnel/WiFi event or, if none, note
  absence; do not inject disruption.
- Daily review records; no threshold changes.
- Final report lists every gap/failure with classification, start/end, cause,
  evidence reference and whether it violates acceptance.

**Pass:** all thresholds in §4 for entire 72 h with zero unexplained failures.

### Layer H — Seven-day acceptance period

**Preconditions:** 72 h passed; corrective actions for any findings verified;
separately authorized maintenance window/staging available for restart/backup
drill; verified complete backup set exists (or external target provisioned).

**Procedure:**

- 168 h continuous read-only observation under all 72 h invariants.
- Include one controlled restart (authorized maintenance, documented, no
  physical write) and one isolated/staging crash/power-loss recovery drill;
  one browser/tunnel reconnect; one retention rollover; one complete
  backup/restore rehearsal to new paths on separate storage; verify all stores,
  sidecars, audit chains, restoration obligations and evidence hashes.
- Re-run deterministic reference suite before/after period and compare live
  electrical uncertainties against declared quantization/sensor bounds without
  interpolation/substitution.
- Confirm version/compatibility matrix across hosts and storage/free-space
  reserve; verify no policy/retention/config drift.

**Pass:** all 72 h invariants hold over 168 h plus restart/backup/reboot
evidence; zero unexplained exceptions; operator sign-off with explicit
unproven-items list.

## 3. Measurable acceptance thresholds and justification

Thresholds are per configured installation unless stated; derive from
configuration/contracts and record baseline before the window. Where a measured
healthy baseline exists (2026-12-26 trial/baseline: cycle mean ~0.78 s, max
~0.96 s, control max 3, protection/essential stale 0, PCU exposures ~6 s,
snapshot baseline p50 ~589 ms due lock) it calibrates the requirement but does
not excuse defects.

| Area | Measurable threshold | Engineering justification |
|---|---|---|
| Measurement provenance | 100% successful persisted blocks have raw words, request/response timestamps, catalogue/decoder identity; 0 fabricated/interpolated values; 0 failed blocks claiming decode success. | Core evidence invariant/contracts in `measurement-integrity.md`; prevents silent falsification. |
| Attribution | 100% PCU selected-module values in snapshots/history/energy have consistent selector before/after; 0 fresh values on inconsistent bracket. | Wrong-module attribution would invalidate PCU energy/identity claims. |
| Register/mask discipline | 0 requests to mask-unsupported or mask-unknown addresses; 100% mask self-bit validation; explicit skip outcome recorded. | Read-authorization safety invariant; prevents unapproved register access. |
| Acquisition freshness | For each enabled device, every cycle either succeeds with essential blocks within configured `max_age_s` or records explicit failure; 0 stale/unusable snapshots unreported; no unexplained cycle gap >2×poll interval (≤2 s at 1 Hz). | Detects silent starvation vs real comm failure. |
| Cadence | p95 cycle duration ≤ configured `cycle_budget_s` (0.90 s); max ≤ `poll_interval_s` (1.0 s); 0 unexplained overruns/dropped essential samples. | Preserves 1 s sampling and protection freshness; existing baseline already meets it. |
| Protection freshness | 100% of protection/BMS blocks fresh per configured cadence after documented warm-up; max gap not exceeding cadence cap; 0 stale protection while autonomous/PCU action permitted. | Safety evidence must be current for control/attribution. |
| Snapshot/API latency (local) | `/v1/snapshot` p95 <50 ms, max <100 ms while cycle runs; 10 concurrent clients do not delay acquisition. | Removes intrinsic ~0.6–0.9 s lock wait that amplifies tunnel failures. |
| Viewer/tunnel availability | Local snapshot endpoint ≥99.9% success outside declared maintenance; any tunnel outage explicitly reported in Sources & gaps with start/end/cause; 0 fabricated stale values; recovery without retry storm (≤1 fetch per failed cycle). | Rewards correct gap reporting; prevents amplification of external outage. |
| Multi-client efficiency | Viewer→Omarchy snapshot fetch rate ≤~2/s with up to 5 clients, sublinear bytes scaling; steady-state System Log no-new-event poll <2 KB; history refresh incremental (no duplicate IDs); active tunnel traffic reduced ≥5× from measured ~0.7 MB/s baseline. | Directly addresses 4.34 GB/6 h measurement and low-power/SSH constraints. |
| Energy correctness | Constant 100 W over requested duration produces requested-duration energy within declared quantization (or explicit bucket-aligned effective span with truthful coverage); `negative_kwh<0`, `net=positive+negative`; residual = battery−combined at displayed precision; 0 truncated windows reported calculated. | Scientific accounting must not over/under-count at boundaries; trial 24.993 vs 24.270 must not recur. |
| Coverage/quality | 0 buckets marked complete with <100% valid source coverage; coverage computed on actual source observations/intersection, not snapshot ticks/capped 1.0; partial/missing/gap explicit; rollup expected duration full bucket. | Prevents concealment of missing samples. |
| Retention/storage | Cleanup success on ≥99% scheduled attempts; `last_success_at` age ≤2×cleanup interval unless bounded backlog; end state `consecutive_failures=0`, `backlog=false`, `last_error=null`; WAL bounded near autocheckpoint working set; main DB allocated size stable after working window (or explicit bounded compacted budget); free space never below pre-registered reserve. | Prevents unbounded growth/disk-full; existing cleanup succeeds but footprint/free space fails current reserve. |
| Disk reserve | Maintain reserve `max(1 GiB, 5% filesystem)` plus projected WAL and backup working space; backup preflight refuses when destination lacks source size + reserve; no low-disk warning at end. | Current 4.5% free violates and blocks backup; protects acquisition durability. |
| Disk writes | Steady-state write amplification measured and reduced to pre-agreed budget (target materially below current ~7.7 GB/h); no monotonic WAL/DB growth; flash-write estimate documented. | Embedded flash wear/I/O contention; requires profiling after fixes. |
| Resources | After 1 h warm-up, Viewer RSS slope non-positive or ≤10% total growth over 72 h, no monotonic growth; agreed steady-state budget (target <200 MB for embedded readiness) and peak bounded; thread/fd count flat; event-loop/API p95 within baseline + documented noise margin. | Detects leaks/queue growth; current ~848 MB/1.8 GB peaks is unbounded risk. |
| Event/audit integrity | 100% physical selector writes/restoration (if any future path enabled) have durable hash-chained audit with request/ack/readback; event sequence strictly increasing, hash-linked; 0 silent dropped events; remote recovery covers all retained events with gaps explicit. | Tamper-evident safety/audit invariant; current STG-04/02/03/05 fail. |
| Read-only boundary | During 72 h/7 d observation: zero physical command transmissions (`physical_commands` delta 0, gateway write requests 0, EMS `write_count_boot` unchanged, selector remains `[1]`); no registers outside reviewed allowlist. | Non-negotiable boundary. |
| Restart/crash recovery (synthetic/staging) | Graceful stop within systemd/lifecycle timeout (≤30/40 s) with ownership release; SIGKILL/staging power-loss reopens DB with `quick_check`/`integrity_check` ok, FK violations 0; no lost committed raw block/duplicate cycle; all persisted EMS states map to fail-closed defined behavior; restoration obligations preserved/reachable. | Fills current crash/power-loss gaps without disrupting production. |
| Concurrency stress | 10–15 min ≥2 browser-like + ≥10 concurrent read/export/WS clients: 0 HTTP 5xx/timeouts, bounded slots released, p95 within pre-run margin, memory/threads bounded, no DB busy errors. | Proves responsiveness/failure isolation under unattended multi-consumer load. |
| Backup/restore | Complete configured backup set to separate target with capacity preflight; restore to new paths; all store integrity/foreign-key checks pass; evidence/audit hashes and restoration obligations equal; backup metadata records covered stores/exclusions; restore drill within documented maintenance window. | Current missing full-set backup cannot support disaster recovery. |
| Deployment/version | Manifest revision/version == installed distribution/lock == host-reported; schema matches; strict config rejects unknown keys; schema guard fails closed; approved service/unit set starts on isolated reboot; private evidence/config/state files ≤0600 in dirs ≤0700; host-key-pinned tunnels/order verified. | Reproducibility, rollback and access-boundary requirements. |
| Deterministic reference continuity | Fixed synthetic fixtures produce identical decoded/calculated/energy/provenance results before/after run; live electrical comparisons within documented quantization/sensor uncertainty with all residuals reported. | Ensures fixes do not alter scientific semantics; quantization limits truth claims. |

## 4. Pass/fail, stop conditions and evidence package

### Abort/stop conditions for a live read-only observation

Stop the observation run (without disrupting production) and classify as failed
if any of the following occurs:

- unexplained essential/protection staleness, stale snapshot reported fresh,
  wrong module attribution, fabricated/missing-zero measurement;
- any physical write/selector command or unauthorized Modbus request;
- unresolved restoration obligation change, control/audit state
  inconsistency, or silent dropped System Log/event records;
- storage free space below reserve, retention failure/backlog unexplained,
  WAL/DB runaway growth or backup failed/unavailable;
- unexplained API 5xx/event-loop saturation/memory leak/thread growth;
- any threshold failure not fully explained by a documented external outage
  with correct no-fabrication behavior.

### Evidence package per run

- UTC start/end, host/role, manifest revision/version/schema/contract,
  configuration digests (no secrets), unit/tunnel states, filesystem/database
  metadata, baseline metrics.
- Machine-readable per-sample metrics/events plus pass/fail summary JSON with
  thresholds and observed values.
- All failures/gaps with classification, bounds, cause, runbook reference and
  impact on scientific validity.
- Synthetic suite logs/results and focused regression list; independent
  reviewer sign-off.
- Statement of what remains unproven.

### Acceptance decision

The platform is accepted for unattended 24/7 read-only monitoring only when:
all P0/P1 remediation work packages are verified, P2 work packages required by
the roadmap are complete or explicitly risk-accepted with rationale, the
synthetic suite passes, 72 h observation passes, and seven-day acceptance plus
restart/backup drills pass. Scientific energy conclusions additionally require
the energy/attribution findings fixed and the deterministic reference/live
uncertainty comparison signed off. Any future physical control expansion is
separately authorized and re-validated after this acceptance.
