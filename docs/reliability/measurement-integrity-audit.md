# Measurement Integrity Audit — Phase 8.1

Status: **read-only audit, 2026-12-26**, baseline `0c0ff37`, application
`0.11.0`, schema v9. No code, database, configuration, service or device was
modified; no Modbus/network request or test was issued.

Related documents:

- [Production reliability audit](production-readiness-audit.md)
- [Reliability acceptance plan](reliability-acceptance-plan.md)
- [Remediation roadmap](remediation-roadmap.md)

## 1. End-to-end trace and verdict

The central read-only path preserves the required evidence chain in its core
implementation: physical Modbus FC03 response → gateway/channel framing and raw
words → acquisition raw-before-decode transaction → versioned catalogue/decoder
→ immutable snapshot/API/history/export evidence. Missing values are not
fabricated as zero, failed blocks are separate communication outcomes, raw words
and request/response timestamps are retained, and central signed energy
integration excludes gaps/failures.

The audit nevertheless found material defects in the surrounding paths:

- the **Omarchy local acquisition owner bypasses capability-mask gating** for
  LOAD/EPS/control/DC-bus requests (MI-01);
- **shared-snapshot `/energy` has wrong negative/net sign semantics** (MI-02);
- **inconsistent PCU selector brackets still publish selected-module values as
  fresh** in live/history paths (MI-03);
- several provenance/attribution/unit defects (MI-04..MI-08);
- the trial's **24.993 Wh vs 24.270 Wh discrepancy is a real bucketing/window
  error** in summary energy integration and coverage reporting (EN-01/EN-02),
  with additional restart/checkpoint/truncation defects (EN-03..EN-07).

**Measurement verdict:** raw acquisition evidence is largely trustworthy, but
derived energy/summary outputs and selected-module attribution are not yet
scientifically reliable for unattended conclusions until the P1/P2 findings
below are corrected and the acceptance plan is passed.

## 2. Representative end-to-end traces

| Path | Observed implementation/evidence | Classification |
|---|---|---|
| Battery reported power/current/voltage `0x0604–0x0609` | Catalogue v06 defines battery power/current signed and 10 W/0.01 A scaling; trial recorded constant reported `battery1_power=100.0 W` (830 samples, stdev 0), V×I mean 103.943 W (quantization-consistent with 0.01 A ≈4 W at ~401 V). Raw words and decode provenance preserved. | Documented register definition; charge-positive sign supported by repeated physical observation; V×I vs power residual is quantization-limited, not an efficiency correction. |
| AC LOAD/EPS `0x0504,0x050C,0x0514,0x051C` | Catalogue v06 signed I16 ×10 W; central acquisition is mask-gated using `0x0500` mask + self-bits. Local owner unconditionally includes LOAD mask and all four LOAD registers in essential reads without mask gating (MI-01). | Manufacturer-documented mapping, empirically observed on both devices; local acquisition invariant defect confirmed. |
| PCU selector `0x6044/1` and module telemetry `0x6020/3`, `0x602C/4`, `0x6010/11` | Trial selector-to-module-2 exposure mean 6.003 s, PCU 1 29/29 captures, PCU 2 15/15 captures, distinct identity verification, restoration `[1]` verified. However selector-inconsistent brackets still publish fresh selected measurements and automatic writes lack per-write hash-chain audit (MI-03, STG-04). | Manufacturer-documented address/scale/sign; repeated-selection endurance and co-reader behavior unresolved; attribution/audit implementation defects confirmed. |
| BMS alarm/protection `0x9014/0x9015/0x9016` | Trial protection raw `0/0`, alarms raw `[4096,0]`; bit 28 / word-0 bit 12 is low-temperature charging indication per firmware analysis, not a proven unconditional prohibition. Eligibility additionally requires identified BMS firmware, clear protection, no unknown bits, temperature >0 °C and adequate current limits. | Firmware-derived/empirically supported semantics; not a manufacturer-confirmed complete alarm-bit map. Unknown bits remain unresolved and fail closed. |
| BMS capacity `0x900E` | Local recorder/history labels `bms_realtime_capacity` unit `"%"` while docs classify unit as unresolved (`0.1 Ah` vs firmware-dependent percent); values reached hundreds, disproving percent interpretation (MI-04). | Unresolved; implementation violates documented unresolved-unit contract. |
| Device energy counters `0x0684–0x069B` | Preserved separately from integrated energy; daily/lifetime high-word-first scales documented; UTC acquisition-date comparison basis explicit, inverter local reset timezone unresolved; no invented rollover inference. | Manufacturer-documented definitions; reset boundary/continuous increment unresolved. |
| Derived PCC/phase quantities | Same-block source requirements, per-sample response mask eligibility, direct PCC voltage precedence, experimental `U_PCC_est≈U_INV` only with fresh same-block state, no clamping of `|PF|>1`, unsupported phase P excluded from qualified energy. | Formula/derivation implementation matches documented policy; physical PCC/Q/PF provenance remains partly unresolved. |
| History/API/Viewer | Central history/export retains exact IDs/raw words/provenance and supports incremental cursors; Viewer `/latest` projection from shared snapshot drops snapshot provenance/catalogue identity and marks failed blocks `decode_outcome: success` (MI-05). Local `/energy` route has sign and truncation defects (MI-02, EN-06). | Mixed: central path strong; shared-snapshot projection and summary-energy route defects confirmed. |

## 3. Classification of measurement interpretations

### Manufacturer-confirmed / documented definitions (applicability still firmware-scoped)

- G3/HA-Solarman/V1.22 register addresses, widths, U16/I16/U32/I32 storage,
  scales and units for AC/PV/battery, signed AC LOAD/EPS `×10 W`, battery
  charge-positive convention, PCU `0x6044` selector range and `0x6020/3`,
  `0x602C/4` state/electrical definitions, and V1.22 daily/lifetime energy
  counter high-word-first structure.
- Catalogue validation rejects unsupported function codes/types/counts/
  overlapping definitions and preserves unsigned raw words until the decoded
  layer.

### Empirically supported / read-verified (scope-limited)

- Both devices' capability masks and varying words; battery reported plateau
  and V×I residual order of magnitude; ARI/Labor PCU raw responses and module
  identities; battery charge-positive sign across retained experiments; BMS
  version mapping (`10033→V010033`, `10012→V010012`); pack layout
  `0x0201` against module capacity reference; BMS word-0 bit 12 / U32 bit 28
  low-temperature indication with firmware-default hysteresis values.
- PCU selector RAM persistence/shared-reader findings support bounded selector-2
  exposure; manufacturer has not documented repeated-selection endurance.

### Unresolved / unproven interpretations

- `0x900E` capacity unit (0.1 Ah vs firmware-dependent 0.1%); BMS current
  sign/scale/measurement point; BMS temperature scale across firmware; Labor
  `0x1060` unpopulated response and PCC provenance; reported PF meaning/sign;
  per-phase Q/PF zero vs mask-unsupported semantics; Labor per-phase active
  power mask contradiction; energy daily-counter reset timezone/rollover/
  continuous increment; PCU low-side reported power aggregate scope vs battery
  charge, high-side current/power/efficiency absent; PCU repeated-selection
  endurance and other Modbus readers exposing selector 2 during a transaction;
  PCU capability mask `0x6000` not acquired as a prerequisite; exact physical
  post-power-cycle behavior and long comm-loss behavior.

## 4. Measurement findings

### MI-01 — P2 — Confirmed defect

**Title:** Local acquisition owner bypasses capability-mask gating for
LOAD/EPS, DC-bus and control blocks.

- **Source:** `src/ari_sofar/local_acquisition/plan.py:59-123`;
  `src/ari_sofar/local_acquisition/owner.py:801-817,914-920,980-992`;
  central mask-gated implementation in `src/ari_sofar/acquisition.py:400-437`;
  contract `docs/acquisition-plan.md:365-373`.
- **Evidence:** `ESSENTIAL_SPECS` unconditionally includes LOAD mask + all four
  LOAD registers; `MASK_SPECS_ORDER` omits internal mask `0x06C0` while
  `DC_BUS_SPEC` always reads `0x06CC`; no `mask_supports`/`mask_self_bits_set`
  call exists in `local_acquisition/`. Existing tests use all-ones masks.
- **Consequence:** Cleared/failed masks still cause requests to
  unsupported addresses, violating read authorization and capability semantics;
  mask-suppression is only cosmetic in projection; persistent failure can
  disturb acquisition/freshness.
- **Correction:** Gate each LOAD/EPS/DC-bus/control read on a fresh self-bit-
  valid mask, record explicit unsupported/unknown skip outcomes without issuing
  a request, or document a reviewed mask exception with raw evidence.
- **Regression coverage:** Synthetic clear-bit, cleared-self-bit, mask-timeout
  cases asserting no serial request to affected addresses and explicit
  unsupported/unknown status.
- **Acceptance criteria:** No request to mask-unsupported/unknown address;
  snapshots never report success/zero for skipped capability.
- **Deployment implications:** Omarchy local acquisition deploy/restart; current
  observed ARI/Labor masks support active LOAD bits, so immediate impact is
  limited, but invariant must be fixed.

### MI-02 — P1 — Confirmed defect

**Title:** Shared-snapshot `/energy` returns incorrect negative/net sign
semantics.

- **Source:** `src/ari_sofar/web/routes.py:1265-1338`;
  `src/ari_sofar/web/frontend/js/history.js:74-78`;
  central signed contract in `src/ari_sofar/calculations.py` tests
  `tests/test_web.py:272-273`, `tests/test_calculations.py:32-46`.
- **Evidence:** Local counters store discharge/import as positive magnitude;
  route returns that magnitude as `negative_kwh` and computes
  `net = positive - negative`. For signed inverter/LOAD totals a single
  signed accumulator is placed in `positive_kwh` with `negative_kwh=0`, so
  negative net energy is reported as positive.
- **Consequence:** ARI battery discharge/import appears as positive E−, Net ≠
  E+ + E−, and signed inverter/LOAD negative energy is misclassified in
  API/Viewer/export.
- **Correction:** Match the central signed contract (`negative_kwh < 0`,
  `net = positive + negative`) or maintain explicit signed/magnitude fields;
  add per-sign integration for channels that cross zero within an interval.
- **Regression coverage:** Negative battery/import and signed inverter/LOAD
  series comparing ARI and Labor route outputs and browser energy table.
- **Acceptance criteria:** Identical synthetic series produce identical sign
  semantics across ARI/Labor; E+ + E− = Net arithmetically.
- **Deployment implications:** Viewer backend/frontend deploy; no Omarchy change.

### MI-03 — P1 — Confirmed defect

**Title:** PCU selector inconsistency does not withhold selected-module
measurements from live/history paths.

- **Source:** `src/ari_sofar/local_acquisition/owner.py:407-497`;
  `src/ari_sofar/web/snapshot_views.py:574-621`;
  `src/ari_sofar/local_acquisition/ram_first.py:1506-1538`;
  `src/ari_sofar/local_acquisition/recorder.py:512-571`;
  `src/ari_sofar/web/frontend/js/measurements.js:1716-1777`.
- **Evidence:** `_run_pcu_group` records all reads as success and only adds an
  error/event when selector before≠after; snapshot/live/history mark block
  fresh/success; only one dual-mode browser path checks consistency, while
  single-module UI still renders numbers/stale module attribution.
- **Consequence:** Values from an unknown module can be displayed/persisted as
  fresh `pcu_selected_*`, corrupting module attribution and potential history
  evidence; energy path explicitly withholds, so inconsistency between paths.
- **Correction:** On inconsistent bracket, withhold fresh selected-module
  measurements (`attribution_withheld`/non-fresh failure quality), preserve raw
  group evidence/selector_check, suppress fresh-success recording and render
  unavailable without module assignment.
- **Regression coverage:** Before `[1]`/after `[2]` or failed after read;
  assert no fresh selected measurement/history success/UI number and no energy
  increment.
- **Acceptance criteria:** Inconsistent bracket never yields fresh selected-
  module value or attribution; raw evidence still inspectable.
- **Deployment implications:** Omarchy owner + Viewer/frontend deploy/restart.

### MI-04 — P2 — Confirmed defect

**Title:** `0x900E` BMS capacity is exposed with implied percent unit in local
history/summaries.

- **Source:** `src/ari_sofar/local_acquisition/recorder.py:168-175`;
  `src/ari_sofar/local_acquisition/ram_first.py:40-51,1023`;
  frontend-only renames in `history.js:619`, `measurements.js:534`; docs
  `diagnostic-integrity.md:76-95`, `measurement-availability-inventory.md:71`.
- **Evidence:** `_CHANNEL_UNIT` labels `bms_realtime_capacity` `"%"`, while
  observed values reach hundreds and documentation classifies unit unresolved
  (0.1 Ah vs firmware-dependent percent). API/session/summary export exposes
  `%`.
- **Consequence:** Consumers misinterpret unresolved raw value as percent;
  frontend workaround is not universal.
- **Correction:** Use explicit `unit: "raw"`/`"unresolved"` (or separate
  display unit with unit status) without silently reinterpreting historical
  rows; preserve raw integer.
- **Regression coverage:** Local-history/summary/session assertions that 0x900E
  unit is not `%`, raw value preserved, frontend shows unresolved/raw.
- **Acceptance criteria:** All APIs/summaries expose unresolved/raw unit; no
  percentage conversion.
- **Deployment implications:** Omarchy recorder/API deploy; document legacy
  rows retaining old unit.

### MI-05 — P2 — Confirmed defect

**Title:** Viewer shared-snapshot projection discards snapshot provenance/
catalogue identity, hardcodes decode success on failed blocks, and drops stale
last-success metadata.

- **Source:** `src/ari_sofar/web/snapshot_views.py:522-622`;
  source snapshot fields `src/ari_sofar/local_acquisition/owner.py:565-618`.
- **Evidence:** Snapshot carries `catalogue_id/version`, `config_digest`,
  gateway session and per-block provenance, but `snapshot_to_latest` ignores
  them, decodes raw words with Viewer catalogue, stamps `decode_outcome:
  "success"` before checking outcome/raw, and omits `last_success`/age/stale
  metadata.
- **Consequence:** Silent scale/semantic mis-decoding if Omarchy/Viewer
  catalogues drift; false provenance and loss of raw-request tracing; failed/
  stale blocks can claim successful decoding while providing no values.
- **Correction:** Validate snapshot catalogue identity/version against assigned
  catalogue (or use declared catalogue), withhold incompatible decode with
  explicit error, preserve config/gateway/provenance fields, set
  `decode_outcome: not_run` for non-success blocks, and include bounded labelled
  stale last-success evidence.
- **Regression coverage:** Mismatched catalogue/version produces explicit
  withheld/error; failed/stale block never claims success; matching snapshot
  round-trips provenance.
- **Acceptance criteria:** No decode under unverified catalogue; no false
  decode-success; provenance preserved in `/latest`.
- **Deployment implications:** Viewer deploy; no acquisition change.

### MI-06 — P3 — Confirmed defect

**Title:** Battery Energy Balance dual-PCU path drops persisted last-verified
module after restart.

- **Source:** `src/ari_sofar/web/energy_balance.py:266-367`;
  `src/ari_sofar/web/snapshot_views.py:413-454`.
- **Evidence:** `extract_pcu_modules` returns immediately when automatic
  `modules` nonempty, ignoring `pcu_dual_last_verified`; after restart with
  fresh PCU 1 and persisted verified PCU 2, `/latest` exposes PCU 2
  `last_verified` but balance panel omits it.
- **Consequence:** Qualified persisted PCU 2 evidence disappears from balance
  panel after restart; inconsistent availability between endpoints. No
  fabricated value.
- **Correction:** Merge automatic live modules and persisted/latest last-verified
  candidates in one resolver, preserving `last_verified` qualification and
  never promoting to live or combined without alignment rules.
- **Regression coverage:** Restart scenario with fresh PCU 1 + persisted PCU 2;
  assert `/latest` and balance agree.
- **Acceptance criteria:** Both endpoints expose same qualified module
  availability and combined rules.
- **Deployment implications:** Viewer only.

### MI-07 — P2 — Confirmed defect (triggered only by unusable mask)

**Title:** Metadata/auxiliary mask gating does not verify mask self-bits.

- **Source:** `src/ari_sofar/auxiliary_probe.py:233-245`;
  `src/ari_sofar/metadata_discovery.py:166-175`; contrast
  `src/ari_sofar/auxiliary.py:mask_self_bits_set` and central LOAD gating.
- **Evidence:** Both paths check only `outcome=="success"` plus
  `mask_supports`; malformed/cleared self-bits can be treated as authoritative.
- **Consequence:** Potential unsupported requests or false unsupported-by-mask
  skips; inconsistent mask semantics between paths.
- **Correction:** Validate word type/length/self-bits before using mask; on
  failure record `capability_unknown`/`mask_unavailable` and skip gated reads.
- **Regression coverage:** Self-bits-clear/malformed mask tests asserting no
  gated request and explicit unknown state.
- **Acceptance criteria:** Unusable mask never authorizes or suppresses based on
  payload bits.
- **Deployment implications:** Workstation worker restart when enabled.

### MI-08 — P2 — Confirmed defect

**Title:** Diagnostic partial-mask sub-blocks lose reviewed plan-block identity
in per-field/BMS queries.

- **Source:** `src/ari_sofar/diagnostics.py:1324-1337`;
  `src/ari_sofar/web/queries.py:626-670,1086-1109`.
- **Evidence:** `_supported_sub_blocks` renames split runs to
  `f"{block.name}_{address:04X}"`; `latest_field_observations` and
  `bms_status_evidence` query only original plan names/parameter IDs, so
  partial-mask decoded evidence can be missing from summaries.
- **Consequence:** Coverage can claim acquired while per-field/BMS query omits
  evidence; scientific traceability incomplete on partial masks.
- **Correction:** Persist stable `plan_block_name`/plan identity alongside raw
  sub-block identifier and query by address/plan identity; keep raw sub-block
  evidence.
- **Regression coverage:** Synthetic partial-mask fault/BMS block query returns
  decoded field with exact timestamps/raw words.
- **Acceptance criteria:** Partial runs queryable under reviewed block identity
  without losing sub-block provenance.
- **Deployment implications:** Workstation backend deploy.

## 5. Energy accounting findings and trial discrepancy resolution

### Exact resolution of 24.993 Wh vs 24.270 Wh

- Requested trial window: `2026-12-26T13:09:54.602773Z` to
  `2026-12-26T13:24:28.333222Z` = **873.730449 s**.
- Constant reported battery power: **100.0 W** (830 samples, stdev 0).
- Expected reported-power energy: `873.730449 / 3600 × 100` = **24.27029 Wh**
  (report's 24.270 Wh is correct).
- `SummaryStore.query` selects rows with
  `bucket_start >= start AND bucket_start <= end`
  (`ram_first.py:991`). This selected **15 minute buckets** (`13:10:00`
  through `13:24:00` inclusive). Each bucket `delta_wh` is
  `counter_end - last_bucket_value`, where `last_bucket_value` is reset at the
  first sample of the new minute; summing the 15 deltas gives the counter
  increment from the last sample before `13:10` to the last sample before
  `13:25`.
- Retained counter values: at `13:09:59.749305` = 2739.831017666656 Wh; at
  `13:24:57.485983` = 2764.768147611099 Wh; extrapolating the constant 100 W
  slope to the last repository snapshot at `13:24:59.507920` adds ≈0.05617 Wh.
- Effective integrated increment = **≈24.9933 Wh**, matching Viewer's
  **24.993 Wh**.
- Effective integrated span = `13:09:59.749` to `13:24:59.508` =
  **899.758615 s** = 24.9933 Wh at 100 W.
- Boundary decomposition: dropped start **5.1465 s = 0.14296 Wh**; added end
  **31.1747 s = 0.86596 Wh**; net over-integration **+26.0282 s =
  +0.72300 Wh**.
- Coverage reported **1.0** and `gap_count=0` because summed covered seconds
  (~885 s) were divided by 874 s and capped at 1.0
  (`energy_balance.py:643-645`), masking the bucket-boundary mismatch.
- PCU 1 = 0.000 Wh; PCU 2 = 0.3358 Wh (matches capture-boundary integral);
  combined = 0.336 Wh. Viewer residual 24.657 Wh is inflated by the same
  +0.723 Wh; true descriptive residual over the requested interval is
  ≈24.270 − 0.336 = **23.934 Wh**.
- **Quantization is not the cause** of this discrepancy: battery power LSB is
  10 W; current LSB 0.01 A ≈4 W at ~401 V; V×I mean 103.94 W; PCU power LSB
  10 W and current LSB ≈5.35 W. The discrepancy is exactly whole-bucket window
  selection and phase.

### EN-01 — P1 — Confirmed defect

**Title:** Energy Balance/energy history silently integrates whole minute/hour/
day buckets extending beyond the requested window and drops the partial start
bucket.

- **Source:** `src/ari_sofar/local_acquisition/ram_first.py:475-487,677-731,
  985-1025`; `src/ari_sofar/web/energy_balance.py:573-671`;
  `src/ari_sofar/web/routes.py:1409-1416,1439-1456`.
- **Evidence:** Trial calculation above (899.7586 s / 24.993 Wh vs requested
  873.7304 s / 24.2703 Wh); query uses bucket starts as inclusive boundaries and
  returns effective labels rather than integrated span; coverage capped at 1.0.
- **Consequence:** Minute windows wrong by up to ±60 s at boundaries; hour/day
  windows can include an entire extra hour/day; “ending now” omits current
  unfinalized bucket; residual wrong by same amount; UI displays 100% coverage.
- **Correction:** Either explicitly align windows to bucket boundaries and
  return/display effective `common_start/common_end`/integrated span and refuse
  to claim requested unaligned window, or clip bucket contributions to
  `[start,end]` using per-bucket first/last/covered intervals and compute
  coverage on the intersection. Never treat bucket label as exact timestamp.
- **Regression coverage:** Tests for partial start/end, exact minute boundary,
  `end=now`, trial-like 13:09:54–13:24:28 window, hour/day boundaries, current
  partial bucket.
- **Acceptance criteria:** Constant 100 W source yields requested-duration
  energy within declared quantization or explicit bucket-aligned effective span
  with truthful coverage; trial fixture cannot report 24.993 Wh as exact
  13:09:54–13:24:28 energy.
- **Deployment implications:** Viewer API/frontend semantics + docs update;
  Viewer deploy/restart; historical summaries need not be rewritten.

### EN-02 — P1 — Confirmed defect

**Title:** Summary coverage/quality reports complete/1.0 even when source
blocks were stale/missing, and PCU coverage uses snapshot ticks instead of
actual captures.

- **Source:** `src/ari_sofar/local_acquisition/ram_first.py:429-466,523-583,
  677-731`; `src/ari_sofar/web/energy_balance.py:587-614,639-645`.
- **Evidence:** For counter channels every ingest snapshot increments
  `stat["count"]`/covered seconds even if `current is None` due to failed/stale
  source; missing source can yield `delta_wh=0` with `complete`/0 gaps. PCU
  counters advance coverage on every snapshot although values change only on
  sparse captures (15 PCU 2 captures reported 1.0 coverage in trial).
- **Consequence:** Missing/stale samples silently under-integrate while
  reported complete/covered; Viewer coverage threshold cannot reliably withhold
  bad energy.
- **Correction:** Track coverage/gaps from actual valid source observations;
  don't increment coverage/count for missing/invalid counters; increment gaps on
  continuity breaks; compute PCU coverage from capture timestamps/config max gap
  and expose per-channel coverage separately; base quality on valid source
  coverage.
- **Regression coverage:** Full-minute failed/missing battery block, sparse PCU
  captures, stale source with zero values, quality/coverage threshold tests.
- **Acceptance criteria:** Failed/missing bucket reports low coverage/partial/
  missing and is withheld below threshold; PCU bucket with no capture cannot
  report 100%; no complete without valid coverage.
- **Deployment implications:** Acquisition summary semantics change; historical
  rows retain old fields and should be labelled pre-fix; Viewer restart/deploy.

### EN-03 — P1 — Confirmed defect

**Title:** Crash/restart continuity and partial-bucket persistence can lose or
overwrite energy; corrupt checkpoints silently reset counters.

- **Source:** `src/ari_sofar/local_acquisition/ram_first.py:361-406,475-487,
  611-617,733-744,838-862,1453-1472,1655-1672,1826-1840`;
  PCU continuity reset `owner.py:215-223`, `pcu_dual.py:476-484`.
- **Evidence:** Checkpoint contains cumulative counters and last sample time
  but not `bucket_start`/in-progress bucket stats. Crash loses up to checkpoint
  interval (default 60 s) plus partial minute. Clean flush writes partial bucket;
  same-minute restart resets `last_bucket_value` and same
  `(device,resolution,bucket_start,channel)` row is overwritten via `ON CONFLICT
  DO UPDATE` with only post-restart delta. Restored `last_bucket_value` is
  immediately overwritten; corrupt/unsupported checkpoint silently returns
  `None`; battery continuity is not reset at startup (possible short downtime
  bridge).
- **Consequence:** Energy loss on crash, guaranteed overwrite/loss of pre-
  shutdown partial minute on same-minute restart, hidden counter discontinuity
  on corrupt checkpoint.
- **Correction:** Persist atomic bucket state (bucket start, per-channel
  stats/first/last/covered/gap, last bucket value, device/schema/version/
  checksum); merge/finalize partial buckets idempotently; validate checkpoint
  and emit explicit recovery event on fallback; reset continuity on boot for
  all counters.
- **Regression coverage:** Clean same-minute restart, crash without flush,
  corrupt/wrong-device checkpoint, restart gap <5 s; assert pre/post energy
  counted once, bounded loss explicit, no bridging.
- **Acceptance criteria:** Same-minute restart preserves partial energy exactly
  once; crash loses at most documented interval with explicit reset/gap; corrupt
  checkpoint visible/fail-closed; no double counting.
- **Deployment implications:** Checkpoint schema extension/migration and
  acquisition restart; test upgrade from v1 checkpoint; no Modbus/control change.

### EN-04 — P2 — Confirmed defect

**Title:** Checkpoint payload aliases mutable live counters across threads.

- **Source:** `src/ari_sofar/local_acquisition/ram_first.py:746-752,1564-1572,
  1634-1640,529-549`.
- **Evidence:** `checkpoint()` returns `"counters": self.counters` by
  reference; writer thread serializes later without runtime lock while owner
  mutates counters (and may add PCU module keys).
- **Consequence:** Mixed old/new checkpoint fields can double-integrate after
  restart or raise dictionary-changed-size error, dropping checkpoint.
- **Correction:** Deep-copy counters under lock or serialize under same lock;
  add consistent snapshot helper.
- **Regression coverage:** Concurrent ingest/checkpoint with barrier; assert
  consistent immutable serialization, no errors/mixed timestamps.
- **Acceptance criteria:** Every serialized checkpoint is internally consistent;
  1 Hz ingest + checkpoint never fails/mixes state.
- **Deployment implications:** Local acquisition deploy/restart.

### EN-05 — P2 — Confirmed defect

**Title:** Energy balance fallback treats cumulative `value` as `delta_wh`,
duplicate timestamps overwrite silently, and partial buckets are accepted
without proportional quality gating.

- **Source:** `src/ari_sofar/web/energy_balance.py:587-607,593-599,
  639-645`.
- **Evidence:** `_energy_delta` sets `delta = value` when `delta_wh`/first-last
  absent; `by_channel[channel][key] = ...` last-wins duplicates; only
  `summary_missing` skipped, `summary_partial` with delta included.
- **Consequence:** Value-only cumulative samples could be summed as interval
  deltas (arbitrarily large energy); duplicate timestamps lose evidence;
  partial buckets can inflate energy unless aggregate coverage threshold hides
  them.
- **Correction:** Never use cumulative `value` as delta; require `delta_wh` or
  derive only across consecutive validated timestamped samples; reject/flag
  duplicates; quality/coverage-gate partial buckets and expose exclusions.
- **Regression coverage:** Value-only, duplicate timestamp, partial-quality
  synthetic tests.
- **Acceptance criteria:** Value-only returns unavailable/explicit derived
  semantics, never summed cumulative totals; duplicates explicit; partial
  buckets proportional/withheld.
- **Deployment implications:** Viewer deploy; no acquisition change.

### EN-06 — P2 — Confirmed defect

**Title:** Energy history uses fixed 5000-row limit without pagination/
truncation status; hour/day rollup quality can be falsely complete; PCU
individual and combined/residual use different bucket intersections.

- **Source:** `src/ari_sofar/web/routes.py:1296-1338,1439-1456`;
  `src/ari_sofar/local_acquisition/ram_first.py:893-923,985-1001`;
  `src/ari_sofar/web/energy_balance.py:625-645,747-759`.
- **Evidence:** `/energy` and balance fetch `limit=5000, after=None` and ignore
  `has_more/next_after`; 3 channels over >~27.8 h (minute resolution) can
  truncate; rollup quality expected duration sums only valid rows so missing
  minutes can appear complete; PCU rows computed over own bucket sets while
  combined/residual intersect channels.
- **Consequence:** Silent undercount for long/custom windows; rollups overstate
  coverage; residual not algebraically battery-minus-combined when PCU bucket
  sets differ.
- **Correction:** Paginate or fail closed on `has_more`/truncation; compute all
  energy rows over one explicit common timeline; make hour/day expected
  duration full 3600/86400 s with missing minutes marked gaps; include
  truncation/excluded-bucket metadata.
- **Regression coverage:** >5000-row/36 h window, sparse PCU common timeline,
  hour/day with missing minutes, residual arithmetic.
- **Acceptance criteria:** Truncation explicit/withheld or paginated;
  `residual == battery − combined` at displayed precision; rollup coverage
  reflects all expected minutes/days.
- **Deployment implications:** Viewer query/API + acquisition rollup behavior
  change/rebuild future rollups; historical rows remain old.

### EN-07 — P3 — Confirmed defect (offline evidence analysis only)

**Title:** Trial analysis `integrate()` bridges gaps >5 s despite reporting
“without bridging unobserved gaps”.

- **Source:** local private evidence archive trial analyzer
  `analyze_trial.py:40-63` and commissioning report line 107 (not published in
  Git).
- **Evidence:** Loop always adds trapezoid area/covered time and only increments
  gap counter when `dt>5`; it does not skip gap intervals. Constant 100 W
  battery integral is unaffected, but V×I/AC/PCC/LOAD integrals include gaps.
- **Consequence:** Reported V×I/other cross-check energies and covered seconds
  are slightly overstated and methodology claim is inaccurate.
- **Correction:** Skip gap intervals in integral/covered time or report both
  bridged and unbridged values explicitly; add synthetic gap test.
- **Regression coverage:** Offline analyzer unit test with forced gap.
- **Acceptance criteria:** Covered time excludes gaps or bridging is explicitly
  labelled; no misleading "without bridging" claim.
- **Deployment implications:** Offline evidence script only; re-run analysis if
  used for commissioning decisions.

## 6. Verified strengths and limitations

- Raw-before-decode persistence, raw unsigned words, request/response timestamps,
  latency, catalogue/decoder version/provenance, separate communication/decode/
  storage outcomes, and non-zero-fabrication rules are implemented in the
  central path and covered by synthetic tests.
- Gateway/channel validation checks response length/CRC/framing, serializes
  channel access, enforces 20 ms gap/bounded timeout/no automatic retry, and
  rejects stale/failed shared-snapshot blocks rather than substituting cached
  values.
- Catalogue/decoder rejects unsupported types/function codes/counts/ordering/
  overlaps/scales; signed interpretation occurs only in decoded layer.
- Central signed energy integration splits zero crossings, excludes gaps/
  failures, reports coverage, uses per-sample stored response masks, and does
  not clamp `|PF|>1` or invent values.
- Counter interpretation preserves UTC basis caveat and does not infer resets/
  rollover.
- PCU automatic scheduler has exact selector authority, durable restoration
  journal, identity checks and restart last-verified persistence (subject to
  EMS/MI defects listed in both audits).

**Not proven:** physical reset timezone/rollover, unresolved BMS/PCU/PCC
semantics, exact post-power-cycle inverter behavior, long-loss behavior, and
scientific accuracy/efficiency claims from reported power/V×I residual beyond
quantization limits.
