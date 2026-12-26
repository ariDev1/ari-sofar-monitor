# Optional automatic dual-PCU acquisition: offline implementation and 24 h simulation (2026-12-26)

Status: **offline implementation and synthetic validation only.** Automatic
selector switching, additional physical writes, gateway restart, EMS profile
changes and Labor changes were **not deployed or enabled**. The live
long-running acquisition path remains the existing read-only selected-module
telemetry with selector `1`; the temporary Stage 2 commissioning endpoint stayed
disabled.

## 1. Design

`src/ari_sofar/local_acquisition/pcu_dual.py` adds a disabled-by-default
`[pcu_dual]` section and one-action-per-cycle scheduler inside the existing
`LocalAcquisitionOwner`:

* default cadence: PCU 1 every **30 s**, PCU 2 every **60 s**;
* PCU 2 capture sequence: selector `1` precheck -> population `>= 2` ->
  original PCU 1 serial identity -> selector precheck -> exact FC16
  `0x6044=[2]` -> selector readback `[2]` -> PCU 2 serial identity (fresh,
  distinct from PCU 1, matching last verified serial when known) -> state/temp
  -> electrical -> selector precheck -> exact restore FC16 `0x6044=[1]` ->
  selector readback `[1]` -> original PCU 1 serial identity verification;
* PCU 1 captures use the same owner transport and read selector, population,
  serial identity, state/temp, electrical and trailing selector readback with
  no write;
* cadence is anchored at capture start, so a multi-cycle transaction does not
  stretch the effective 30 s/60 s interval;
* owner executes at most one scheduler action per cycle only after the
  unchanged essential acquisition plan and due protection/control reads, only
  when `max_control_blocks_per_cycle` and cycle-budget slack allow; the old
  scheduled selected-module group is suppressed only while this optional mode
  is enabled;
* no second poller, serial client, network client or database is created.

### Dedicated narrowly restricted selector authority (offline gateway scope)

The gateway has a new optional `pcu_telemetry_token_file` and credential/lease
mode `pcu_telemetry_control`:

* token is owner-only and distinct from read/manual/autonomous/commissioning
  tokens;
* it can use only the exact `0x6044/1 FC16 [1,2]` selector rule;
* it requires an active `autonomous_control` lease on the same channel
  (no EMS manual-control handover and no interruption of autonomous lease);
* it is a separate lease from the existing primary manual/autonomous/
  commissioning lease; existing ownership conflict and validation rules are
  unchanged;
* a selector-authority lease is capped at **two** selector writes; failed or
  uncertain writes consume the budget and no write is retried;
* releasing/expiring the autonomous primary lease immediately invalidates
  selector-authority validation;
* all fields/example config remain commented or disabled by default. No live
  gateway config, token or restart was changed.

## 2. Freshness, energy and 65 s gap investigation

`snapshot["pcu_dual"]["modules"]["1"|"2"]` keeps independent serial identity,
raw blocks/timestamps, decoded values, calculated V×I, capture count,
consecutive failures and independent freshness (2× module cadence + one poll
margin: 61 s for PCU 1, 121 s for PCU 2). Failed/missing captures retain the
last verified values/timestamp but mark that module stale.

Energy integration for automatic mode is isolated from cached selected-block
snapshots:

* existing continuous selected-module integration is unchanged while
  `pcu_dual.enabled=false`;
* when enabled, `EnergyIntegrator.record_pcu_module_sample` updates
  `integrated_pcu_<module>_lv_{charge,discharge,net}_wh` only on actual
  scheduler capture events;
* integration is trapezoidal between actual capture timestamps only when
  `0 < dt <= energy_max_gap_s` (default **90 s** after the final review's
  production-jitter finding; the earlier 65 s default was too close to the
  60 s PCU 2 cadence);
* an invalid/failed capture clears that module's continuity, so the next valid
  sample never bridges the missing interval;
* repeated cached snapshots with unchanged capture timestamps add zero and
  cannot refresh a sample timestamp.

Assessment of the existing **65 s** gap limit against the proposed cadence:

| Module | Nominal capture spacing | Fits 65 s? | One missed capture | Result |
|---|---:|---|---:|---|
| PCU 1 | 30 s | Yes | 60 s between successes but invalid capture event breaks continuity | No integration across the missing capture |
| PCU 2 | 60 s | No under actual production scheduling jitter | 120 s between consecutive successes | No integration across the gap |

The initial offline zero-latency 24 h run hid this issue. The final review
replayed the production 1 s/0.90 s/max-3 schedule with observed serial
latencies: PCU 2 capture spacing reached **69.953 s**, with **13 of 115**
intervals above 65 s, so the default was changed to **90 s**. The default is
still below 120 s (one missed 60 s interval), and invalid captures plus
process restarts explicitly break continuity; cached snapshots never refresh
samples. See
[the final review](ari-pcu-dual-acquisition-final-review-20261226.md).

## 3. Durable restoration and bounded failure logic

`PcuDualRestorationJournal` is an owner-only atomic fsynced, checksummed JSON
obligation at
`~/.local/state/ari-sofar-local-acquisition/pcu-dual-restoration.json`
(configurable) written before target and restoration selector writes:

* target reservation records transaction ID, original PCU 1 identity raw
  words, `restoration_required=true`, restore attempts `0/1`;
* a restoration write consumes the single restore-attempt budget before
  dispatch; failed/uncertain writes do not retry automatically;
* verification requires selector `[1]` plus original PCU 1 serial-identity
  match; only then is the obligation cleared as `completed`;
* invalid/tampered journal fails closed; pending obligation on restart enters
  bounded recovery (read selector/identity first, at most one restore write);
* transient recovery reads use bounded capped backoff; identity/selector
  mismatch, exhausted restore budget or invalid journal blocks all automatic
  selector writes and exposes `restoration_required=true` for operator action;
* communication failures, selector mismatch, module disappearance/population
  loss and serial mismatch use bounded capped failure backoff
  (`max_consecutive_failures`, `max_backoff_s`) and never write when the
  precheck population/selector is invalid.

## 4. Synthetic validation

Focused tests (`tests/test_pcu_dual_acquisition.py`) cover:

* disabled-by-default config and commented example gateway authority;
* both module captures, serial identity verification, exact `[2,1]` write
  pattern, restoration, independent energy counters and essential reads first;
* actual-sample energy integration, repeated cached snapshots adding zero,
  invalid-sample continuity break and 60 s vs 90 s / 120 s gap behavior
  (the original 24 h fixture used the earlier 65 s threshold);
* selector mismatch and electrical-read failure after target selection with
  restore-once verification;
* module disappearance stopping writes and recovering after bounded backoff;
* restore-write failure consuming the single attempt, durable restart block
  and no repeated write;
* pending journal crash recovery after restart (readback/restore/identity
  verification);
* gateway dedicated authority token/config scope, active-autonomous-lease
  requirement, exact two-write cap and invalidation on autonomous release.

### 24-hour accelerated simulation result

Raw result is preserved outside Git under
`.private-evidence/pcu-dual-simulation-20261226/summary.json`. This run used
the synthetic test helper (zero transport latency and cap 20) for cadence /
fault resilience; the production-configuration timing/freshness replay is in
[the final review](ari-pcu-dual-acquisition-final-review-20261226.md).
Summary:

- Simulated time: **86400 s (24 h)** across **86400** owner cycles at 1 s synthetic time; owner restart at **43200 s** completed.
- Selector writes: **2868** exact FC16 calls (**1434** target/restore pairs; pattern `[2,1]` valid: **True**); final selector **1**; restoration required **False**, verified **True**.
- Capture events over the full 24 h: PCU 1 success **2870** (nominal 2,880 at 30 s; missed around faults/backoff); PCU 2 success **1432** (nominal 1,440 at 60 s). The final post-restart snapshot counters show only the second 12 h: PCU 1 **1440**, PCU 2 **720** (the two injected PCU 2 faults occurred in the first 12 h).
- Typical capture cadence: PCU 1 **30.0 s**, PCU 2 **60.0 s** (observed PCU 1 unique spacings sample `[17.0, 30.0, 40.0, 120.0, 243.0]`, PCU 2 `[36.0, 60.0, 61.0, 129.0, 132.0, 240.0, 242.0]`; fault/backoff windows excluded from typical mode).
- Injected faults: selector mismatch at 06:00 (**True**), electrical-read failure after selection at 10:00 (**True**), population/module disappearance window `[[14400.0, 14580.0]]`, PCU communication failure window `[[28800.0, 28890.0]]`.
- Protection/essential priority: **288** sampled freshness checks, **0** failures; max control blocks/cycle **17** in this fixture because the test helper's default `max_control_blocks_per_cycle=20` was inherited; production is configured for **3**, and the final review corrects/replays production with max 3 and observed latencies (link below). The fixture's fake transport executes in zero time, so measured cycle duration was **0.0 s** and the elapsed-time budget gate was not exercised with physical latencies; the final review did exercise that gate.
- Energy counters after 24 h: PCU 1 charge/net **2389.083 / 2389.083 Wh**, PCU 2 charge/net **4755.389 / 4755.389 Wh** (independent actual-sample trapezoidal integration; this historical fixture used the earlier 65 s maximum gap, later corrected to 90 s for automatic mode after production-jitter review; invalid captures break continuity).
- Resource use (measured process): wall **372.246 s**, user CPU **344.784 s**, system CPU **85.001 s**, max RSS **153484 KiB** for **881165** synthetic owner transport calls and **2868** selector authority writes.
