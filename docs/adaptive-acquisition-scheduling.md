# Adaptive optional-measurement scheduling (v0.4.3b3)

Scope: a reusable, per-device scheduler for explicitly reviewed optional
measurements after the essential AC/PV/battery sequence. Operating state
`0x0404/1` and the internal DC bus `0x06CC/1` are supported; the bus policy is
disabled by default and no physical bus request is made by this configuration.

## 1. Architecture

* One existing worker, transport and SQLite evidence store per device. No second
  worker, parallel connection, scan or arbitrary-register mechanism.
* `acquisition.acquire_cycle` always attempts AC `0x0480/62`, PV `0x0584/6` and
  battery `0x0604/6` first. Only after those complete does it consult
  `scheduling.StateScheduler`.
* The optional read is still an ordinary block/measurement with its own
  request/response timestamps, raw words, catalogue and decoder identity. A
  decision that does not request the measurement creates **no block and no
  measurement**.
* Scheduling decisions and latency history are runtime diagnostics. Schema v7
  has no safe non-request scheduling row; adding one would require a migration,
  which is out of scope. Intentional deferrals are therefore **not persisted**,
  and a communication-error outcome is never reused for a deferral.

## 2. Policies and backward compatibility

New optional device fields (absent in existing private configuration):

| Field | Default | Meaning |
|---|---|---|
| `state_policy` | `"catalogue"` | `catalogue`, `disabled`, `every_cycle`, `fixed_interval`, `adaptive` |
| `state_interval_s` | `null` | Required for `fixed_interval`; must be > 0 |
| `state_margin_s` | `0.05` | Adaptive minimum margin, 0–5 s |
| `state_latency_factor` | `2.0` | Conservative multiplier on the recent maximum latency, 1–10 |
| `state_max_deferrals` | `5` | Bounded anti-starvation threshold, 1–100 |

Policy behavior:

* **`catalogue`** (default) — preserves existing behavior: `sofar_hyd_g3_v03`
  requests state every cycle; base `sofar_hyd_g3` does not request state.
* **`disabled`** — never requests state, even with v03.
* **`every_cycle`** — requests state after every completed electrical sequence.
* **`fixed_interval`** — requests when `now − last_attempt ≥ state_interval_s`
  (monotonic). This is interval-based and intentionally not deadline-aware; a
  late electrical sequence can still overrun.
* **`adaptive`** — every cycle is eligible, but the request is deferred when
  the remaining margin to the next electrical start is not greater than a
  conservative estimate: recent maximum state latency × factor + margin +
  metadata reserve. `state_max_deferrals` is a **diagnostic threshold only**:
  it reports prolonged deferral and stops reserving time for metadata after the
  threshold, but it never waives the conservative state-latency estimate or the
  electrical deadline. A deferral is not a failure and creates no evidence;
  excessive state-observation age is reported separately. One decision is made
  per cycle; there is no catch-up burst.

A policy other than `catalogue`/`disabled` requires the assigned catalogue to
contain the documented `0x0404` definition; otherwise startup fails.

## 3. Decision timing

Monotonic timing is used throughout:

1. Essential electrical blocks complete.
2. `now = monotonic()`.
3. `next_deadline` is the worker's earliest target for the next electrical
   cycle start (`deadline + poll_interval`). Rebase after an overrun/backoff can
   only move the actual start later, so optional scheduling never overestimates
   its remaining margin.
4. If a metadata job is due, its existing conservative reserve is added.
5. Adaptive margin is compared with the estimate; `remaining > estimate` is a
   **prediction**, not a guarantee that the optional request completes before
   the deadline.
6. If requested, the same serialized channel performs the state read; the
   result is classified as `communication_failed`, `decode_failed`,
   `storage_failed` or `acquired`, and successful latency is added to history.

Declared states are `disabled`, `not_due`, `due`,
`deferred_for_electrical_priority`, `requested`, `communication_failed`,
`decode_failed`, `storage_failed` and `acquired`. Only requested outcomes create
raw evidence.

### Latency estimate window

* At most 10 successful state latencies are retained.
* Entries older than 120 s are ignored, so one isolated slow request cannot
  suppress optional acquisition permanently.
* With no recent history (startup or after the window expires) the fallback is
  0.15 s.
* Communication and storage failures add another latency × factor penalty for a
  bounded 30 s. Decode failures remain diagnostic but add no link-latency
  penalty. The penalty expires even without a successful state acquisition, so
  it cannot cause permanent lockout.
* Reconnection does not create a second connection or reset the bounded
  history; old samples and the failure penalty expire by time, and a success
  re-enables normal acquisition.

## 4. Metadata interaction

The existing `MetadataDiscovery` already reserves cycle slack. Its public
`reserve_seconds()` returns the recent conservative budget only while metadata
is due. Adaptive state scheduling includes that reserve, so state work does not
consume the entire slack reserved for metadata. Metadata still runs after state
and cannot displace essential electrical reads.

## 5. State measurement integrity

State blocks retain original words, address, request/response timestamps,
catalogue/decoder provenance, provisional semantic status and the same cycle as
the electrical evidence. Last-known state remains a separate analysis context;
it is never promoted to a same-cycle measurement. Unknown codes remain
`unknown_code_N`; no transition instant is inferred.

Runtime diagnostics expose state age/coverage; the persisted evidence only
contains actual requests.

## 6. Acceptance metric corrections

The bounded acceptance utility now distinguishes:

* `state_age_at_cycle_start_summary_ms` — previous state age in **milliseconds**
  at the next electrical cycle start (previously ambiguously called
  “freshness”).
* `state_response_interval_summary_ms` — actual intervals in **milliseconds**
  between consecutive successful state responses.
* `state_age_at_cycle_completion_summary_ms` — age in **milliseconds** at the
  persisted cycle `completed_at`, not an assumed final-response time.
* `request_span_summary_ms` — monotonic first-request-start to
  last-response-end, in milliseconds.
* `cycle_duration_complete_summary_ms` — persisted wall-clock
  `completed_at − started_at`, in milliseconds; it excludes transport
  connection establishment and worker backoff, and includes requests, decoding
  and storage.
* `scheduled_block_coverage` — successful scheduled blocks per block type.
* `temporal_acquisition_coverage` / `temporal_electrical_coverage` —
  completed cycles and electrically complete cycles over the requested bound.
* `same_cycle_state_coverage` — state measurements in the **same cycle** divided
  by the requested cycle bound. It is not continuous temporal coverage. For
  adaptive acceptance this was 58/60 (96.7 %) on ARI and 44/60 (73.3 %) on
  Labor, not a claim that state was observed for that fraction of elapsed time.
* `transport_interface_call_count` / `expected_scheduled_block_count` /
  `interface_retry_count` — interface calls only. Internal transport retries
  are not instrumented; `wire_request_count_verified` is `false`.

Bounded physical acceptance has been completed under separate operator
authorization; device-specific results remain in the local private acceptance
databases/JSON and are not committed. No physical run is repeated to correct
these metrics.

**Timing comparison rule:** baseline, extended and adaptive comparisons must
use the same definition. `cycle_duration_complete_summary_ms` is the persisted
wall-clock `started_at → completed_at`; older v0.4.3b2 JSON’s
`cycle_duration_summary` was a monotonic request span and must not be compared
with it. Complete durations for the earlier runs can be recomputed from their
acceptance SQLite `cycles` rows. Monotonic request spans remain a separate
metric.

Adaptive acceptance counts: all **360 essential electrical requests**
(60 cycles × 3 blocks × 2 devices) and all **102 requested operating-state
measurements** succeeded. There were **18 intentional deferrals** (2 ARI,
16 Labor); they were scheduling decisions, not communication failures. Interface
calls were 238 + 224 = 462, below the 480 ceiling. No wire-level retry count is
claimed. The short experiment did not justify changing the scheduling
algorithm or activating a policy.

## 6b. Runtime diagnostics

The acceptance utility exposes scheduler decisions separately from persisted
measurement evidence: eligible cycles, requested state reads, successful state
measurements, deferred cycles, maximum consecutive deferrals, threshold events,
estimated request duration, available margin, applied metadata reserve,
failure-penalty state/expiration and observation age. A deferral never creates
a block or measurement.

## 7. Proposed configurations (not applied)

Private `config.toml` is unchanged. Proposed, for later operator review:

```toml
# ARI
state_policy = "adaptive"
state_margin_s = 0.05
state_latency_factor = 2.0
state_max_deferrals = 5

# Labor
state_policy = "adaptive"
state_margin_s = 0.10
state_latency_factor = 2.0
state_max_deferrals = 5
```

These are proposals only. No catalogue assignment or state policy is changed by
this milestone; existing base/v03 behavior remains in force.

## 8. Bounded activation procedure (separate approval)

1. Operator confirms exclusive ownership, stops the monitoring service and all
   competing workers, and authorizes one bounded run.
2. Start with the proposed per-device adaptive policies under
   the existing v03 catalogue, or a reviewed test harness; do not alter private
   configuration without that approval.
3. Bound the run to a small number of cycles per device; record latency,
   deferrals, overruns, electrical/state coverage and state evidence. The
  deferral threshold does not authorize requests that fail the conservative
  deadline check.
4. Verify that no additional register was requested; use the acceptance
   allowlist and no metadata/auxiliary traffic.
5. Restore the previous configuration and verify both devices online.
6. Do not claim long-term reliability from one short run.

## 9. Future optional definitions

The scheduler is structured around an `OptionalMeasurement` definition with a
name, address, count and reviewed catalogue identity. Future activation of the
internal DC bus would require a separate reviewed definition, capability mask
`0x06C0/4` bit 12, an explicit allowlist and separate authorization. No
arbitrary-address configuration is introduced.
