# Overnight autonomous EMS fault 2027-01-02 — reliability correction and deployment readiness

Status: **implemented and focused-tested locally; not deployed; no physical
inverter command or service restart performed.** Correction revision:
`32406d0` on branch `fix/ems-overnight-reliability` (based on accepted
`3b991a0`). Prepared from the verified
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
`tests/test_ems_recovery_integrity.py` passed. One unrelated pre-existing
failure in `tests/test_ems_phase8_2a.py::test_final_restoration_readback_failure_is_durable_and_reconcilable`
was reproduced identically on unmodified base `3b991a0` (synthetic final
readback retry count mismatch) and is not caused by this correction.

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

## Deployment readiness (NOT performed)

Only the affected components are in scope for the ARI/Omarchy correction:
**local acquisition owner** and **EMS controller**. Viewer, gateway,
configuration files, authorization, tokens, production databases and Toshi/
Labor remain unchanged. The Viewer already runs the accepted `3b991a0` and
only observes the controller/owner APIs; gateway `73dc63c` is unchanged and
must not be restarted. Emonio Stage 1 integration and mode-transition
corrections from `3b991a0` are preserved in the new controller revision.

### Verified current pre-deployment state (2027-01-02 read-only investigation)

| Component / host | Current revision / process | Preserved rollback target | Deployment action |
|---|---|---|---|
| Workstation Viewer (`ari-sofar-monitor.service`) | `3b991a0a603014423822b44a561a80f2eb02bbb6`, deployment `20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d`, PID 7800 verified during investigation | Previous deployment `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` (`976dbb5`) preserved; no Viewer code change in this correction | **No deployment/restart** |
| Omarchy/ARI local acquisition owner (`ari-sofar-local-acquisition.service`) | `5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326`, snapshot `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1`, venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1`, PID `3053679`, NRestarts 0 | Preserve exact `5e4c7f1` snapshot/venv and unit/config backup `/home/rene/.config/ari-sofar-deployment-backups/history-5e4c7f1-20270101T133209Z/` as immediate rollback target; verify `--check` against live config | Stage exact new revision snapshot + revision venv; code-only unit `WorkingDirectory`/`ExecStartPre`/`ExecStart` update; controlled restart |
| Omarchy/ARI EMS controller (`ari-sofar-ems-controller.service`) | `3b991a0a603014423822b44a561a80f2eb02bbb6`, snapshot `/home/rene/Projects/ari-sofar-ems-controller-3b991a0`, venv `/home/rene/.local/venvs/ari-sofar-ems-3b991a0`, PID `3285486`, NRestarts 0; persisted terminal `fault` / `communication_lost_limit_exceeded` with restoration obligation active | Preserve exact `3b991a0` snapshot/venv and unit/config backup `/home/rene/.config/ari-sofar-deployment-backups/ems-transition-correction-3b991a0-20270101T232140Z/` (`.bak-pre-3b991a0`) as immediate rollback target; verify `--check` against live config; do not alter `controller.toml` (new fields optional defaults) | Stage exact new revision snapshot + revision venv; code-only unit paths update; controlled restart; controller remains persisted fault/recovery-required until separate operator recovery action |
| Omarchy gateway (`ari-sofar-gateway.service`) | `73dc63c`, PID `2231589`, command-write counters 36/36/0, ownership rejections 0 | Existing untouched snapshot/venv/config | **No deployment/restart** |
| Toshi/Labor (owner `5e4c7f1`, controller `7d454ed`) | Not part of the ARI overnight incident; documented rollback targets `5e4c7f1` owner / `7d454ed` controller remain preserved | Same shared modules contain the fixes, but deploying the new controller revision to Toshi would also include the `3b991a0` mode-transition changes not yet recorded there; requires separate explicit operator approval and coordinated plan | **Deferred / out of scope** |

### Coordinated deployment sequence (requires explicit operator approval)

1. **Preserve rollback and evidence:** record current PIDs/revisions/config/
   authorization/original-snapshot/gateway-counter hashes; verify rollback
   snapshots/venvs and backup directories above exist and pass `--check`.
2. **Stage new revision only (no switch):** create immutable exact-Git-archive
   snapshot and per-revision venv for the new verified commit on Omarchy for
   both local acquisition owner and EMS controller; leave active units and
   gateway untouched; validate both `--check` commands against live configs.
3. **Deploy local acquisition owner first (controller is already terminal
   fault/released, so no active reliance on recovery):** update only its unit
   `WorkingDirectory`/`ExecStartPre`/`ExecStart` paths after backup; restart
   owner-only; verify fresh `success`/`complete_success` snapshots, sequence
   advancing, new `latency_estimator`, protection block freshness/deadlines,
   gateway PID/counters unchanged, no serial/write command.
4. **Deploy EMS controller second:** update only its unit paths after backup;
   restart controller-only; verify `service_version`, loaded revision, fault/
   recovery-required state preserved, original snapshot digest
   `56c796d7ee0bbb81c2e8c0f7f2fccfe8d2ec982939ca79ff72352fac61e16a09`,
   restoration destination `-500/-150/400`, actual/stored desired `3/0/100/400`,
   write counters `23`/`6`, unresolved write null, Emonio fresh, gateway
   counters unchanged, no physical transmission.
5. **Operator recovery (separate explicit action after deployment acceptance):**
   execute one guarded Start EMS from the blocked state only after fresh
   read-only prechecks; actual already matches desired so recovery requires
   zero physical writes and leaves the original restoration obligation/digest
   intact. Verify `active_regulation`/`regulation_confirmed` and no writes.
6. **Rollback (if any acceptance check fails):** reverse order — restore
   controller unit from `.bak-pre-3b991a0` and restart controller (`3b991a0`);
   restore local owner unit from `history-5e4c7f1-...` and restart owner
   (`5e4c7f1`); `daemon-reload`; verify revisions, original snapshot digest,
   restoration state, gateway counters and PIDs; no inverter writes. Never
   rollback/restart gateway, Viewer or Toshi/Labor as part of this scope.

No deployment has been executed; all deployment steps above remain pending
explicit owner approval and completion of live post-deployment acceptance.
