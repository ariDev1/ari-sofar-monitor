# Architecture

Python 3.12 package layers are device registry (`devices`), per-device catalogue and pure decoder, read-only transport, one authoritative worker engine, SQLite evidence store, separate calculations and CLI.

## v0.6.4 extended digital acquisition (development)

v0.6.4 adds an opt-in, disabled-by-default diagnostic layer on the same
per-device worker. It uses the immutable
`sofar_g3_aux_122_research@0.5.0-candidate6` catalogue and a fixed reviewed
block plan for faults, device energy counters, internal electrical diagnostics,
BMS-origin measurements, system temperatures/runtime/clock, battery limits and
PCC context. One block is requested after a completed essential cycle; masks
are acquired first, unsupported runs are skipped, and work is deferred rather
than delaying essential acquisition. Raw words are committed before decoding.
No schema migration is required: diagnostic snapshots reuse the auxiliary
tables with `kind=diagnostics_<plan>`. The operational service remains on the
v0.6.3 path until physical acceptance and release approval. Transport exposes only holding-register reads and disconnect; RTU can implement the same contract later.

## v0.6.1 measurement visibility

v0.6.1 changes presentation and diagnostics only. The main workspace gains a
compact Internal area that distinguishes latest-cycle acquisition from the
latest successful DC-bus/state observation, reports exact age and freshness,
and links directly to internal history. Device details is reorganized into
Overview, Internal measurements, Battery/BMS, PCC & meter, Firmware & identity
and Raw evidence tabs; raw register evidence remains complete and filterable.
No register request, scheduling policy, schema, database migration, private
configuration or calculation eligibility changes.

## v0.6.0 CHINT measurement-source integration

v0.6.0 adds an independent CHINT DTSU666 measurement-source path. It parses
passively observed Modbus RTU bytes only; there is no transmit method, no
second master and no browser-triggered meter acquisition. A separate meter
schema v1 SQLite database stores raw frames/exchanges before decoding and keeps
secondary values, unvalidated primary candidates and calculated RMS S/PF/N in
distinct layers. The operational inverter schema v7 is unchanged. Synthetic
fixtures exercise F32 decoding, scaling once, CT/PT authority, signed P/Q, PF,
frequency, energy counters, CRC/framing failures, exceptions, duplicates,
timeouts and missing data. A read-only API and the existing drawer pattern
expose status, latest/history, raw frames and an explicit asynchronous
comparison with inverter-reported PCC values. No physical CHINT capture, semantic
promotion or calculation eligibility is included. See
[CHINT integration](chint-integration.md) and
[physical integration](chint-physical-integration.md).

## Accepted v0.4.2 baseline and v0.5.0 functional release

v0.4.2 documents and preserves the complete measurement-source architecture: inverter-internal AC, the inverter's separate PCC register block, the configured PCC sample mode, BMS/battery evidence, energy counters and the logger transport. `0x1060` is recorded as **inverter configuration**, not meter identity, presence, wiring or communication status; the operator-confirmed CHINT DTSU666 meters on both installations are installation reference, not acquired metadata. Raw words, decoded rows and calculated quantities remain separate layers.

v0.5.0 adds one reviewed live catalogue extension, `sofar_hyd_g3_v05/0.5.0`, which inherits every base definition and defines `dc_bus_voltage` at `0x06CC`. The adaptive scheduler now supports the state and internal DC-bus optional measurements with independent latency, freshness, deferral and capability state. The DC bus is capability-gated by `0x06C0` bit 12; the software default is disabled, and adaptive DC-bus monitoring was activated operationally on both installations after separate integrated acceptance. The latest API, Device details, historical Internal group and offline analysis expose state and stored bus evidence without treating historical values as live. Essential AC/PV/battery acquisition remains first and the base `sofar_hyd_g3/0.2.0` catalogue remains valid for state-only operation.

v0.4.3b5 prepares productive adaptive operating-state acquisition on the existing `sofar_hyd_g3/0.2.0` catalogue without changing its identity, definitions or essential electrical layout. It documents reversible private activation/rollback, adds state observation-interval/max-gap diagnostics, and prepares a capability-gated internal DC-bus integration and compact visualization path without activating `0x06CC`.

v0.4.3b4 corrects adaptive recovery and deadline authority: the failure penalty and latency history are time-bounded (no permanent lockout), a startup fallback of 0.15 s is used, and the scheduler shares the worker's earliest next-start target rather than overestimating margin. An adaptive acceptance mode with temporary ARI/Labor margins is added; no policy is activated.

v0.4.3b3 adds deadline-aware, per-device scheduling for only explicitly reviewed optional measurements. Operating state is the first; the internal DC bus is not activated. Policies (`catalogue`, `disabled`, `every_cycle`, `fixed_interval`, `adaptive`) preserve base/v03 behavior when absent, always complete the essential AC/PV/battery sequence first, use monotonic timing, include the existing metadata reserve, and never create evidence for a deferral. No second worker, transport, arbitrary-register mechanism or schema change is introduced.

v0.4.3b2 extends the bounded acceptance utility with explicit baseline/extended modes, a separate temporary acceptance database, allowlist-enforced request plans, monotonic cycle/latency metrics, machine-readable results and repeated-failure termination. Physical execution remains separately authorized.

v0.4.3b1 adds the operating-state acquisition investigation and internal DC-bus research. The smallest state-coverage fix is configuration-only: assign `sofar_hyd_g3_v03/0.3.0-candidate2`, which appends one `0x0404/1` FC03 read after the unchanged AC/PV/battery blocks. No code or schema change is required for 1 s state acquisition; 2 s/5 s cadence needs a separately reviewed scheduler and is not implemented. The offline analysis now distinguishes acquired/failed/unavailable/not-requested state and reports last-known/stale context separately, never as a same-cycle observation. The existing `0x06CC` DC-bus definition and stored evidence are documented; no acquisition was activated.

v0.4.3b0 adds research only: CHINT DTSU666 communication/register documentation (isolated meter-side catalogue, not assigned and outside the inverter namespace), F32 decoder corrections, and an expanded read-only offline analysis (`scripts/analyze_electrical_consistency.py`). The analysis now includes operating-state-conditioned evidence (same-cycle state only; unknown codes and missing state preserved), absolute-power current-floor bins with positive/negative direction, total-Q transition provenance, reproducible state/identity segments, and a counter continuity policy that separates endpoint differences from verified increments while preserving the unresolved inverter daily-reset timezone. No acquisition schedule, catalogue assignment, device identity, database schema, persistence path or measurement-eligibility policy changes.

## v0.3.0 research foundation (not full milestone acceptance)

The v0.2.1 workstation and its legacy `sofar_hyd_g3/0.1.0` catalogue are unchanged. `sofar_hyd_g3_v03/0.3.0-candidate1` inherits definitions **without rewriting them**; assigning it explicitly appends one `0x0404` state request *after* AC/PV/battery in each worker cycle. State transitions link exact adjacent completed cycles and first observed new-state timestamps, never the unknowable physical transition instant. New read-only API endpoints retrieve persisted state-transition and auxiliary snapshots. Browsers cannot issue physical reads.

Separate `sofar_g3_aux_122_research` candidate1/2/3/4 catalogues have immutable inherited versions and explicit source/revision caveats. A bounded command-line investigation (operator-owned channel, user-confirmed exclusive ownership) uses the **same per-device serialized channel** and one optional FC03 request after each electrical cycle. It reads documented masks first, checks every word of an optional definition against the mask, and skips work when an electrical cycle leaves insufficient slack. Candidate4 adds the reviewed BMS/battery metadata (also available as an opt-in scheduled metadata job when a device assigns it and `bms_discovery` is enabled). It is not a browser-triggered refresh. Schema v6 adds separate append-only auxiliary snapshots/blocks/values and preserves v5 electrical evidence and earlier catalogue/decoder identities. The `SETTINGS` and `ENERGY` drawers query persisted evidence only. See [auxiliary scheduling](auxiliary-acquisition.md), [storage](configuration-evidence.md), and [On Grid research](on-grid-transition-research.md).

## v0.2.0 workstation

`ari-sofar serve` creates one aiohttp application with independent threads running the existing `run_worker` for each enabled valid inverter. Workers outlive browser sessions. An advisory POSIX service lock per physical channel prevents a second local application service or CLI acquisition from accessing the same logger while it is owned. This lock does **not** coordinate different computers. Shutdown sets a stop event, joins workers, closes their SQLite connections, then releases service locks. There is no browser control route for device acquisition.

Workers publish small cycle notifications *after* persistent evidence storage via `loop.call_soon_threadsafe`; each WebSocket client's queue is bounded to two. Discarding a notification does not discard evidence, and reconnecting clients query SQLite. `web/queries.py` opens read-only SQLite connections for bounded history, exact sample, latest completed cycle, raw, diagnostics and derived queries. Only packaged `frontend/css/*.css`, `frontend/js/*.js` and `index.html` are served as static files. Browser JavaScript never decodes Modbus or requests the inverter directly.

Raw blocks, decoded rows and calculated values are separate layers. Frontend sample inspection always references a persisted measurement ID; calculated quantities are generated by the Python calculation layer. Timestamp geometry uses actual per-block response timestamps. Each history dot is an exact stored row; there is no smoothing, resampling, interpolation or normalization for display. Energy calculation is a separate endpoint, using an explicit linear assumption, timestamps and known failed requests. API details: [web-api](web-api.md). Visual comparison/licensing: [design compatibility](design-compatibility.md).

Schema v5 adds indexes only; original evidence columns and the schema-v4 provenance audit are unchanged. Historical pagination and the energy cap bound browser memory/query time. Existing CLI operations remain available when the graphical service does not own acquisition. The server defaults to loopback; a non-loopback bind requires an HTTP Basic password from `ARI_SOFAR_WEB_TOKEN`. Plain HTTP does not encrypt this password; deploy only on trusted private networks or through a tunnel.

## v0.2.1 scientific history

The original aiohttp/SQLite/worker topology is unchanged. `/history/series` requests one measured or backend-calculated series per bounded page, initially newest-first (1–1,200 per UI request, at most 12 pages); live follow fetches only IDs newer than the last displayed measurement or raw block. The browser coalesces history refreshes to at most one every four seconds, cancels obsolete queries on context change, and reports incomplete pagination rather than pretending a partial viewport is complete. Four series share a timestamp axis but retain individual response times. Calculated S/PF and combined PV-interface power are produced by Python from same-block source measurement IDs; their `derivation` and `sources` remain separate from reported rows. The chart plots discrete points, not reconstructed time-continuous power. Explicit block failures and large timestamp gaps are annotated; sample values remain accessible by keyboard even when geometry overlaps or manual bounds put a point outside the vertical range.

The sample inspector pins `(device, cycle, block, measurement, series)` identity; a rolling viewport never silently reassigns that selection. Its compact summary uses only same-block/cycle data, while the expandable section contains original words, exact decoded values, timing and provenance. If a historical catalogue version is not available, location is explicitly unavailable rather than inferred from the current catalogue. No schema migration was needed. `evidence_export.py` supplies one bounded CLI/web serializer; decoded export filters by **measurement response time** and raw export by **request start time** (including failed requests). Neither export normalizes or rounds evidence.

The three tested blocks are read serially per cycle (AC 0x0484/42, PV 0x0584/6, battery 0x0604/6). This is not an atomic snapshot. Operating-state register 0x0404 is not part of the default `sofar_hyd_g3/0.1.0` schedule; the explicitly assigned `sofar_hyd_g3_v03` catalogue appends one state read after those three blocks. `devices test` performs one read-only diagnostic request, without asserting validated state semantics. Requests, connection setup and teardown share a process and POSIX file lock keyed by physical logger channel, with a five-second lock timeout; local contention is reported as coordination failure, not inverter failure. POSIX local file locks **cannot coordinate independent computers**: avoid overlapping acquisition of the same logger on separate workstations operationally. A lock timeout at teardown cannot guarantee that the transport was disconnected; this is reported, not disguised as a physical failure.

Raw block values are JSON arrays of all received words, inserted before decoding, including unexpected response lengths. A successful response survives decoder and decoded-insert failures. Communication outcome, decoding outcome and storage outcome are separate fields; connection failures have explicit cycle/block records. Latency uses monotonic elapsed time around only the request and is independent of database/decoder time. Decoded records reference a `block_id` and include cycle/device, register address/words, request/response timestamps, latency, catalogue ID/version, decoder version, semantic and sign status. Exports stream rows in bounded batches; raw CSV retains all received words and includes empty placeholders for requests without a response, while raw JSONL uses `raw_words` as the sole authoritative array. Decoded CSV columns `semantic_status`, `validation_status`, and `sign_status` correspond to the stored fields. Calculations are isolated from measured records. Signed energy uses assumed linear interpolation strictly between adjacent successful observations; explicit failed acquisitions or excessive timestamp gaps exclude the entire interval with a reason, never converting missing coverage to zero power.

Schema v4 migrates schema-v1/v2/v3 SQLite databases transactionally. It retains all original evidence columns and values. Links require matching cycle and device, full register range and every raw word, and exactly one candidate block. An additive `provenance_audit` records old and new metadata for ambiguous/unverified/relinked historical references; unresolved links remain NULL. Existing incorrect links are corrected only as auditable linkage metadata, never by rewriting raw or decoded evidence. Review `Store.provenance_issues()` or the status audit count after migration. Legacy provenance that was never stored is explicitly `legacy_unknown`. Device-specific catalogue compatibility status is recorded with each cycle. The program does not delete or recreate a database. Keep an external backup before migration.

The TOML registry is authoritative. `config.example.toml` deliberately omits real IPs; copy to ignored `config.toml` and enter local settings. Invalid individual devices are reported and skipped, disabled and placeholder devices remain harmless, and unsafe duplicate enabled physical channels are excluded without stopping independent devices. Invalid global TOML or duplicate device IDs still reject the registry. `device.catalogue` resolves an ID-named TOML catalogue and validates declared model/firmware compatibility per device. Wildcard compatibility means only that the catalogue does not impose a specific match; it is not proof of semantic equivalence or physical accuracy. Bounded runs count attempts and cannot retry unavailable connections indefinitely. Permanent acquisition reconnects with capped exponential backoff after all-block failures and records unavailable states. Status separates the last success, known communication failures, semantic uncertainty and missing history; repeated identical successful observations remain valid.
