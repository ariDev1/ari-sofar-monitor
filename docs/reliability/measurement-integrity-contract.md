# Measurement Integrity Contract — Phase 8.2B (WP-03)

Status: **offline implementation and synthetic validation contract**, 2026-12-26.
This document defines the measurement provenance, quality and attribution
contract for the read-only acquisition, projection, diagnostic and Viewer paths.
It records the corrections for **MI-01..MI-08** from the
[measurement integrity audit](measurement-integrity-audit.md). It does not
authorize any physical write, selector write, production deployment, service
restart or configuration change; production deployment and live acceptance
remain pending.

Related documents:

- [Measurement integrity audit](measurement-integrity-audit.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md)
- [Energy accounting contract](energy-accounting-contract.md)
- [Shared acquisition](../shared-acquisition.md)
- [RAM-first storage](../ram-first-storage.md)
- [Acquisition plan](../acquisition-plan.md)
- [Web API](../web-api.md)

## 1. Scope and invariants

The contract applies to:

- Omarchy local acquisition owner and reviewed block masks (`plan.py`,
  `owner.py`);
- local recorder/legacy history and RAM-first snapshot/summary projections
  (`recorder.py`, `ram_first.py`);
- Viewer shared-snapshot projection (`web/snapshot_views.py`);
- auxiliary/metadata/diagnostic probes and their persisted queries
  (`auxiliary_probe.py`, `metadata_discovery.py`, `diagnostics.py`,
  `web/queries.py`);
- Viewer history/measurement presentation (`history.js`, `measurements.js`).

Non-negotiable invariants:

1. **Read-only acquisition.** FC03-only reviewed reads; no broadcasts, scans,
   selector writes or device/logger configuration changes are added by these
   paths.
2. **Measurement first / no fabrication.** Missing, unsupported, unavailable,
   communication-failed, decode-failed, stale, historical, ambiguous, partial
   and unknown measurements are never converted to zero, success or a fresh
   numeric value.
3. **Raw evidence retained.** Failed, withheld or stale evidence preserves raw
   words, timestamps, provenance and explicit error/skip metadata wherever the
   originating block supplied them.
4. **Provenance is part of the measurement.** Catalogue identity/version,
   decoder version, configuration digest, gateway/session identity, snapshot
   sequence, block reference and unit qualification travel with projected
   measurements.
5. **Freshness is evaluated, not assumed.** Fresh means current, successful,
   decoded and within its declared maximum age. Historical/last-success/
   last-verified evidence is labelled as such and never promoted to live or
   combined.

## 2. Canonical provenance fields

Projected shared-snapshot measurements and blocks preserve:

- snapshot contract/service/version/source/device/owner, sequence, cycle
  timestamps and communication outcome;
- `catalogue_id` / `catalogue_version` of the assigned Viewer catalogue and
  the originating snapshot (`snapshot_catalogue_id`,
  `snapshot_catalogue_version`);
- `config_digest`, gateway protocol/channel/slave/session identity;
- block identity (`block_id`, block name, address/count); `raw_block_reference`
  containing snapshot sequence, block name/id, cycle id, address/count and
  source;
- request/response timestamps, latency, `age_s`, `max_age_s` and the snapshot
  reference timestamp used to calculate age;
- decoder version, semantic/validation/sign status, unit and unit status;
- capability status/mask evidence for gated blocks;
- selector/identity evidence for selected-module PCU blocks;
- labelled `last_success` metadata (with `fresh=false`, `stale` and
  `historical` flags).

Block-level provenance is validated against the snapshot and assigned
catalogue. A catalogue-id/version mismatch, missing catalogue identity, block
catalogue/config-digest/gateway-session contradiction, or raw word-count
mismatch withholds decoding with an explicit error; raw block words and
provenance are retained for inspection.

## 3. Measurement state taxonomy

| State | Meaning | Authoritative representation | Fresh? | Value/zero handling |
|---|---|---|---|---|
| Valid/current | Successful communication, current block, valid decode within max age | `outcome="success"`, `fresh=true`, `decode_outcome="success"`, provenance present | Yes | Decoded value with unit/qualification |
| Missing / not acquired | Block was never requested or produced no usable observation | `outcome="not_acquired"` or `"missing"`, no raw words | No | Value unavailable; never zero |
| Unsupported by mask | Reviewed capability mask valid and target bit clear | `outcome="unsupported_by_mask"`, `capability_status="unsupported"`, mask evidence | No | No request issued; unavailable, never zero |
| Capability unknown / mask unavailable | Mask missing, malformed, self-bits invalid, stale, invalidated after recovery or partial multiword block | `outcome="mask_not_acquired"` or `"capability_unknown"`, `capability_status="unknown"`, reason | No | No gated request; unavailable, never zero |
| Communication failed | Timeout/transport/connection/coordination/protocol failure | `outcome` error category, fresh false, error metadata | No | No value fabricated; prior `last_success` retained labelled stale |
| Decode failed / malformed response | Raw words received but decode failed, malformed or wrong word count | `decode_outcome="decode_error"`, explicit `decode_error`, raw words/provenance retained | No | No decoded value claimed |
| Stale | Previously successful block now exceeds max age or mask support changed | `outcome="stale"` or fresh false with `age_s > max_age_s`; last success separate | No | Current value unavailable; last success labelled stale/historical |
| Historical / last verified | One-shot/persisted PCU capture or prior success, not the current observation | `fresh=false`, `freshness="last_verified"`, `historical=true` for last success | No | Displayable only where contract allows; never live or combined as live |
| Ambiguous / conflicting | Conflicting duplicate timestamps/intervals or contradictory identity/provenance | `quality="integrity_conflict"` or explicit conflict exclusion; identity withheld | No | Excluded/withheld, never silently overwritten or summed |
| Partial | Partial mask support for a multiword block, or partial-window source coverage | Explicit partial/unsupported outcome or coverage/gap metadata | No if block incomplete | Only supported/qualified scope may be exposed; unsupported addresses never requested; partial source data carries coverage/gaps |
| Unknown / unresolved semantics | Unit/sign/scope not established (for example `bms_realtime_capacity`, PCU low-side aggregate scope, signed LOAD/EPS or PCC direction) | Neutral `raw`/`unresolved` unit, unresolved qualification metadata, raw words retained | Only if read/decode/fresh criteria pass | Numeric raw value retained without implying percent/verified physical semantics |

Failed/stale/non-success blocks never claim `decode_outcome="success"`; the
projection sets `not_run` when decoding was intentionally withheld or the block
was not a fresh success, and `decode_error` when a decode was attempted and
failed. Measurement age uses the response timestamp and the snapshot reference
(e.g. `generated_at`), never the time of Viewer download.

## 4. Capability-mask contract (MI-01, MI-07)

The reviewed local mask plan includes:

| Mask | Address/count | Gates |
|---|---|---|
| LOAD/EPS mask | `0x0500/4` | LOAD total and L1/L2/L3 registers |
| Internal measurement mask | `0x06C0/4` | DC-bus voltage `0x06CC` |
| Realtime sysinfo mask | `0x0400/4` | Operating state `0x0404`, fault words and reviewed control blocks |
| Other EMS masks | `0x0640/4`, `0x9000/4`, `0x1100/4`, `0x1180/4` | Reviewed control/protection blocks according to the shared plan |

Rules:

- A mask is usable only as four U16 words captured successfully within its
  freshness window, with the mask's own self-bits valid
  (`mask_words_valid` + `mask_self_bits_set`) and the target address bit set
  (`mask_supports_address`).
- LOAD/EPS mask is read in the essential sequence before LOAD registers;
  optional masks are evaluated before gated control blocks in the same cycle.
- Unsupported, missing, malformed, self-bit-invalid, stale or invalidated masks
  record explicit skip outcomes (`unsupported_by_mask`, `mask_not_acquired`,
  `capability_unknown`) and issue **no serial request** to gated addresses.
- Multiword blocks with partial mask support do not request unsupported
  addresses and do not fabricate a complete success; the block records
  explicit partial/unsupported capability evidence.
- Any communication failure invalidates cached capability support; masks must
  be reacquired before support is trusted again. Mask changes re-evaluate
  public freshness and can convert a previously successful block to an
  explicit capability skip; `last_success` remains separately preserved.
- `auxiliary_probe.py` and `metadata_discovery.py` apply the same word type,
  length and self-bit validation before gating; unusable masks yield
  `mask_unavailable`/`capability_unknown` and issue no gated request.

## 5. PCU selected-module attribution (MI-03)

Owner acquisition brackets the selected-module group with selector reads
before and after the measurement group:

- Attribution is valid only when the bracket is consistent and verified
  module/serial identity evidence matches the selected module. Selector
  ordinal alone (no persisted/verified serial identity) is insufficient and is
  withheld fail-closed.
- On inconsistency, missing/unverified identity, mismatch or unexpected
  identity, the affected selected-module blocks are recorded with
  `outcome="attribution_withheld"`, `fresh=false`, explicit
  `error_category`/`withheld_reason`, and raw words in
  `withheld_raw_words`; each block carries `selector_check` evidence. A
  `pcu_selector_inconsistent` / `pcu_selector_identity_unverified` warning
  event is emitted. No selector write is performed.
- `snapshot_views.py` withholds selected-module decoding/values when the
  selector check is missing, inconsistent, attribution-withheld or identity
  unverified/contradictory; raw evidence and provenance remain inspectable.
  Automatic dual-module projection requires decoded module/serial identity
  agreement and settled restoration qualification. Historical one-shot and
  persisted captures remain `last_verified`, never live or combined live.
- Local recorder history, RAM-first energy integration and Battery Energy
  Balance do not integrate or publish withheld selected-module values as fresh
  success; history records explicit `attribution_withheld`/non-fresh evidence
  with raw words. Viewer PCU tables/rows show unavailable/withheld reason
  instead of a number or module attribution.
- Live/history/summary/API/Viewer paths never expose conflicted module
  attribution as current; last-verified evidence remains distinctly labelled.
- Block measurements retain their original `response_received_at` capture time
  and observation identity when consumed by RAM history, summaries and the
  local recorder; cached snapshot republication of an unchanged block
  observation is deduplicated rather than counted as a new sample, while a
  genuine new capture with identical values remains a separate observation.
  Existing stored historical rows are preserved unchanged.
- Phase 8.5B identity/freshness hardenings: live serial identity is compared
  against persisted/verified historical identity (selected identity record,
  legacy known identities, dual restoration journal and persisted automatic
  capture); conflicts are rejected and withhold selected/automatic values.
  Invalid selector attribution and module transitions break energy integration
  continuity. Selected PCU readings retain their actual capture timestamp
  across cached snapshot refreshes and are deduplicated; PCU freshness follows
  the acquisition cadence (block max age / `2 × interval + poll`) rather than
  the generic 15-second Viewer freshness bound. See
  [Phase 8.5B PCU measurement and energy integrity review](../research/phase8-5b-pcu-measurement-energy-integrity-review-20261227.md).

## 6. Units and unresolved capacity (MI-04)

- `bms_realtime_capacity` (`0x900E`) is not labelled `%`.
- Local recorder/summary persistence stores the raw value with neutral unit
  `raw`; shared-snapshot/diagnostic projection exposes neutral unit
  `unresolved` with `unit_status="unresolved"` and preserves the raw integer,
  raw words, original unit metadata where available, and display mapping to
  `raw` in the Viewer.
- History/measurement APIs, diagnostic comparison and local-history views never
  imply percent. Legacy persisted rows with unit `%` are preserved unchanged in
  storage as historical evidence; at the API boundary they are exposed with
  neutral unit `raw`, `original_unit="%"`, `unit_status="unresolved"` and
  explicit legacy-unit metadata (`legacy_unit_row` / `legacy_summary_row`), not
  silently rewritten or presented as `%`.
- Other unresolved units/semantics (PCU low-side aggregate scope, signed
  LOAD/EPS and PCC direction interpretations) remain explicitly qualified as
  unresolved in source-convention metadata.

## 7. Snapshot projection and provenance (MI-05)

`snapshot_to_latest`:

1. Validates assigned catalogue presence and snapshot catalogue
   id/version/config digest/gateway identity before decoding.
2. Validates block-level catalogue/config/gateway provenance when present and
   raw word count against block `count`.
3. Only decodes blocks whose communication outcome is success, whose snapshot
   fresh flag and age are current, with no provenance/attribution/word-count
   error.
4. Copies raw words, raw block reference, provenance, decoder/catalogue
   identity, request/response timestamps and computed age into blocks and
   decoded measurements; derives freshness/stale flags explicitly.
5. Preserves failed/stale block metadata and labelled stale/historical
   `last_success` evidence without claiming decode success.
6. Exposes projection validation details (`projection_validation`,
   `snapshot.catalogue_identity_valid`, `decode_withheld`, validation errors)
   so a consumer can explain why decoding was withheld.

## 8. Auxiliary/diagnostic partial-mask plan identity (MI-08)

- Reviewed diagnostic blocks retain stable parent identity fields
  (`plan_block_name`, `plan_block_address`, `plan_block_count`) and explicit
  sub-block fields (`sub_block_name`, `sub_block_address`,
  `sub_block_count`) in decoded value JSON when partial-mask support produces
  separate address runs.
- `extended_diagnostics`, `diagnostic_history`/latest observations and
  BMS-status evidence query by reviewed plan-block identity, value JSON plan
  identity or bounded parent address range fallback, returning exact response
  timestamps, raw words and sub-block provenance. The schema change is
  additive/JSON-compatible; no destructive migration or production DB rewrite
  is performed.

## 9. Verification and limitations

Offline/synthetic validation covers mask gating (supported, unsupported,
missing, malformed/self-bit-invalid, partial, mask change and recovery),
selector-bracket/identity withholding across owner/projection/history/energy/UI,
neutral capacity units and legacy preservation, snapshot provenance/decode
failure/stale handling, auxiliary/metadata malformed masks and partial-mask
diagnostic queries. See the [Phase 8.2B validation record](phase8-2b-validation.md)
and `tests/test_phase8_2b_measurement.py` plus affected regression/browser
suites.

Limitations and pending work:

- Production deployment and live acceptance (including Omarchy/Viewer restart
  and real-device verification) are not performed by this contract; historical
  production rows are not rewritten.
- Selected-module PCU values are withheld until verified serial/module identity
  evidence is available; identity must be established by the existing reviewed
  read-only identity/commissioning capture and persisted/qualified identity
  path. This is fail-closed but reduces selected-module telemetry availability
  before any identity capture.
- Dynamic UI/API contract changes require coordinated Omarchy/Viewer deployment
  under separate operator approval; automatic dual-PCU remains disabled.
