# Architecture

Python 3.12 package layers are device registry (`devices`), per-device catalogue and pure decoder, read-only transport, one authoritative worker engine, SQLite evidence store, separate calculations and CLI.

## v0.6.4 extended digital acquisition

v0.6.4 adds an opt-in, disabled-by-default diagnostic layer on the same
per-device worker. It uses the immutable
`sofar_g3_aux_122_research@0.5.0-candidate6` catalogue and a fixed reviewed
block plan for faults, device energy counters, internal electrical diagnostics,
BMS-origin measurements, system temperatures/runtime/clock, battery limits and
PCC context. One block is requested after a completed essential cycle; masks
are acquired first, unsupported runs are skipped, and work is deferred rather
than delaying essential acquisition. Raw words are committed before decoding.
No schema migration is required: diagnostic snapshots reuse the auxiliary
tables with `kind=diagnostics_<plan>`. The plans are opt-in and disabled by
default; bounded physical acceptance is recorded in the
[v0.6.4 physical acceptance record](v0.6.4-physical-acceptance-record.md).
Transport exposes only holding-register reads and disconnect; RTU can implement the same contract later.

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
distinct layers. Schema v8 was the operational inverter schema at v0.6.0; the
current release uses schema v9 (see the v0.9.2 migration section). Synthetic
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

Separate `sofar_g3_aux_122_research` candidate1/2/3/4 catalogues have immutable inherited versions and explicit source/revision caveats. A bounded command-line investigation (operator-owned channel, user-confirmed exclusive ownership) uses the **same per-device serialized channel** and one optional FC03 request after each electrical cycle. It reads documented masks first, checks every word of an optional definition against the mask, and skips work when an electrical cycle leaves insufficient slack. Candidate4 adds the reviewed BMS/battery metadata (also available as an opt-in scheduled metadata job when a device assigns it and `bms_discovery` is enabled). It is not a browser-triggered refresh. Schema v6 adds separate auxiliary snapshots/blocks/values and preserves v5 electrical evidence and earlier catalogue/decoder identities. The `SETTINGS` and `ENERGY` drawers query persisted evidence only. See [auxiliary scheduling](auxiliary-acquisition.md), [storage](configuration-evidence.md), and [On Grid research](on-grid-transition-research.md).

## v0.2.0 workstation

`ari-sofar serve` creates one aiohttp application with independent threads running the existing `run_worker` for each enabled valid inverter. Workers outlive browser sessions. An advisory POSIX service lock per physical channel prevents a second local application service or CLI acquisition from accessing the same logger while it is owned. This lock does **not** coordinate different computers. Shutdown sets a stop event, joins workers, closes their SQLite connections, then releases service locks. There is no browser control route for device acquisition.

Workers publish small cycle notifications *after* persistent evidence storage via `loop.call_soon_threadsafe`; each WebSocket client's queue is bounded to two. Discarding a notification does not discard evidence, and reconnecting clients query SQLite. `web/queries.py` opens read-only SQLite connections for bounded history, exact sample, latest completed cycle, raw, diagnostics and derived queries. Only packaged `frontend/css/*.css`, `frontend/js/*.js` and `index.html` are served as static files. Browser JavaScript never decodes Modbus or requests the inverter directly.

Raw blocks, decoded rows and calculated values are separate layers. Frontend sample inspection always references a persisted measurement ID; calculated quantities are generated by the Python calculation layer. Timestamp geometry uses actual per-block response timestamps. Each history dot is an exact stored row; there is no smoothing, resampling, interpolation or normalization for display. Energy calculation is a separate endpoint, using an explicit linear assumption, timestamps and known failed requests. API details: [web-api](web-api.md). Visual comparison/licensing: [design compatibility](design-compatibility.md).

Schema v5 adds indexes only; original evidence columns and the schema-v4 provenance audit are unchanged. Historical pagination and the energy cap bound browser memory/query time. Existing CLI operations remain available when the graphical service does not own acquisition. The server defaults to loopback; a non-loopback bind requires an HTTP Basic password from `ARI_SOFAR_WEB_TOKEN`. Plain HTTP does not encrypt this password; deploy only on trusted private networks or through a tunnel.

## v0.2.1 scientific history

The original aiohttp/SQLite/worker topology is unchanged. `/history/series` requests one measured or backend-calculated series per bounded page, initially newest-first (1–1,200 per UI request, at most 12 pages); live follow fetches only IDs newer than the last displayed measurement or raw block. The browser coalesces live-follow history refreshes to at most one every four seconds (`Live · chart refreshes ≤4 s` in the UI) and requests incremental tails after the initial window; this chart cadence is independent of the acquisition rate. It cancels obsolete queries on context change and reports incomplete pagination rather than pretending a partial viewport is complete. Four series share a timestamp axis but retain individual response times. Calculated S/PF and combined PV-interface power are produced by Python from same-block source measurement IDs; their `derivation` and `sources` remain separate from reported rows. The chart plots discrete points, not reconstructed time-continuous power. Explicit block failures and large timestamp gaps are annotated; sample values remain accessible by keyboard even when geometry overlaps or manual bounds put a point outside the vertical range.

The sample inspector pins `(device, cycle, block, measurement, series)` identity; a rolling viewport never silently reassigns that selection. Its compact summary uses only same-block/cycle data, while the expandable section contains original words, exact decoded values, timing and provenance. If a historical catalogue version is not available, location is explicitly unavailable rather than inferred from the current catalogue. No schema migration was needed. `evidence_export.py` supplies one bounded CLI/web serializer; decoded export filters by **measurement response time** and raw export by **request start time** (including failed requests). Neither export normalizes or rounds evidence.

The three tested blocks are read serially per cycle (AC 0x0484/42, PV 0x0584/6, battery 0x0604/6). This is not an atomic snapshot. Operating-state register 0x0404 is not part of the default `sofar_hyd_g3/0.1.0` schedule; the explicitly assigned `sofar_hyd_g3_v03` catalogue appends one state read after those three blocks. `devices test` performs one read-only diagnostic request, without asserting validated state semantics. Requests, connection setup and teardown share a process and POSIX file lock keyed by physical logger channel, with a five-second lock timeout; local contention is reported as coordination failure, not inverter failure. POSIX local file locks **cannot coordinate independent computers**: avoid overlapping acquisition of the same logger on separate workstations operationally. A lock timeout at teardown cannot guarantee that the transport was disconnected; this is reported, not disguised as a physical failure.

Raw block values are JSON arrays of all received words, inserted before decoding, including unexpected response lengths. A successful response survives decoder and decoded-insert failures. Communication outcome, decoding outcome and storage outcome are separate fields; connection failures have explicit cycle/block records. Latency uses monotonic elapsed time around only the request and is independent of database/decoder time. Decoded records reference a `block_id` and include cycle/device, register address/words, request/response timestamps, latency, catalogue ID/version, decoder version, semantic and sign status. Exports stream rows in bounded batches; raw CSV retains all received words and includes empty placeholders for requests without a response, while raw JSONL uses `raw_words` as the sole authoritative array. Decoded CSV columns `semantic_status`, `validation_status`, and `sign_status` correspond to the stored fields. Calculations are isolated from measured records. Signed energy uses assumed linear interpolation strictly between adjacent successful observations; explicit failed acquisitions or excessive timestamp gaps exclude the entire interval with a reason, never converting missing coverage to zero power. The HTTP export route additionally bounds the requested UTC window to 24 hours (CLI export remains unbounded), validates `HEAD` without database work, and runs the shared serializer and its read-only SQLite connection on a producer thread with a bounded chunk queue and cancellation/cleanup; output bytes and columns are unchanged.

Schema v4 migrates schema-v1/v2/v3 SQLite databases transactionally. It retains all original evidence columns and values. Links require matching cycle and device, full register range and every raw word, and exactly one candidate block. An additive `provenance_audit` records old and new metadata for ambiguous/unverified/relinked historical references; unresolved links remain NULL. Existing incorrect links are corrected only as auditable linkage metadata, never by rewriting raw or decoded evidence. Review `Store.provenance_issues()` or the status audit count after migration. Legacy provenance that was never stored is explicitly `legacy_unknown`. Device-specific catalogue compatibility status is recorded with each cycle. The program does not delete or recreate a database. Keep an external backup before migration.

The TOML registry is authoritative. `config.example.toml` deliberately omits real IPs; copy to ignored `config.toml` and enter local settings. Configuration-owned relative paths (`database`, `catalogue`, `meter_database`, `meter_registry` and per-device metadata/diagnostics catalogues) resolve against the resolved directory of the config file, not the process working directory; absolute paths are preserved. If a legacy working-directory-relative evidence database exists at a different path, startup refuses to switch silently and reports the conflict without moving/copying evidence. Explicit meter CLI/environment paths retain their explicit meaning, and `start-sofar-monitor.sh` also `cd`s to the repository root as a secondary defense. Invalid individual devices (including unsupported transports, booleans supplied where integers/floats are required, or non-boolean booleans) are reported with clear field errors and skipped, disabled and placeholder devices remain harmless, and unsafe duplicate enabled physical channels are excluded without stopping independent devices. Invalid global TOML or duplicate device IDs still reject the registry. `device.catalogue` resolves an ID-named TOML catalogue and validates declared model/firmware compatibility per device. Wildcard compatibility means only that the catalogue does not impose a specific match; it is not proof of semantic equivalence or physical accuracy. Bounded runs count attempts and cannot retry unavailable connections indefinitely. Permanent acquisition reconnects with capped exponential backoff after all-block failures and records unavailable states. Status separates the last success, known communication failures, semantic uncertainty and missing history; repeated identical successful observations remain valid.

## v0.9.1 quality and reliability stabilization

The finalized v0.9.1 release preserves schema v8, all electrical formulas/signs/units/phase identities, raw-before-decode evidence, provenance, catalogue identities, retention, acquisition cadence and the three themes. Relative config-owned paths now resolve beside the config file with a legacy CWD-relative database conflict diagnostic; device configuration rejects unsupported transports and boolean/integer or boolean/float type confusion. One backend capability annotation function uses each measurement's own stored response block mask across `latest`, `cycles`, `samples`, `history`, `history/series`, derived/calculated sources and calculated exports; missing/invalid mask words yield `capability_status: "unknown"` and mask-unsupported phase active power retains its diagnostic-only flags. `non_active_power_var` documentation now matches its intentional zero-RMS semantics without changing the formula. `raw?block=internal` maps to the stored internal block names (`state`, `internal_mask`, `dc_bus_voltage`) with meaningful empty-state handling. HTTP export is bounded to 24 hours, supports `HEAD` validation and streams from a producer thread/queue with backpressure, cancellation and producer-owned database connection; at most four concurrent HTTP exports are admitted per process (excess requests return 429 before DB/thread work). The browser separates **Pause acquisition/Resume acquisition** from **Pause chart/Resume chart**, disables redundant Return to live, avoids clearing selection when resuming the chart, stops acquisition polling when no worker is running, eliminates duplicate initial extended-diagnostics requests, invalidates stale hidden Raw content on device switch, adds copy/export inline feedback and validation, displays meter registry `notes`, closes obstructing drawers for internal history navigation, and clarifies status/terminology without redesigning the layout. Live-follow history is explicitly labelled as refreshing at most every 10 s; faster refresh remains deferred. See [v0.9.1 quality and reliability](v0.9.1-quality-reliability.md).


## v0.9.2 performance and architectural hardening

The finalized v0.9.2 release (`feature/v0.9.2-performance-architecture`, base commit `bc5c263` v0.9.1) uses application version **0.9.2** and adds an additive **schema v9** migration (indexes only, no evidence row rewritten). Existing schema-v8 deployments remain on schema v8 until a separately operator-authorized migration. Local migration ownership (thread + POSIX advisory lock) serializes initialization; the version is re-read after ownership and inside `BEGIN IMMEDIATE` migration transactions, newer schemas are refused without downgrade/replacement, and fresh databases create the full v9 schema directly. Additive indexes target fixed-window/scaling queries: `measurements_latest`, `blocks_calculated_series`, `blocks_device_block_desc`, `cycles_started_at`, `auxiliary_blocks_snapshot`. Database retrieval, pure electrical derivation (`ari_sofar.derived`), stored-row/state interpretation (`ari_sofar.evidence`) and centralized capability interpretation (`ari_sofar.capability`) are separated; `evidence_export` imports core domain/evidence rather than web queries, and `cli` ↔ `web.application` share neutral `ari_sofar.runtime` construction helpers with no module-import cycle.

Acquisition batches essential JSON evidence writes into three commit boundaries: one transaction commits the cycle row and all raw response blocks before decoding (raw-before-decode durability; batching may change the interval between receipt of an individual response and its durable commit), one transaction commits decode outcomes and decoded rows with per-block savepoints/isolated storage-failure outcomes, and the cycle completion commits separately. Optional scheduler blocks retain raw-before-decode ordering with bounded transactions. A confirmed established-session disconnect (`TransportConnectionLostError`, category `connection_lost`) short-circuits remaining essential requests for that failed cycle and releases/backs off the transport, while request timeouts/protocol/invalid-response/generic per-block failures continue to record every attempted block. Transport construction uses one registry (`solarman_v5` only; RTU/TCP remain explicitly unsupported), error categories preserve underlying exception details, and teardown lock timeout attempts best-effort closure of the worker-owned transport while still reporting coordination failure. Structured operational logging uses stdlib logging with explicit redaction and optional local rotating file.

Calculated historical series use catalogue-aware stored block/measurement identities (older valid catalogues reconstruct with their own identity; inconsistent/missing source metadata is withheld) and an additive compact opt-in mode (`compact=1`, retention of exact sample identity/value/unit/origin/qualification/calculation version and stable evidence reference; full derivation at `/calculated-samples/{block_id}`). Live `/latest` supports an additive compact projection (query `compact=1` or header `X-ARI-SOFAR-View: compact`) used by the browser without changing the full default endpoint; blocks replace repeated raw words with a count and derived sources retain presentation/provenance fields with shorter key spelling. Historical `/energy` applies each stored sample's own response-block mask, excludes capability-unsupported samples with explicit coverage exclusions, and no longer uses the latest mask retrospectively. Counter display uses the backend-authoritative `counter_interpretation` returned with diagnostic history (UTC acquisition-date basis explicitly not confirmed physical inverter-local reset boundaries; the inverter reset timezone remains unresolved; no fabricated device-restart attribution). Out-of-range calculated power factors (`|PF| > 1`) are preserved unchanged with `outside_expected_range`, are not silently clamped, and are not presented as validated conventional power factors. The frontend-only vector angle remains explicitly display-only geometry with no backend calculation version/eligibility/export. History live refresh cadence is reduced to ≤4 seconds after incremental/query optimization; acquisition cadence is unchanged.

Operational database tools: `ari-sofar backup` (SQLite online backup API, explicit new destination, private permissions, atomic publish/cleanup, metadata/verification), `ari-sofar check-db` (quick/full SQLite integrity, schema/required index and foreign-key checks with documented costs), and `ari-sofar restore` (verified backup to a new destination only, never overwriting/running-database replacement). Retention continues bounded deletion batches with latest-knowledge preservation; storage report device ranges use index-ordered lookups and keep-set discovery avoids full history window partitions. Benchmark interpretation limits: million-cycle results use reduced measurement density and RAM-backed tmpfs storage and only three repeated observations; synthetic migration measurements are planning evidence only, and production migration duration and storage requirements depend on the actual database, filesystem and workload. See [v0.9.2 database migration](v0.9.2-database-migration.md), [backup/recovery](v0.9.2-backup-recovery.md), [performance/architecture](v0.9.2-performance-architecture.md), [final acceptance review](v0.9.2-acceptance-review.md), and [implementation report](v0.9.2-implementation-report.md).


## v0.9.2.1 candidate: native read-only Modbus RTU transport

The `feature/v0.9.2.1-modbus-rtu` candidate keeps application version 0.9.2 and
schema v9 and adds `ari_sofar.transport.modbus_rtu` through the existing
transport registry (`solarman_v5` and `modbus_rtu`; `modbus_tcp` remains
unsupported). One device can use native RTU while another keeps SOLARMAN;
acquisition, decoding, scheduling, persistence, APIs, exports and UI evidence
layers are shared unchanged. pyserial 3.5 is an optional `[rtu]` extra imported
only when an RTU session opens; SOLARMAN-only installations need no pyserial.

The RTU adapter emits only validated FC03 requests (CRC-16 Modbus, low byte
first), validates exact response framing/CRC/byte count/slave/function and FC03
exceptions, preserves original unsigned register words and available raw
response bytes on failure, and never retries. Host-observed monotonic spacing
enforces the greater of the configured 20 ms minimum gap and the 3.5-character
RTU frame separation at the shared serial channel, covering essential, optional,
metadata, diagnostics, CLI and consecutive-cycle requests. Writes/flushes and
receives are deadline-bounded. Failed framing/timeout/late-byte transactions
quarantine the session (no further transmission until disconnect/reconnect),
reject pending unsolicited bytes instead of flushing them, and apply a
conservative recovery window; valid Modbus exceptions remain explicit
`modbus_exception` errors. Device-specific serial paths are canonicalized for
worker, service and transport-session ownership (`flock` plus pyserial
`exclusive=True`/`TIOCEXCL`), duplicate enabled aliases are rejected, and
ownership is released only after idempotent disconnect. Local locks do not
coordinate workstations or privileged/non-cooperating processes; the hardware
requires a single bus master.

Configuration validates RTU fields statically without opening hardware,
rejects broadcast slave 0, invalid framing/timeout, gaps below 20 ms and flow
control, and handles SOLARMAN-only fields explicitly. Metadata/UI display
transport-specific serial parameters and omit meaningless TCP port/logger
serial values for RTU devices. Worker reconnect re-resolves persistent by-id
paths and invalidates cached capability masks before gated requests. Schema v9
does not persist per-sample transport provenance: current transport configuration
is labelled `current_configuration_only` and historical evidence is never
relabelled. A future additive migration proposal is documented in
[Modbus RTU transport](modbus-rtu.md) for separate owner approval; no schema v10
is introduced.


## v0.9.2.1 flexible communication and remote RS485 gateway

The candidate extends the v0.9.2.1 work with a physical-inverter /
communication-interface separation. `Device` remains the stable measurement
and history identity; additive `[[devices.interfaces]]` configuration defines
one or more interfaces (`solarman_v5`, local `modbus_rtu`, remote `remote_rtu`).
Legacy flat single-transport rows remain valid and synthesize one `legacy`
interface. `active_interface` explicitly selects one active interface (or
`"none"`); only it is owned, opened, polled and able to produce live errors.
Inactive alternatives are never polled/alarmed (`Not selected — not polled`),
and no automatic failover, simultaneous polling or duplicate workers exist.
Changing active interface currently requires configuration selection and a
controlled service restart; runtime switching is deliberately deferred.

The dedicated gateway lives in `ari_sofar.gateway` with an independent
`ari-sofar-gateway` entry point and `[gateway]` optional extra (pyserial only on
top of the base aiohttp dependency). It reuses `ModbusRtuTransport` directly for
FC03 framing/CRC, local 20 ms timing, strict validation, ownership and
quarantine/no-retry behavior; it imports no viewer, SQLite storage, acquisition
worker, decoder, calculations or frontend. Its versioned JSON HTTPS protocol
(`ari-rtu-gateway/1`) enforces strict request schema, authorization, explicit
FC03 register allowlist, bounded body/concurrency/rate limits, bounded duplicate
suppression, explicit failure envelopes with raw failure evidence, and
health/status without physical inverter reads. Loopback-bound HTTP is supported
only for authenticated SSH-tunnel deployment; non-loopback requires TLS with
certificate verification and Bearer-token authentication from owner-only files.
Shutdown waits for or safely cancels bounded in-flight serial operations before
releasing ownership.

`ari_sofar.transport.remote_rtu` implements the shared read-only client contract
with no pyserial dependency, validates the complete gateway envelope
(protocol/request ID/session/channel/slave/address/quantity/words), preserves
raw failure bytes and distinguishes network RTT/timeout/gateway availability/
authentication/serial failures. Worker reconnect/backoff and capability-mask
invalidation remain unchanged. Identity verification uses a fixed reviewed
bundle of existing identity definitions when expected identity/strict policy/
multiple interfaces require it: known mismatch or strict unverified identity
blocks measurements (`identity_mismatch`/`identity_unverified`), provisional
unavailable status is explicit, and existing history is never appended with
another inverter's measurements. Viewer Device details adds a Communication
interfaces card/carded diagnostics using existing themes; credentials/serials
remain withheld and no runtime switching button exists. Schema v9 is preserved;
current interface metadata is labelled current-configuration-only, historical
rows are not relabelled, and the proposed future additive acquisition-session
provenance migration remains for separate approval. Pyserial ownership
documentation is corrected: `exclusive=True` uses advisory `flock`, not the
`TIOCEXCL` ioctl; explicit Linux `TIOCEXCL` best-effort is also applied and
tested on a pseudo-terminal.
