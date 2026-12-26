# Automatic dual-PCU implementation: final engineering review before live deployment (2026-12-26)

Status: **offline review and focused synthetic validation only.** No live
selector switching, deployment, gateway restart, EMS change or Labor change was
performed during this review. The implementation remains disabled by default
and is deployed only in the existing dirty Viewer snapshot; automatic selector
switching is not active.

## 1. Why the earlier 24 h simulation reported 17 control blocks

`tests/test_shared_acquisition.py::_write_local_config()` defaults
`max_control_blocks_per_cycle = 20`. The 24 h simulation script passed PCU
settings but inherited that test-helper default, so it measured 17 (and a
cumulative estimate artifact of 1.407 s) with an artificial zero-latency
transport. Production (`config.local-acquisition.example.toml` and the reviewed
production schedule) uses **3** control blocks/cycle, 1 s poll, 0.90 s budget,
and 3 s state/DC-bus / 5 s mode, battery-limit and BMS-protection cadence. The
production replay below explicitly overrides all of those values and uses
observed serial latencies; the old 24 h fixture numbers are not production
timing evidence.

## 2. Production-configuration replay with observed serial latencies

Latencies used were actual observed Stage 1 snapshot/evidence transactions
(`.private-evidence/pcu-stage1-20261226T090441Z/`), including AC
169.061 ms, PV 62.426 ms, battery 79.311 ms, load 47.871–64.079 ms, state
63.602 ms, control/protection 60.838–95.699 ms, PCU reads 61.039–66.344 ms,
and the Stage 2 observed selector FC16 write/readback 131.305 ms. The
simulation emulated the production owner loop's 1 s deadline/overrun rebase.

Two-hour replay (`7200 s`, **7,202 cycles**) result preserved under
`.private-evidence/pcu-dual-production-timing-20261226/summary-with-jitter.json`
(refreshed after the bounded multi-action dwell/budget refinement):

- Control blocks/cycle maximum: **3** (production limit exactly).
- Essential acquisition failures: **0** across every cycle.
- Protection blocks: cold-start bootstrap acquired all protection blocks by
  **5.801 s** (cycles 1–5 naturally incomplete while all due blocks were first
  sampled at max 3/cycle); after warm-up, **0 protection failures across all
  7,196 remaining cycles**, including **232 selector-change cycles**, and
  **0 failures during selector 2 dwell**.
- Selector writes: **236** exact `[2,1]` pairs; final selector **1**;
  restoration required **false**, verified **true**; PCU 1 successes **236**,
  PCU 2 successes **118**, failures **0**; max selector-2 dwell **5.042 s**.
- Maximum simulated cycle duration / owner lock hold: **0.869059 s**; maximum
  cumulative estimate **0.876 s**; both below the configured 0.90 s soft
  budget and 1 s poll interval. The earlier 0.900961 s run exposed an
  estimator/latency-model tolerance (the replay transport did not feed its
  simulated latency into the block latency estimator); the owner now records
  clock-measured latency consistently and uses a conservative 70 ms PCU-read
  floor and 160 ms selector-write estimate. The owner snapshot API takes the
  same lock across the cycle, so the modeled maximum snapshot API blocking
  bound is **0.869 s**, below 4 s API request timeout. A separate real-thread
  check with actual latency sleeps measured **0.8079 s** snapshot blocking for
  a heavy cycle (`snapshot-blocking.json`).
- Focused regression test
  `test_pcu_dual_production_schedule_with_observed_latencies_keeps_priority`
  replays 600 s/601 cycles with these exact production settings and asserts
  max control <=3, zero essential failures, zero post-warm-up protection
  failures including during selector changes, <=5 bootstrap cycles, exact
  selector writes and restoration, and max cycle duration <1 s/<4 s.

## 3. 65 s energy gap versus actual scheduler jitter and delays

Using the same production replay, actual PCU capture-to-capture spacing was:

- PCU 1: **24.967–37.036 s**, none >65 s.
- PCU 2: **58.984–66.031 s**, with **2 of 117 intervals >65 s** under normal
  production scheduling jitter (the pre-refinement run reached 69.953 s with
  13 intervals >65 s). Therefore the original **65 s** automatic-mode default
  was too tight for a nominal 60 s PCU 2 cadence when control/protection
  priority can defer scheduler actions.

Resolution:

- `LocalPcuDualConfig.energy_max_gap_s` default and example config changed from
  **65 s to 90 s** for automatic dual mode (existing selected-module integration
  remains unchanged).
- 90 s still rejects a full missed 60 s cycle (120 s), and invalid/failed
  captures plus process/scheduler restarts explicitly clear continuity so a
  restart cannot bridge downtime.
- A communication-delay stress replay (extra 150 ms per read for 60 s) produced
  a maximum PCU 2 capture gap of **127.38 s**; the interval above 90 s was
  counted as a gap and **not integrated** (no silent cached/bridged energy).
- Focused test confirms actual observed-latency gaps are below the new 90 s
  default, PCU 2 energy integrates normally under jitter, and invalid samples
  still break continuity.

## 4. Restoration under loss of autonomy / manual takeover / gateway restart / controller failure

The restore path now refunds a durable restore-attempt reservation only when
the authority result proves **no serial write was attempted** (ownership,
lease, controller or gateway pre-transmission refusal). It keeps the journal
`restore_required=true`, leaves `restore_attempts=0`, does not attempt any
ownership bypass, and retries with bounded backoff (5 s base, exponential,
capped by `max_consecutive_failures`/`max_backoff_s`). A serial-attempted or
uncertain failure still consumes the single restore attempt and fails closed.

Focused parameterized tests exercise all four cases while selector is at `2`
and the journal is pending:

1. **Autonomous lease expiration** (controller stops renewing; TTL expires);
2. **Manual takeover** (autonomous lease released, manual lease held);
3. **Gateway restart** (new transient ownership store with no leases and
   gateway unavailable until recovery);
4. **Controller failure** (autonomous lease released/lost).

In every case:

- pre-transmission restore attempts were refused by the real
  `CommandOwnershipStore` and recorded as pre-transmission rejections;
- **no serial selector write occurred while ownership was unavailable**
  (serial writes remained `[2]`);
- the durable journal remained pending with `restore_attempts=0` and no
  `restoration_failed` block;
- after legitimate autonomous ownership was re-established (no manual
  handover/bypass from the scheduler), the next authorized restore wrote
  exactly `[1]`, verified selector `1` plus original PCU 1 serial identity,
  completed the journal with `restore_attempts=1`, and left the final serial
  write pattern `[2,1]`.

## 5. Viewer System Log 30-minute anomalies (December 26)

Evidence used: existing Viewer System Log SQLite/API records and local
acquisition evidence only; no new device requests were made.

| Time (UTC) | Device | Observed event | Details |
|---|---|---|---|
| 08:58:32.07 | ARI | `communication_timeout` 0x0504 `load_total` | request 08:58:30.971 -> response 08:58:32.004 = **1.033 s** (1 s serial deadline); next cycle success at 08:58:33.383; `load_l1` quarantined with no transmission; recovered 08:58:37.83 |
| 09:00:03.50 | Labor | `communication_timeout` 0x0584 `pv` | request 09:00:02.436 -> response 09:00:03.496 = **1.060 s**, overrun true; next cycle success 09:00:06.19; recovered |
| 09:28:30.87 | ARI | `communication_timeout` 0x0584 `pv` | two occurrences aggregated by Viewer: request 09:28:29.808 -> 09:28:30.843 and 09:28:35.018 -> 09:28:36.050 (**1.035 s / 1.031 s**); success between at 09:28:32.66 and after at 09:28:37.86; stale warning at 09:28:40.30; restored 09:28:42.02 |
| 09:30:03.54 | Labor | `communication_invalid_response` 0x0480 `ac` | incomplete Modbus RTU response: 125 bytes before deadline; next cycle success 09:30:05.74; recovered |

Scheduling-code review:

- Local acquisition owner cadences: poll **1 s**; essential reads within every
  cycle; state/DC-bus **3 s**; mode/limits/protection **5 s**; mask refresh
  **300 s**; PCU selected-module **30 s**; retention cleanup **300 s**;
  metadata **3600 s**.
- Viewer remote-RTU adaptive diagnostics plans: fault status/BMS/passive
  configurations/remote on-off **5–10 s**; internal **60 s**; energy/BMS
  version/system **300 s**; configured limits/protocol/PCC source **3600 s**;
  TOU/timed/peak **21600 s**; system-log monitor **1 s**.
- **No 1800 s (30-minute) scheduled task exists in the local acquisition or
  Viewer scheduling code.** ARI and Labor use different transports/clients
  and offsets; the later Labor events at 10:04:47 (battery timeout) and
  10:12:35 (AC invalid response) do not follow a strict 30-minute cadence.
- All four events are isolated gateway/serial response timeouts or one
  incomplete response with recovery after one or two cycles; no register write
  occurred, EMS autonomous renewals remained healthy, and existing evidence
  does not contain gateway serial-driver/logger traces needed to distinguish
  external RS485/inverter/logger contention from a host serial transient.
  Conclusion: not caused by an application 30-minute scheduler; continue
  monitoring gateway serial timeout rates and treat repeated/prolonged
  anomalies as abort criteria for live commissioning.

## 6. Readiness assessment

**Conditionally ready for a bounded supervised live commissioning trial, not
ready for unattended enablement yet.**

Resolved/verified before live use:

- production schedule reproduced with max control 3 and observed latencies;
- essential reads stay first every cycle; protection freshness holds after a
  5.8 s cold-start warm-up, including across every selector change;
- max snapshot API blocking measured ~0.81 s real / 0.869 s modeled after the
  latency-recording refinement (well below 4 s API timeout; the earlier
  0.900961 s reading was the pre-refinement estimator/latency-model
  tolerance). The configured 0.90 s cycle budget remains an estimate-based
  soft gate; essential reads are never dropped to satisfy optional slack;
- PCU 2 jitter exceeds 65 s -> automatic-mode energy gap default corrected to
  90 s with continuity resets;
- restore recursion after autonomous lease loss/manual takeover/gateway
  restart/controller failure preserves journal and requires legitimate
  ownership to restore, with no serial write while unauthorized;
- firmware selector RAM/shared-reader findings require conservative bounded
  authority already implemented;
- isolated 30-minute-looking communication anomalies are not application
  scheduler collisions; cause remains external/transient under available
  evidence.

Remaining live risks: manufacturer has no documented repeated-selection rate;
other Modbus readers can see selector 2 during the bounded PCU 2 transaction
window; cold-start protection requires ~6 s warm-up before enabling; real
serial gateway/logger behavior under repeated writes is not yet field-tested.

### Post-review refinement (Viewer engineering pass, 2026-12-26)

The owner now advances up to `max_actions_per_cycle` (default 3) bounded PCU
scheduler steps only within remaining control slots and measured cycle slack.
While a PCU 2 capture/restoration or selector-recovery transaction is active,
one bounded control slot is reserved immediately after essential reads so the
exact 13-step precheck/write/identity/restore sequence cannot be starved by due
control backlog; protection freshness, essential-first ordering and the max
3 control-block cap remain verified. In the production observed-latency replay
maximum selector-2 dwell fell from about 14 s to **5.042 s**; the refreshed
two-hour production replay measured max cycle **0.869 s** (below the 0.90 s
soft budget), max control blocks **3**, zero essential or post-warm-up
protection failures, and exact `[2,1]` selector writes. Automatic
selector switching remains disabled and undeployed; the Viewer System Log,
compact Battery PCU comparison table and Battery Energy Balance panel were
refined separately without any physical writes, selector writes or Omarchy
service restarts.

## 7. Exact bounded live commissioning proposal (for separate approval; not executed)

Preconditions/all approvals:

- Separate explicit owner approval for this bounded automatic-switching trial;
  ARI only (`inverter_home`, V120005/01.36, channel `inverter_1`, slave 1);
  Labor untouched; operator on site with independent shutdown/restore ready.
- Back up gateway/local acquisition configs and deployments; record hashes and
  roll back paths. Confirm EMS `mode 3/Gdes 0/Blo 100/Bup 400`, timeout/action
  `0/0`, `active_regulation`, `recovery_required=false`,
  `write_count_boot` baseline and original restoration obligation/digest
  unchanged. Confirm selector `[1]`, PCU 1 identity matches, gateway command
  writes baseline, no active selector lease, protection/essential blocks fresh.

Deployment and pre-enable validation:

1. Deploy reviewed gateway code/config with a dedicated owner-only
   `pcu_telemetry_token_file` (0600, distinct from read/manual/autonomous/
   commissioning tokens) and exact `0x6044/1 FC16 [1,2]` selector rule;
   existing autonomous rules must contain no `0x6044`; validate config; one
   controlled gateway restart only under this separate approval; verify active
   session, 74 read intervals, existing command rules unchanged,
   `pcu_telemetry_configured=true`, zero unexpected command writes.
2. Deploy reviewed local acquisition code with `[pcu_dual] enabled=false`,
   `poll_interval_s=1.0`, `cycle_budget_s=0.90`,
   `max_control_blocks_per_cycle=3`, `pcu1_interval_s=30.0`,
   `pcu2_interval_s=60.0`, `energy_max_gap_s=90.0`,
   `max_consecutive_failures=3`, `max_backoff_s=300.0`, owner-only journal at
   `~/.local/state/ari-sofar-local-acquisition/pcu-dual-restoration.json`.
   Controlled local acquisition restart; verify controller returns
   `active_regulation`, autonomous lease renewed, profile/restoration/digest
   and `write_count_boot` unchanged, protection/essential fresh, selector 1.
3. Observe disabled mode for **10 minutes** (read-only): confirm essential and
   protection freshness, no local acquisition restart/fault, gateway session
   stable, no command writes caused by automation.

Bounded active trial:

4. Enable `[pcu_dual] enabled=true` and restart local acquisition once under
   supervision. Bound the trial to **60 minutes** initially (expected ~60 PCU 2
   captures, ~120 selector writes, PCU 1 captures every 30 s, exact `[2,1]`
   pairs only).
5. On first PCU 2 capture verify: target `selector=2` only after prechecks;
   fresh distinct PCU 2 serial identity; PCU 2 state/temp/electrical; restore
   `selector=1`; original PCU 1 serial identity matches; journal completed
   `restore_attempts=1`; autonomous lease never lost/handed to manual; no
   other command writes; protection blocks fresh before/during/after.
6. Throughout trial monitor every cycle: essential outcome/freshness,
   protection blocks fresh within max age, controller `active_regulation`,
   autonomous lease renewals, gateway command counters only +2 per PCU 2
   capture, selector always 1 outside selector-2 dwell (~5 s observed /
   <=8 s abort/review threshold after refinement),
   snapshot API blocking/health, PCU capture spacing <90 s, energy counters
   only increment from valid captures.

Abort/rollback conditions (stop new switching, preserve journal, no blind
retries, no ownership bypass):

- selector mismatch, stale/unexpected PCU identity, restoration failure or
  pending restoration after bounded retry, or journal/authority error;
- protection/essential freshness lapse (after the initial 5-cycle bootstrap),
  controller leaves `active_regulation`, autonomous lease loss/manual
  takeover, gateway restart/outage, unexpected command write or ownership
  scope error;
- repeated/prolonged communication anomaly, snapshot blocking approaching API
  timeout, or operator abort.

On restoration failure/uncertainty: keep the durable journal and local
acquisition running/read-only recovery path available; do not delete journal
or bypass ownership; require operator-supervised exact restore `0x6044=[1]`
through the dedicated authority and verify selector 1 + PCU 1 identity before
any further action. After successful trial disable `[pcu_dual] enabled=false`,
verify selector 1/identity/journal completed/controller/autonomous profile and
restoration unchanged, protection fresh, no further selector writes; remove
temporary gateway selector authority/token under separate rollback approval if
not continuing continuous mode. No full regression suite is implied by this
review; focused tests only.
