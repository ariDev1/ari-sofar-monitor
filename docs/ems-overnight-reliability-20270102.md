# Overnight autonomous EMS fault 2027-01-02 — reliability correction and deployment readiness

Status: **implemented, focused-tested, deployed and immediately verified on
Omarchy/ARI (local acquisition owner and EMS controller) on 2027-01-02
10:11:51–10:12:12 UTC; no physical inverter command performed; operator Start
EMS not executed.** Correction revision: `32406d0` on branch
`fix/ems-overnight-reliability` (based on accepted `3b991a0`). Prepared from
the verified
read-only root-cause investigation in the owner-only evidence directory
`.private-evidence/ems-overnight-autonomous-failure-20270102T0910Z/` (private
evidence is intentionally outside Git).

## Root cause

The overnight failure was independent of the Workstation/Viewer shutdown and
was not caused by Emonio integration or the `3b991a0` mode-transition
correction. The controller entered terminal `fault` /
`communication_lost_limit_exceeded` at 2027-01-02 05:00:47.719 UTC because two
interacting reliability defects consumed the bounded recovery budget during a
local protection-evidence freshness miss:

1. **Local-acquisition latency-estimator starvation (primary).** A single
   successful `bms_alarms` (`0x9016/2`) read at 05:00:22.410–22.679 UTC took
   **269.007 ms** versus the normal median **62.624 ms** (p95 65.992 ms).
   `TimingEstimator` retained the *maximum* successful latency over a 120 s
   window, so the block's scheduling estimate became 0.269 s and the soft
   `cycle_budget_s = 0.90 s` check repeatedly skipped the due block (a skipped
   block cannot refresh its sample). `bms_alarms` became stale at
   05:00:35.543 UTC (12.5 s `max_age_s`), was serviced only on rare slack
   cycles, and returned to normal cadence at 05:02:22.427 UTC — 17 ms after the
   120 s slow sample expired.
2. **Recovery cadence interaction (contributing).** During the single 12.5 s
   stale window the controller correctly entered bounded degradation
   (05:00:36.576 UTC) with writes suspended and ownership/restoration retained,
   but shadow communication backoff shortened supervision retries below
   `verify_interval_s = 10 s`. Gateway lease renewals prove three consecutive
   failure ticks at 05:00:35.748, 05:00:40.512 and 05:00:46.618 UTC, exhausting
   `communication_loss_limit = 3` in ~11 s and latching terminal fault instead
   of tolerating the temporary staleness.

All safety outcomes during the incident were safe: no physical transmission
occurred, ownership was released, restoration obligation/digest were preserved,
and no unresolved write was created. The defect was premature availability
loss, not unsafe control.

## Implemented corrections

### Local acquisition scheduling (`local_acquisition/plan.py`, `owner.py`)

* `TimingEstimator` now uses a robust recent statistic instead of the raw
  maximum: median for three or more samples, the lower of two samples, and a
  twice-Phase-3A-default cap for a single sample. One slow successful read can
  no longer inflate and exclude a block for 120 s; repeated slow successful
  reads still raise the estimate, and failed reads remain excluded from latency
  recording as before (never concealed or treated as fresh).
* `MANDATORY_PROTECTION_NAMES` identifies mandatory BMS/fault/protection blocks
  (`fault_words_1_18`, its reviewed partial `0x0405/12` child,
  `fault_words_19_30`, `bms_realtime`, `bms_alarms`, `bms_version`,
  `battery_current_limits`).
* Mandatory critical evidence (those protection blocks plus state/DC-bus) is
  scheduled in the first deadline-aware tier by earliest freshness deadline;
  required EMS control blocks follow in the second mandatory tier; optional
  PCU telemetry follows finite mandatory deadlines.
* Mandatory blocks are no longer skipped by the soft `cycle_budget_s` alone:
  they may use the bounded hard poll-interval budget, and a never-acquired or
  deadline-pressured mandatory block is still attempted by its freshness
  deadline even under an inflated estimate. `max_control_blocks_per_cycle = 3`
  and the `poll_interval_s` loop deadline remain the hard bounds; essential
  AC/PV/battery/LOAD order is unchanged; ownership, on-demand, freshness
  `max_age_s` and failure/error evidence semantics are unchanged.
* Snapshot `scheduling` now advertises `latency_estimator =
  "robust_median_bounded_single_sample"` (the historical `timing_basis` key is
  retained for API compatibility).

### Autonomous EMS recovery (`ems_controller/config.py`, `controller.py`, `execution.py`)

* New optional execution settings (defaults preserve existing configs):
  * `recovery_retry_interval_s = 10.0` — bounded safety-supervision recovery
    interval, clamped to `ownership_ttl_s / 3` so local/gateway leases renew
    timely during degradation.
  * `recovery_grace_s = 35.0` — minimum continuous transient-degradation time
    before the failure limit may latch terminal fault, tolerating realistic
    20–30 s protection-evidence interruptions with writes suspended.
* `ShadowController.next_loop_interval()` decouples active/recovering
  supervision cycles from shadow `comm_backoff_s`; non-supervising shadow
  monitoring keeps existing backoff behavior. Snapshot publication refresh
  between cycles remains active.
* Failure counting advances at most once per recovery retry interval, and
  terminal `fault` requires both `communication_loss_limit` counted failures
  and `recovery_grace_s` elapsed. Ownership is renewed on every permitted
  recovery probe; ownership continuity/history, authorization, original
  snapshot/digest, write budgets and restoration obligations remain enforced.
* Confirmed protection violations, configuration/authorization faults, manual
  takeover/ownership conflicts and uncertain command outcomes bypass the
  transient path and still fail closed immediately. Physical regulation writes
  remain suspended while mandatory evidence is stale/unavailable; there is no
  automatic retry of uncertain writes.
* Execution status adds read-only `communication_recovery` diagnostics
  (`retry_interval_s`, `grace_s`, `limit`, `consecutive_failures`,
  `limit_reached`, `degraded_since`, `degraded_elapsed_s`).

## Focused verification

Synthetic tests (all isolated temp state; no serial port, gateway, inverter or
production state touched):

* `tests/test_shared_acquisition.py` reproduces the exact **269 ms successful
  `bms_alarms` read** after warm normal samples and asserts no stale/excluded
  `bms_alarms` and bounded cycle duration; verifies the robust `TimingEstimator`
  with one outlier, single-sample cap and repeated-slow reflection; verifies
  mandatory deadline rescue under an inflated latency estimate; verifies a
  genuine `bms_alarms` timeout remains explicit `communication_error` with
  `raw_words=null` and `fresh=false` (no fabricated freshness); existing
  protection cadence/budget and partial-fault tests pass.
* `tests/test_ems_transient_resilience.py` verifies 20 s and 30 s temporary
  `bms_alarms` staleness degrades safely with writes suspended/ownership
  continuous then auto-recovers active with no writes and intact restoration;
  verifies sustained staleness latches bounded safe fault
  (`evidence_degradation_limit_exceeded`) and releases ownership; verifies
  `next_loop_interval()` ignores shadow backoff; existing transient resilience,
  ownership continuity/history, generation integrity and limit-exhaustion
  tests pass.
* `tests/test_ems_controller.py` verifies config defaults/parsing/bounds and
  existing communication-loss backoff/recovery/no-write behavior.
* `tests/test_ems_autonomous_execution.py` and affected phase-8/9 control suites
  verify ownership, restoration, write-budget, manual takeover and emergency
  restoration safeguards remain intact.

Focused results: `tests/test_shared_acquisition.py` + `tests/test_ems_controller.py`
**52 passed**; `tests/test_ems_transient_resilience.py` **45 passed**;
`tests/test_ems_autonomous_execution.py` **65 passed**;
`tests/test_ems_recovery_integrity.py` passed. The inherited focused failure
in `tests/test_ems_phase8_2a.py::test_final_restoration_readback_failure_is_durable_and_reconcilable`
was assessed before deployment: it was an outdated test expectation, not a
remaining restoration-safety defect. The injected single timeout at read
count 3 occurs during a bounded read-only retry path (`_read_single` retries
transient reads up to 3 attempts), so the retry succeeds and restoration
completes. A persistent failure across all retry attempts was verified to
still fail closed with `restoration_final_readback_failed`,
`state=recovery_required`, `restoration_failed=true`, ownership released and
no blind write retry. The focused test was updated to inject a persistent
failure and a separate test covers the single-transient-timeout retry path.

### Synthetic performance/resource measurement

Isolated 3000-cycle synthetic run (1 s cadence, realistic Phase 3A block
latencies, one injected 269 ms successful `bms_alarms` read):

| Metric | Base `3b991a0` | Correction |
|---|---|---|
| `bms_alarms` max read gap | **120.052 s** | **7.898 s** |
| `bms_alarms` stale cycles after 269 ms read | **107** | **0** |
| Simulated cycle duration mean / p95 / max | 0.744 / 0.817 / 0.896 s | 0.740 / 0.812 / 0.946 s |
| Max control blocks / cycle | 3 | 3 |
| Serial calls / cycle mean | 10.304 | 10.223 |
| CPU time / cycle (process) | 6.685 ms | 6.514 ms |
| Max RSS | 103.23 MiB | 100.82 MiB |

The correction eliminates the 120 s exclusion and staleness while keeping
cycle time below the 1 s poll interval, max control reads at 3 and CPU/RSS at
or below the baseline; no additional polling thread, serial owner or unbounded
read burst is introduced.

## Deployment executed and verified (2027-01-02 UTC)

Only the authorized ARI/Omarchy components were changed: the **local
acquisition owner** first, then the **autonomous EMS controller**. Viewer,
gateway, configuration files, authorization, tokens, production databases,
Toshi/Labor and the Emonio Viewer were not restarted or modified. Emonio
Stage 1 integration and the accepted `3b991a0` mode-transition corrections are
preserved.

### Pre-deployment state and rollback preservation

- Verified controller state: terminal `fault` /
  `communication_lost_limit_exceeded`, `active_regulation=false`,
  `regulation_confirmed=false`, ownership released, restoration required
  true/verified false/failed false, destination `-500/-150/400`, original
  snapshot digest
  `56c796d7ee0bbb81c2e8c0f7f2fccfe8d2ec982939ca79ff72352fac61e16a09`,
  write counters `23`/`6`, unresolved/inflight writes null, authorization and
  configuration valid.
- Verified acquisition/ownership/Emonio: local owner `complete_success`/
  `success` with advancing sequence; local acquisition lease active,
  `control_reservation_active=false`; Emonio fresh/ONLINE; gateway PID
  `2231589` and command-write counters `36/36/0`, ownership rejections `0`.
- Preserved rollback targets and verified their existence/configuration:
  local owner `5e4c7f1` snapshot `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1`
  + venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1` and
  backup `history-5e4c7f1-20270101T133209Z`; controller `3b991a0` snapshot
  `/home/rene/Projects/ari-sofar-ems-controller-3b991a0` + venv
  `/home/rene/.local/venvs/ari-sofar-ems-3b991a0` and previous pre-3b backup
  `ems-transition-correction-3b991a0-20270101T232140Z`. Both rollback targets
  passed live-config `--check`.
- Created pre-deployment backup
  `/home/rene/.config/ari-sofar-deployment-backups/ems-reliability-32406d0-20270102T101125Z/`
  containing current units, configs, authorization, desired/execution/original
  snapshot/local ownership/local state evidence, exact Git archive
  `ari-sofar-32406d0.tar.gz` (SHA-256
  `334542cdf6f9a5764a1c10d9cf6560d2a0e24d5cbf1603f68fcae7bd0851147e`) and
  verified `SHA256SUMS`.

### Executed sequence and results

1. **Staged exact revision `32406d0`** in immutable snapshots
   `/home/rene/Projects/ari-sofar-local-acquisition-32406d0` and
   `/home/rene/Projects/ari-sofar-ems-controller-32406d0` with revision venvs
   `/home/rene/.local/venvs/ari-sofar-local-acquisition-32406d0` and
   `/home/rene/.local/venvs/ari-sofar-ems-32406d0`; source-file hashes matched
   commit `32406d0`; `--check` passed against live configs.
2. **Deployed local acquisition owner first** (2027-01-02 10:11:51 UTC):
   unit paths updated only; PID `3053679→3487609`, service active, NRestarts
   0. Verified `latency_estimator=robust_median_bounded_single_sample`, cycle
   `complete_success`/`success`, ~1 Hz sequence advance, no overrun, and
   mandatory blocks fresh (`bms_alarms`/`bms_realtime`/fault words/BMS
   version/current limits/state/mode/schedule) within `max_age_s`.
3. **Deployed EMS controller second** (2027-01-02 10:12:12 UTC): unit paths
   updated only; PID `3285486→3487825`, service active, NRestarts 0. Verified
   persisted fault state preserved (`fault` /
   `communication_lost_limit_exceeded`, active/confirmed false, recovery
   required true), original snapshot digest and restoration destination
   unchanged, write counters `23`/`6`, unresolved/inflight null; API
   `/v1/status`, `/v1/execution`, `/v1/control`, `/v1/measurements/emonio`
   compatible and new `communication_recovery` policy visible
   (`retry_interval_s=10.0`, `grace_s=35.0`, `limit=3`).
4. **Immediate operational verification:** 10-second post-deployment sample
   showed 10/10 `complete_success`/`success` cycles, sequence `753851→753860`,
   zero overrun, all mandatory blocks fresh (max observed ages ~5.6–5.7 s
   below 12.5/15 s limits), Emonio fresh/ONLINE with zero failed cycles, local
   ownership lease renewed continuously, and controller status publication
   fresh with configuration `matches` (`3/0/100/400`).
5. **No physical command during deployment:** gateway PID `2231589` and
   counters unchanged (`command_write_requests=36`,
   `command_write_acknowledged=36`, `command_write_failed=0`,
   `command_ownership_rejections=0`, `failed=135` unchanged); no gateway
   command-write journal entry since before deployment; controller
   `write_count_boot=23`; original snapshot digest, desired profile,
   authorization, local config and controller config hashes unchanged.
   Gateway and Viewer were not restarted; Toshi/Labor and Emonio Viewer were
   not modified.

### Current state and explicit operator Start EMS readiness

- Local acquisition owner runs revision `32406d0` (PID `3487609`), controller
  runs revision `32406d0` (PID `3487825`), gateway remains `73dc63c` (PID
  `2231589`), Viewer remains `3b991a0`.
- Controller is **still blocked/fault** (`recovery_required=true`,
  `active_regulation=false`, ownership released); EMS was not activated,
  recovery state was not cleared, and Stop & Restore was not executed.
- Actual and stored desired inverter settings remain verified Passive
  `3/0/100/400` timeout/action `0/0`; restoration obligation remains active to
  `-500/-150/400` with digest
  `56c796d7ee0bbb81c2e8c0f7f2fccfe8d2ec982939ca79ff72352fac61e16a09`.
- **Ready for an explicit operator Start EMS.** The guarded action is
  available; because actual already matches desired it should require zero
  physical writes and preserve the restoration obligation/digest.

### Rollback (preserved, not executed)

If rollback is ever required, restore controller unit from the new pre-deploy
backup/new backup units and restart controller (`3b991a0`), then restore local
owner unit from new backup and restart owner (`5e4c7f1`); verify revisions,
original snapshot digest, restoration state, gateway counters and PIDs; never
restart gateway/Viewer or touch Toshi/Labor as part of this scope.
