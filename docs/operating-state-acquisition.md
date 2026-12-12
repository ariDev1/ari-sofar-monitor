# Operating-state acquisition investigation and acceptance plan (v0.4.3b1)

Scope: explain why the current acquisition schedule contains only 20 stored
`0x0404` operating-state observations per inverter, identify the smallest
reusable fix, and prepare a bounded acceptance procedure. **No physical request,
configuration change or acquisition was performed for this document.**

## 1. Evidence reviewed

* `registers/sofar_hyd_g3.toml` (`sofar_hyd_g3/0.2.0`) contains a read-only
  `inverter_operating_state` definition at `0x0404`, U16, FC03, scale 1,
  `semantic_status = "provisional"`, `accessibility = "read_verified"`.
* `registers/sofar_hyd_g3_v03.toml` (`sofar_hyd_g3_v03/0.3.0-candidate2`)
  inherits that catalogue unchanged and adds no register definitions. Its
  description explicitly opts into one extra FC03 state request after the
  accepted AC/PV/battery requests.
* `Catalogue` inheritance is resolved by `catalogue.load_catalogue`: the parent
  rows are loaded first, then the child rows are appended; duplicate IDs and
  overlapping addresses are rejected. The v03 catalogue therefore has the same
  definitions as the base catalogue, with a different identity/version.
* `acquisition.acquire_cycle` always requests `BLOCKS = (ac 0x0480/62,
  pv 0x0584/6, battery 0x0604/6)`. It appends `("state", 0x0404, 1)` only when
  `catalogue.id == "sofar_hyd_g3_v03"`.
* The local private registry (not published) assigns **both** devices to
  `sofar_hyd_g3/0.2.0`; neither device is assigned `sofar_hyd_g3_v03`.
* Historical evidence confirms this: every stored state measurement belongs to
  a cycle with `catalogue_id = sofar_hyd_g3_v03` and
  `catalogue_version = 0.3.0-candidate1`, all acquired on 2026-12-11 between
  16:50:41 and 16:51:02. There are exactly 20 successful state blocks per
  device; no state block exists in any base-catalogue cycle.
* State block reads succeeded 20/20 on both devices with original response
  words `[2]`; median latency 68.6 ms (ARI) and 96.8 ms (Labor), maximum
  158.2 / 165.8 ms. The state
  decoder produced stored measurements with the assigned catalogue/decoder
  identity. There is no storage or decoding failure.
* ARI firmware is reported as `V120005`; Labor firmware is `Not verified`.
  Both catalogues declare wildcard model/firmware compatibility, so firmware
  applicability is **not established** by the catalogue; the historical reads
  are the only local evidence that `0x0404` answered on both devices.


## 2. Register evidence (`0x0404`)

| Property | Value |
|---|---|
| Address / type | `0x0404`, U16, FC03, read-only |
| Scale / unit | 1 / `code` |
| Catalogue status | `semantic_status = "provisional"`, `accessibility = "read_verified"` in both base and v03 |
| Documented code | `2 = grid-connected` in the 2021 protocol for the applicable map |
| Other codes | The manufacturer workbook adds model-dependent codes 8 and 9; these are not relabelled in stored decoded rows. Any other value remains a numeric `unknown_code_N`. |
| Capability mask | No per-bit mask covering `0x0404` is defined in the inspected catalogues. Accessibility is based on successful FC03 responses, not a capability declaration. |
| ARI evidence | Historical 20/20 successful state reads, all code 2; firmware `V120005` |
| Labor evidence | Historical 20/20 successful state reads, all code 2; firmware `Not verified` |
| Semantic validation | Provisional. `2` is a documented interpretation, not an independently validated physical state or transition instant. |

## 3. Root cause

The missing coverage is **not** a missing definition, a decoder defect, a
storage failure or a firmware rejection. It is **catalogue assignment +
acquisition-plan selection**:

| Candidate cause | Finding |
|---|---|
| Missing register definition | No. `0x0404` is present in the base and inherited v03 catalogues. |
| Catalogue assignment | **Yes.** Both devices are assigned `sofar_hyd_g3/0.2.0`, which does not schedule state. |
| Acquisition-plan selection | **Yes.** `acquire_cycle` appends state only for catalogue ID `sofar_hyd_g3_v03`. |
| Scheduling policy | Secondary. v03 schedules state every cycle; there is no cadence control. |
| Firmware applicability | Undetermined; the register answered on both installed devices, but firmware support is not proven by documentation. |
| Measurement storage/decoding | No. Historical state blocks decoded and stored successfully. |

## 4. Existing versus proposed sequence

Existing (`sofar_hyd_g3/0.2.0`):

1. AC `0x0480`, 62 words.
2. PV `0x0584`, 6 words.
3. Battery `0x0604`, 6 words.

Proposed (`sofar_hyd_g3_v03/0.3.0-candidate2`):

1. AC `0x0480`, 62 words.
2. PV `0x0584`, 6 words.
3. Battery `0x0604`, 6 words.
4. State `0x0404`, 1 word (FC03), after all electrical reads.

The AC layout, PV/battery blocks, device identities, channel serialization,
raw-first persistence and electrical priority are unchanged. The state read is
a separate block with its own request/response timestamps.

## 5. Can configuration alone solve it?

**Yes for 1-second (per-cycle) state acquisition.** Assigning each device
`catalogue = "sofar_hyd_g3_v03"` in the private registry enables the existing
code path; no code, schema, UI or storage change is needed. This document does
not modify the private configuration. The base catalogue intentionally keeps
its old three-request schedule even though it defines `0x0404`.

## 6. Cadence evaluation (1 s, 2 s, 5 s)

Observed evidence (no new requests):

| Metric | ARI | Labor |
|---|---|---|
| Base cycle duration median / p95 | 0.265 s / 0.494 s | 0.454 s / 0.899 s |
| State request latency median / max | 68.6 / 158.2 ms | 96.8 / 165.8 ms |
| v03 bounded run (20 cycles) overruns | 1 | 0 |

* **1 s cadence** (state every cycle, existing code): four serialized FC03
  requests per cycle. The added state latency is ~0.07–0.17 s. It fits inside
  the nominal 1 s on average, but increases the risk of overruns already seen
  at the p95 cycle duration. This is the only cadence currently implementable
  without new scheduling code.
* **2 s cadence** (state every second cycle): requires a scheduler decision and
  a non-persisted deferred status; not implemented in this milestone. Expected
  to reduce state traffic and overrun risk at the cost of transition
  resolution.
* **5 s cadence** (state every fifth cycle): same scheduling requirement;
  coarser transition resolution and more last-known/stale periods.

**No production default is selected.** The acceptance run should first collect
1 s latency/overrun evidence; 2 s and 5 s require a separately reviewed
scheduling change, because the current worker has no deferred-state mechanism
and no schema field in which to persist a deferral decision.

## 7. State status vocabulary and limitations

| Status | Meaning | Where visible |
|---|---|---|
| Scheduled | The assigned catalogue's plan includes the state request. | Catalogue identity / acquisition plan |
| Deferred | Cadence decision skipped the state read. | Proposed scheduling only; **not persisted** (no block is created) |
| Not requested | No state block exists (base catalogue) or state was skipped historically. | Analysis `state_not_observed`, status `not_requested` |
| Failed | A state block exists with a non-success outcome. | Analysis status `failed`; raw block retained |
| Acquired | State block and decoded measurement stored in the same cycle. | Analysis status `acquired`; same-cycle only |
| Last-known | A previous acquired state carried as context. | Analysis `last_known_state`; never same-cycle |
| Stale | Last-known state older than the 60 s research freshness heuristic. | Analysis `stale_last_known_cycles` |

Historically, **deferred and not-requested reads are indistinguishable** in the
database because a deferred read creates no block. This is preserved as a
documented uncertainty rather than inferred. A previous state is never rewritten
as a same-cycle observation; last-known values are separate and are not used in
state-conditioned power bins.

## 8. Analysis compatibility

The offline analysis now reports:

* same-cycle state status (`acquired` / `failed` / `measurement_unavailable` /
  `not_requested`);
* separate last-known state with age distribution, fresh/stale counts and a
  60 s research tolerance (not a manufacturer threshold);
* state-conditioned bins only from same-cycle state;
* state/electrical alignment offsets and all-block request spreads;
* legacy `0x0484/42` and current `0x0480/62` layouts separately;
* missing and failed state reads as explicit coverage, never interpolated or
  assigned an inferred transition time.

No new statistical framework was introduced.

## 9. Acceptance utility (offline-tested; physical acceptance completed)

`tools/state_transition_acceptance.py` now supports two explicit modes through
the same worker, transport, catalogue and storage path:

* `--mode baseline` — `sofar_hyd_g3/0.2.0`: AC `0x0480/62`, PV `0x0584/6`,
  battery `0x0604/6`.
* `--mode extended` — `sofar_hyd_g3_v03/0.3.0-candidate2`: the same three
  blocks plus state `0x0404/1`, always after the electrical reads.

Exact proposed commands (authorization required; do not run before review):

```sh
.venv/bin/python tools/state_transition_acceptance.py \
    --config config.toml --mode baseline --cycles 60 \
    --database /tmp/ari-sofar-state-acceptance-baseline.sqlite \
    --output /tmp/ari-sofar-state-acceptance-baseline.json \
    --confirm-exclusive-ownership

.venv/bin/python tools/state_transition_acceptance.py \
    --config config.toml --mode extended --cycles 60 \
    --database /tmp/ari-sofar-state-acceptance-extended.sqlite \
    --output /tmp/ari-sofar-state-acceptance-extended.json \
    --confirm-exclusive-ownership
```

Adaptive mode (temporary per-device settings; ARI margin 0.05, Labor 0.10):

```sh
.venv/bin/python tools/state_transition_acceptance.py \
    --config config.toml --mode adaptive --cycles 60 \
    --database /tmp/ari-sofar-state-acceptance-adaptive.sqlite \
    --output /tmp/ari-sofar-state-acceptance-adaptive.json \
    --socket-timeout 5 --confirm-exclusive-ownership
```

The approved interface-call ceiling is 480 across both devices; the utility
refuses a configuration that would exceed it. Actual state reads may be fewer
because adaptive deferrals intentionally create no request.

Defaults place the acceptance database and JSON under the system temporary
directory (for example `/tmp/ari-sofar-state-acceptance-<mode>.sqlite/json`),
never the operational database or the repository. The utility refuses to use
the operational database and validates the exact catalogue ID/version and
acquisition plan before opening any physical connection. Socket timeouts are
bounded (`--socket-timeout`, default 5 s, allowed 1–30 s). It creates no metadata
discovery job, passes no auxiliary catalogue and wraps the transport in an
allowlist that rejects any request outside the approved plan.

Recorded metrics per device and mode: attempted/completed cycles, electrical
and state successes/failures, per-block latency (monotonic), **request span**
(monotonic first request start to last response end) and **complete cycle
duration** (persisted wall-clock `completed_at − started_at`; it excludes
transport connection establishment and worker backoff but includes the block
requests, decoding and storage), median/p95/max for both, cycle-start intervals, scheduled-block
and scheduled-block / temporal / same-cycle state coverage, overruns,
request/response offsets, state raw words and decoded values with measurement
IDs, state age at cycle start/completion and consecutive state-response
intervals in **milliseconds**, catalogue/decoder identities, and separate
communication/decoding/storage outcomes. Results are written as machine-readable
JSON. Interface call counts are not claimed as wire-level request counts;
internal transport retries are not instrumented.

`max_cycle_ms` is now populated from the monotonic cycle duration. A bounded
run stops after the configured number of consecutive all-block communication
failures and preserves the evidence already stored.

## 10. Bounded physical acceptance procedure (completed for v0.4.3b2)

The v0.4.3b2 baseline/extended physical acceptance has been completed under
separate operator authorization and exclusive ownership. Device-specific
results are preserved in the local private acceptance databases/JSON and are not
committed. The procedure below remains the template for any future re-run; no
additional run was performed for v0.4.3b3.

**Authorization and ownership**

* Operator explicitly authorizes the run and confirms exclusive
  cross-workstation logger ownership.
* Stop the graphical service and every CLI worker; verify no competing logger
  connection or local channel owner.
* One authoritative worker per inverter; FC03 only; no writes, selector reads
  or scans.

**Baseline comparison**

* First run the bounded baseline with `sofar_hyd_g3/0.2.0` (three requests,
  1 s cadence) to record cycle duration, overruns, latency and coverage.
* Then run the same bound with `sofar_hyd_g3_v03/0.3.0-candidate2` (four
  requests including state) and compare the same metrics.

**Configuration under test**

* Catalogue `sofar_hyd_g3_v03/0.3.0-candidate2` for both devices.
* Exact requests: AC `0x0480/62`, PV `0x0584/6`, battery `0x0604/6`, state
  `0x0404/1`.
* Cadence: 1 s (per cycle). 2 s / 5 s are out of scope until a scheduler change
  is reviewed.
* Bound: at most 60 cycles per device, or the existing
  `tools/state_transition_acceptance.py` limit, whichever is smaller.

**Evidence to collect**

* Per-request latency by block, cycle duration, overruns.
* State success/error counts and raw words.
* AC/PV/battery/state request-start and response-received offsets.
* Cycles with AC/PV/battery failure; state failure must not hide electrical
  success.
* Same-cycle state coverage, state freshness/last-known/stale periods.
* Catalogue/decoder identity per cycle; original timestamps and raw words.
* No comparison of state-conditioned electrical values until same-cycle
  coverage is adequate.

**Tool reuse**

`tools/state_transition_acceptance.py` already loads v03, runs two devices under
one ownership guard, applies a cycle bound and reports state reads/errors and
overruns. It is suitable with operator authorization. Its reporting should be
extended (or its output supplemented) to include per-block latency and
request/response offsets; that extension is not part of this milestone.

**Termination and restoration**

* Stop the bounded run at the cycle limit or on repeated failure; never
  continue in the background.
* Confirm both workers and logger connections are closed.
* Restore the previous private catalogue assignment (`sofar_hyd_g3/0.2.0`) and
  verify the application starts with the original three-request schedule.
* Preserve the database unchanged except for the new bounded cycles; no
  migration, deletion or rewrite.
* Verify the published `v0.4.2` tag and this development version are unchanged.

## 11. Exact additional requests proposed for authorization

Operating-state acceptance (per device, 1-second cadence, ≤60 cycles):

| Address | Words | FC | Purpose |
|---|---|---|---|
| `0x0480` | 62 | 03 | Existing AC block (unchanged) |
| `0x0584` | 6 | 03 | Existing PV block (unchanged) |
| `0x0604` | 6 | 03 | Existing battery block (unchanged) |
| `0x0404` | 1 | 03 | `SysState`, appended after electrical reads |

No state write, no state-code inference beyond the documented `2 =
grid-connected`, and no change to the base catalogue schedule.

The separate internal DC-bus procedure is documented in
[internal DC bus research](internal-dc-bus-research.md).
