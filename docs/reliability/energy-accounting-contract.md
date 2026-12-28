# Energy Accounting Contract — Phase 8.2B (WP-04)

Status: **offline implementation and synthetic validation contract**, 2026-12-26.
This document defines the numerical, interval, coverage, durability, API and
historical-analysis contract for integrated energy. It records the corrections
for **EN-01..EN-07** and **MI-02/MI-03/MI-04/MI-06** integration points from the
[measurement integrity audit](measurement-integrity-audit.md). No production
service, database, configuration, physical device or private evidence was
changed; deployment and live acceptance remain pending.

Related documents:

- [Measurement integrity audit](measurement-integrity-audit.md)
- [Measurement integrity contract](measurement-integrity-contract.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md)
- [Energy balance](../energy-balance.md)
- [RAM-first storage](../ram-first-storage.md)
- [Web API](../web-api.md)

## 1. Numerical policy

All integrated energy uses the shared implementation in
`src/ari_sofar/energy_accounting.py`:

- **Interval semantics:** every interval is half-open `[start, end)`. Energy
  belongs to the requested interval only when the source summary chunk is fully
  contained in `[start, end)`; boundary partial chunks are excluded, not
  clipped or proportionally allocated as exact values. Minute summary
  integration splits linear segments at UTC minute boundaries so each summary
  chunk's `delta_start_at`/`delta_end_at` lie inside its labelled bucket.
- **Directional integration:** for signed channels,
  `E_positive = ∫ max(P(t), 0) dt`,
  `E_negative = ∫ max(-P(t), 0) dt`, and
  `E_net = E_positive - E_negative`. For unsigned channels
  (PV/dc voltage-current quantities where physically unsigned), negative values
  are invalid/missing and do not contribute.
- **Exact segment integration:** a segment between `p0` and `p1` over `dt`
  seconds uses exact linear piecewise integration. A segment crossing zero is
  split analytically at the zero crossing; it is never a trapezoid of clamped
  endpoint transforms. Positive and negative magnitudes are converted with
  `W·s / 3600 = Wh`; `1000 Wh = 1 kWh`.
- **API sign contract:** `positive_kwh >= 0`, `negative_kwh <= 0` (signed
  magnitude), and `net_kwh = positive_kwh + negative_kwh`. Internally
  directional counters store non-negative magnitudes.
- **Unit conversion:** exact Wh; `/1000` to kWh at the API boundary; no hidden
  rounding before display. Summary interval bounds and coverage are preserved
  with microsecond-consistent timestamp parsing.

### Source conventions

Exposed as `source_convention`, `source_conventions` and
`directional_definition` metadata on energy/balance responses:

| Channel | Register/encoding | Signed? | Qualification |
|---|---|---|---|
| `battery1_power` | `0x0606`, I16 ×10 W | Yes | Charge-positive documented and empirically supported |
| `inverter_active_power_total` and phases | I16 ×10 W | Yes | Signed reported direction preserved; physical sign interpretation unresolved where not proven |
| `pcc_active_power_total` and phases | I16 ×10 W | Yes | Signed reported PCC; provenance/direction unresolved |
| `load_active_power_total` and phases | I16 ×10 W | Yes | Signed LOAD/EPS preserved; direction interpretation unresolved |
| `pv1_power`, `pv2_power` | U16 ×10 W | No | Physically unsigned; negative impossible/invalid |
| `pcu_selected_lv_power_w` | `0x602F`, I16 ×10 W | Yes | PCU low-side aggregate scope unresolved |

Unresolved physical interpretations remain explicitly qualified; they are not
silently mapped to import/export, consumption or conversion loss.

## 2. Trial window resolution (EN-01)

The retained 2026-12-26 dual-PCU trial requested window was
`2026-12-26T13:09:54.602773Z` → `2026-12-26T13:24:28.333222Z` =
**873.730449 s**. Constant reported battery power of 100 W gives exactly
`873.730449 s × 100 W / 3600 = 24.27029025 Wh`.

The old Viewer reported **24.99329486 Wh** because it integrated whole-minute
buckets (899.758615 s effective span) beyond the requested window and capped
coverage at 1.0. Under this contract:

- only exact summary chunks fully inside `[start, end)` contribute;
- boundary partial chunks and legacy rows without interval bounds are
  explicitly excluded/unavailable;
- the old 24.99329486 Wh row is never reported as exact requested-window
  energy; a legacy row returns `legacy_summary_unavailable`/unavailable;
- when exact sample-bounded chunks exist, the integral equals
  **24.27029025 Wh** within deterministic reference tolerance;
- the response exposes `requested_duration_s`, `valid_integrated_duration_s`,
  `actual_supported_interval(s)`, `available_intervals`, coverage and
  exclusions so a reader cannot mistake partial support for the full window.

## 3. Interval summary schema and coverage (EN-01, EN-02)

`SummaryStore` adds these columns additively (safe `ALTER TABLE` migration;
existing DBs are preserved, not rewritten):

- `delta_start_at`, `delta_end_at` — actual first/last integrated sample
  boundaries for exact energy chunks;
- `integration_basis` — e.g. exact piecewise-linear interval, sample-bound
  mean, missing source, merged partial buckets, rollup of exact children;
- `quality_details` — JSON details (covered seconds, max gap, duplicates,
  conflicts, resets, invalid counts, merge metadata);
- `max_gap_s`.

Coverage and quality rules:

- Coverage is computed from actual valid source observation intervals and
  timestamps, never snapshot ticks; observed-envelope tail gaps to the minute
  boundary are recorded as gaps and prevent a falsely `complete` partial minute.
- Non-PCU sources and summary statistics use the originating block's original
  `response_received_at` capture time and observation identity
  (`observed_sequence`, request/response timestamps, outcome/freshness and raw
  words), not snapshot `generated_at` or snapshot sequence. Cached snapshot
  republication of the same block observation is deduplicated for ring history,
  summaries/statistics and directional energy integration; genuine repeated
  measurements with identical values remain distinct when a new observation
  identity/timestamp is present.
- Minute-frame sealing is per channel and bounded by that channel's own
  physical capture watermark: a window is finalized only after a physical
  capture at or after its half-open end brackets all cross-boundary tails (or
  on explicit finalization/flush). Snapshot publication delay or faster
  unrelated channels never seal a slower channel early. Linear energy segments
  and non-counter sample coverage brackets are split at UTC minute boundaries
  and assigned to the minute containing each half-open segment, so delayed
  publication cannot misattribute tail energy/coverage to the publication
  bucket (AUD-20/AUD-21; verified by property tests over offsets, latency,
  cadence, power direction/zero crossings and minute/hour/day/year boundaries
  against an independent exact reference). Already-emitted minute/channel
  rows are tombstoned so cross-minute clock rollback or out-of-order captures
  cannot recreate duplicate/conflicting rows; their reset/gap detail is
  attributed to the current open frame (or deferred to the next valid frame)
  without bridging or fabricating energy. Present-but-stale/gated or absent
  source blocks provide explicit missing evidence at snapshot time so open
  frames remain bounded.
- Out-of-order, overlap and clock-rollback semantics (clarified Phase 10C):
  within the same minute/channel, a rollback (`dt < 0`) records reset/gap
  detail, rebases live continuity to the rollback sample, retains the
  integrated watermark, and clips future forward segments at that watermark so
  the covered union is integrated exactly once. A replay entirely covered by
  the watermark adds no energy but advances the continuity baseline without
  discarding the watermark, so a later segment past the watermark contributes
  only new time. PCU capture integration uses the same watermark/clipping
  semantics. A rollback across a minute boundary finalizes open frames,
  preserves the tombstoned minute/channel rows, resets watermarks and rebases
  the current bucket so a disjoint earlier, previously unseen timeline
  integrates normally without recreating duplicate/conflicting rows or adding
  negative energy. The legacy `LocalAcquisitionRecorder` derived-counter path
  is an independent SQLite implementation; same-minute rollback retains its
  covered baseline and does not double-count overlaps or drop the next forward
  interval.
- Non-counter summary coverage is cadence-aware from the configured source
  block cadence (for example the BMS protection cadence) with a bounded timing
  tolerance of `min(poll_interval_s, 0.25 * nominal_cadence)`. Intervals within
  `nominal_cadence + tolerance` are accepted as jitter; a genuine missed cycle
  (at least one full cadence late) remains a gap. Directional energy counters
  keep the strict fixed `NORMAL_ENERGY_MAX_GAP_S` (5 s) gap limit unchanged, so
  non-counter cadence tolerance never relaxes energy integration limits.
- A missing/stale/failed/decode-failed/attribution-withheld source breaks
  continuity, increments gaps and does not add covered time or fabricated
  energy.
- Repeated snapshots/sequences or repeated identical timestamps do not add
  energy; identical duplicate summary rows deduplicate, conflicting timestamps
  or intervals are excluded/marked `integrity_conflict`; duplicate signatures
  include evidence-bearing fields (delta/value/max gap/quality details/outcome).
- PCU per-module coverage comes from actual capture timestamps
  (`record_pcu_module_sample`, including selected-only snapshots via their
  preserved `pcu_electrical.response_received_at`), not snapshot cadence;
  repeated cached snapshots at the same capture timestamp deduplicate and add
  no energy or observation; actual capture skew is bounded and reported.
- Invalid selector attribution, selector/module transitions, failed/stale
  captures and process restarts break PCU continuity without fabricating an
  interval; live serial identity conflicts with persisted historical identity
  are rejected and withheld. PCU Viewer freshness uses the per-module
  acquisition window rather than the generic 15-second inverter freshness
  limit; linear 50→0 W and 0→50 W transitions over 30 s each integrate to
  0.208333 Wh (charge) independent of snapshot refresh frequency.
- Each accumulated result exposes `requested_duration_s`,
  `available_duration_s`, `valid_integrated_duration_s`, `missing_duration_s`,
  `excluded_duration_s`, `capture_count`/`capture_counts_by_channel`,
  `gap_count`, `max_gap_s`, `coverage_fraction`/raw,
  `actual_supported_interval(s)` and exclusions.
- Coverage is **not capped** at 1.0; overcoverage is flagged with
  `overcoverage=true` and an explicit `integrity_error`. A complete aggregate
  requires sufficient real source coverage and common support across required
  sources.
- A partial bucket with source gaps below the quality threshold (less than
  80 % of its span covered) is excluded rather than treated as exact energy.

## 4. Duplicate, conflicting and cumulative handling (EN-05)

- Removed the legacy fallback that treated an arbitrary cumulative `value` as
  `delta_wh`.
- Accepted energy requires `delta_wh`, or explicit `first_value`/`last_value`
  with a declared derived-consecutive-pairs basis (`derived_first_last`), never
  value-only cumulative totals.
- Identical duplicate timestamps/intervals collapse once; conflicting values at
  the same timestamp/interval are excluded explicitly (not overwritten) and
  reported in `exclusions`/conflict counts.
- Counter reset/rollover rows are not interval energy and are excluded.
- Partial-window rows carry explicit quality/gap metadata; callers cannot
  silently interpret them as complete.

## 5. Checkpointing, restart and durability (EN-03, EN-04)

Checkpoint file `energy_state.json` schema v2
(`ari_sofar_energy_checkpoint_v2`) contains:

- device identity, schema/version, timestamp, checkpoint interval and documented
  `max_uncheckpointed_loss_s`;
- deep-copied counter state, directional counters, PCU modules, last sequence;
- partial bucket state (`bucket_start`, `bucket_stats`, bucket observed/failed
  flags, plus per-minute `open_buckets` frames, `channel_last_seen_at` and
  `channel_absent_after` physical sealing/missing-evidence watermarks) and PCU
  bucket stats; legacy v2 payloads with only single-bucket state remain
  accepted;
- restart continuity markers (last sample timestamps per channel);
- a SHA-256 checksum over canonical JSON.

Rules:

- `checkpoint()` builds the payload under the integrator lock with deep copies;
  no mutable live counter/bucket aliasing crosses threads.
- Writes are atomic: temporary owner-only file, `fsync`, replace, directory
  `fsync`; checkpoint write errors emit `energy_checkpoint_write_failed` and are
  visible in status/last error.
- On startup, counter totals and partial bucket state are restored. Live
  continuity (`last_sample_at`/`last_source_value`) is reset and restart markers
  create explicit continuity gaps; downtime is never bridged.
- Graceful shutdown finalizes the current partial bucket once, enqueues its
  summary, and writes a fresh checkpoint. A crash can lose at most the
  documented uncheckpointed interval (`energy_checkpoint_interval_s`, default
  60 s) with an explicit continuity reset/gap on restart.
- Same-minute/multiple restarts merge disjoint partial buckets idempotently
  through `SummaryStore`: disjoint intervals combine exactly once, contained
  subsets do not overwrite larger existing energy, identical intervals/deltas
  keep existing, and conflicting same/overlapping intervals are marked
  `integrity_conflict` rather than silently overwritten.
- Legacy v1 checkpoints are accepted preserving counters, with an explicit
  `energy_checkpoint_legacy_loaded` event and continuity reset/missing bucket
  state; v1 does not fabricate partial-bucket continuity.
- Corrupt, unreadable, wrong-device, missing-device or newer/unsupported
  checkpoints (including checksum-valid payloads with malformed nested counter,
  bucket or marker structures) are rejected fail-closed with
  `energy_checkpoint_rejected` and explicit counters/continuity reset metadata,
  never silently accepted as a clean reset or allowed to crash runtime
  construction.

## 6. Pagination, rollups and common timelines (EN-06)

- History/energy routes paginate using deterministic `(bucket_start,
  summary_id)` ordering and composite-safe cursors, with bounded pages
  (default page limit 5000, route maximum pages 200). `has_more`, `pages`,
  `truncated`, `complete`, `error` and next cursor are explicit.
- Truncated, failed or incomplete pagination never returns a calculated energy;
  the response is unavailable/explicit error.
- Hour/day rollups account for expected full 3600 s/86400 s and expected child
  counts (60 minutes/24 hours): missing/conflict/legacy-invalid children
  increment gaps and prevent `complete`; conflict rows are excluded from
  delta/coverage and propagate `integrity_conflict`; coverage/quality propagate
  from validated children rather than summing only present rows as if complete.
- Battery/PCU1/PCU2/combined/residual multi-source calculations use strict
  common aligned exact-interval timelines. Individual channel totals/available
  intervals remain exposed separately. Combined/residual are unavailable when
  timelines are incompatible; residual is always battery minus combined PCU on
  the same common timeline and is descriptive/apparent only, never conversion
  loss or efficiency.
- PCU per-module captures are sequential; allowed capture/interval skew is
  bounded (`pcu_capture_alignment_window_s`) and reported, with excluded skewed
  buckets explicit.
- Persisted automatic `pcu_dual_last_verified` evidence is merged as
  `freshness="last_verified"` alongside live modules and never promoted to
  live or combined live (MI-06).

## 7. Historical analyzer correction (EN-07)

`research/measurement/historical_energy_integrity.py` is the corrected reusable
offline analyzer:

- integrates over explicit `[start, end)` with trapezoidal piecewise-linear
  interpolation (bracketing samples interpolate at the boundary, no
  extrapolation);
- excludes every interval longer than the channel/default `max_gap_s` (default
  **5 s**) from energy and covered time, reporting gap count, timestamps/duration
  and excluded coverage; never bridges gaps;
- uses `Decimal` arithmetic with exact microsecond durations, analytic
  zero-crossing split and independent positive/negative/net outputs;
- counts/skips missing/invalid timestamps/values; collapses identical
  duplicates; handles conflicting duplicate timestamps deterministically
  (`reject` default, `first`/`last`/`mean` options) with explicit reporting;
- reports original vs corrected values, covered seconds, coverage, excluded gaps
  and unobserved boundaries.

The sanitized recalculation is in
`research/measurement/historical_dual_pcu_recalculation.md`. Key result for the
retained trial (`max_gap=5 s`): battery reported energy drops from the legacy
analyzer's **24.269615 Wh** to **23.545832 Wh** over **847.649956 s** covered
(**97.02 %**), with two gaps (20.101395 s and 5.979098 s; 26.080493 s total)
and exact bracketing interpolation at the requested window edges (no unobserved
trailing interval). The theoretical constant-100 W window value remains
24.27029025 Wh, but it is not a fully observed measured integral; cross-check
channels shift by roughly 3–3.3 % in magnitude and directions/residuals remain
consistent with quantization limits. The analyzer refuses writing any output
inside preserved private evidence. Private evidence under `.private-evidence/`
was read-only and unchanged.

## 8. Numerical accuracy and independent validation

`tests/test_numerical_reference_phase8_2b.py` uses an independent
Fraction/analytic polynomial-antiderivative reference (not production code).
Deterministic comparisons cover constant ±100 W/3600 s, zero, missing,
873.730449 s × 100 W, ramps, zero crossings, alternating/irregular intervals,
missing/stale, duplicates/conflicts, clock rollback/forward, restart inside a
bucket, restart after summary persistence, corrupt/incomplete checkpoints,
sparse PCU vs repeated snapshots, partial minute/hour/day boundaries, >5000-row
pagination, differing source coverage, combined residual, identity loss,
historical vs current, repeated queries, Vienna DST display preserving UTC
elapsed, and invariants (positive/negative non-negative, net = pos + neg,
additivity, idempotence, no gap bridging, missing never zero, aggregate coverage
not exceeding requested support, path equivalence).

Deterministic error is within floating-point/reference tolerance (<= 1e-9
relative or 1e-12 absolute in controlled synthetic cases), well below the
**<= 0.1 %** target for controlled nonzero signals; near-zero net energy uses
justified absolute tolerance. This validates arithmetic/semantics only: physical
sensor/register quantization (e.g. 10 W/LSB battery power, 0.1 V / 0.01 A
resolution, 10 W PCU LSB) and sampling/interpolation assumptions remain separate
measurement uncertainty and must be reported with coverage/gaps.

## 9. Compatibility and limitations

- Summary schema changes are additive; historical legacy summary rows and
  checkpoints remain preserved and are explicitly labelled unavailable/old
  rather than rewritten. Legacy summary rows without interval bounds cannot be
  reported as exact energy until new interval-qualified summaries exist.
- No production migrations, VACUUM, checkpoints, compaction, backup or
  deployment were performed; no production database was copied or altered.
- Expanded directional channels increase summary row volume; storage/retention
  impact is not separately benchmarked here.
- Private historical analyzer script remains untouched; the corrected analyzer
  is reusable offline research tooling and does not authorize physical control.
