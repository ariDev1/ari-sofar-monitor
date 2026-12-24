# Independent ARI EMS architecture and safety design (research/design only)

> **Phase 2E reconciliation note:** The EMS research runtime described here
> remains shadow/simulation/read-only and never performs autonomous physical
> writes. Separately, the production monitor exposes an explicitly enabled,
> independently authorized operator physical-control workflow through the
> restricted command gateway; see [architecture](architecture.md),
> [interactive physical control](interactive-physical-control.md),
> [control commissioning baseline](control-commissioning-baseline.md) and
> [remote RS485 gateway](remote-rs485-gateway.md). Historical design statements
> below about the monitor/gateway having no write endpoint refer to the
> read-only default/EMS research boundary, not the separate command-gateway
> mode.

Status: Phase 2 read-only EMS foundation implemented; Phase 3 live shadow
commissioned; Phase 4 control-readiness/restricted command preparation
implemented and simulated, 2026-12-16. **No write-capable EMS component,
gateway write endpoint, inverter write path, Passive Mode activation or browser
control is implemented.** See [physical-control-readiness](physical-control-readiness.md). The production
monitor remains a local, single-owner, read-only FC03 acquisition/query service
with schema v9 and unchanged configuration/UI contracts. The implemented
shadow/replay/simulator/research-DB/workspace details and commands are in
[ems.md](ems.md) and
[Phase 3 live shadow commissioning](research/ems-live-commissioning.md);
related evidence is in
[external-energy-management](research/external-energy-management.md) and
[passive-mode-registers](research/passive-mode-registers.md).

## 1. Boundary: read-only monitoring is not a control plane

Current runtime ownership and read-only invariants stay intact:

| Layer | Current authority | Contract |
|---|---|---|
| Monitor acquisition | `acquisition.py`, `transport/`, `runtime.py`, `web/ownership.py` | One worker per active interface, FC03 reads only, raw-before-decode SQLite schema v9, exclusive local `ServiceOwnership` |
| Transports | `solarman_v5`, `modbus_rtu`, `remote_rtu` in `transport/factory.py` | Read-only `RegisterTransport` contract (`read_holding_registers`, `disconnect`); no write/scan method |
| ARI gateway | `gateway/` (`ari-rtu-gateway/1`) | Independent standalone FC03-only allowlisted endpoint with auth/TLS/loopback tunnel, duplicate/busy/rate limits; no viewer/DB/decoder; no write endpoint |
| CHINT passive meter path | `chint/` + separate schema-v1 meter DB | Receive-only passive frames/exchanges/observations; synthetic fixtures only until physical capture authorized; never polls meter |
| Browser/API | `web/application.py`, `routes.py`, `frontend/` | Query/display only; cannot contact logger/inverter or write configuration |
| Research diagnostic | `ems_research.py`, `tools/ems_diagnostic.py` | Not imported by production; fixed FC03-only external-control read plan; exclusive ownership; separate evidence DB; no write method |
| EMS research runtime | `ems/*`, `config.ems.example.toml`, viewer EMS workspace | Separate disabled-by-default shadow/replay/simulation engine consuming existing measurements; separate research DB; GET-only API/workspace; no transport/write path |

A future independent EMS controller must be a **separate process/service** with
its own explicit authorization, audit, failure handling and write-capable
protocol/configuration. It must not be smuggled into the monitor service,
browser, Solarman adapter or gateway's existing read-only protocol. The
monitor/UI should only consume persisted EMS status/evidence read-only, and
must remain able to run without the EMS.

## 2. Target component architecture

```text
                    ┌─────────────────────────────────────────────┐
                    │ Production monitor (unchanged, read-only)   │
                    │ acquisition workers + schema v9 + web/API   │
                    └───────────────▲─────────────────────────────┘
                                    │ FC03 reads
        ┌───────────────────────────┴───────────────────────────┐
        │ Existing ARI RS485 gateway/tunnel (read-only FC03)     │
        │ ari-rtu-gateway/1: auth, allowlist, serial ownership   │
        └───────────────┬───────────────────────────────────────┘
                        │ RS485 (one master at a time)
                ┌───────▼────────┐
                │ SOFAR HYD      │
                │ ARI / Labor    │
                └───────▲────────┘
                        │ future separate authorized write path
                        │ (NOT implemented; distinct service/protocol/allowlist)
                ┌───────┴──────────────────────────┐
                │ Independent ARI EMS controller    │
                │ - shadow mode first (no writes)   │
                │ - explicit enable/kill switch     │
                │ - strict rate/wear limits         │
                │ - clamps + watchdogs + readback   │
                │ - separate audit DB/credentials   │
                └───────▲──────────────────────────┘
                        │ read-only evidence feeds
     ┌──────────────────┴───────────────────┐
     │ Read-only evidence sources            │
     │ - monitor SQLite / query API          │
     │ - EMS read-only diagnostic snapshots  │
     │ - CHINT passive meter DB (when capture
     │   is authorized; currently synthetic) │
     │ - independent reference (Emonio etc.) │
     └───────────────────────────────────────┘

CHINT DTSU666 meter bus:
  SOFAR inverter (existing sole polling master) ── A/B ── CHINT DTSU666
                                      │
                                      └─ isolated receive-only tap (planned/blocked)
                                         → passive capture → separate meter DB
                                         → offline comparison/shadow evaluation only
```

Design principles:

* **Measurement first / control separate.** Raw words, decoded values,
  calculations and control intents remain distinct layers with provenance.
  Control intent must never be stored as a measured value or substitute for
  missing telemetry. Communication/unsupported/exception/zero distinctions are
  preserved.
* **Single bus owner.** The existing monitor and gateway already enforce local
  ownership and serialized channel access. Any future EMS must use the same
  coordination model; no competing acquisition or second master, no runtime
  interface switching, no automatic failover or polling fallback. Maintenance
  switching requires explicit operator control and a clean ownership handover.
* **Least privilege.** Read-only gateway allowlists remain exact intervals.
  Future write capability requires a separately reviewed protocol/config with
  explicit write allowlists, not a broadened read endpoint. Browser never gets
  write authority.
* **Compatibility.** Preserve `solarman_v5`, local `modbus_rtu`, `remote_rtu`,
  existing catalogue IDs/versions, schema v9 migrations, API contracts, themes
  and independent workers. New EMS research artefacts are additive/separate.

## 3. Read-only diagnostic foundation (implemented)

Phase 2 additionally implements the transport-free `ems/` subsystem: normalized
measurement frames and sign conversions, validation, five deterministic
strategies, centralized operational constraints, I32 simulator, separate
research SQLite persistence, read-only historical replay, shadow-mode runner
consuming persisted cycles, comparative/event reporting, GET-only API and a
hidden-by-default viewer workspace. See [ems.md](ems.md) for exact contracts,
configuration, database schema and practical commands. None of these modules
import transports/acquisition; no physical write method exists.

`registers/sofar_hyd_g3_ems_research.toml` is separate and disabled by default
(`research_only=true`, `enabled_by_default=false`,
`application_write_permission=false`, FC03 only). It captures manufacturer
provenance, firmware applicability and unresolved conflicts for Remote1
(`0x1100–0x110C`, `0x1110`, `0x1112`) and Passive/Remote3 (`0x1180–0x118C`,
plus unresolved 2021-only `0x118D–0x11A9` definitions not requested).

`src/ari_sofar/ems_research.py` + `tools/ems_diagnostic.py`:

* Read only the fixed 18-request plan; fresh capability masks `0x1100/4` and
  `0x1180/4` gate follow-ups by address range; unsupported/absent/invalid
  masks never produce guessed reads.
* Conservative rate limit (0.25 s default, 0.05 s hard minimum), one attempt per
  request, no retries, no polling schema or scheduled job.
* Store raw words before decode in a separate private SQLite database; refuse
  the operational database; preserve `success` zero vs `unsupported_by_mask`
  vs `modbus_exception` vs `communication_error` vs `transport_error` vs
  `malformed_response`; decode failures stay separate.
* Require `--confirm-exclusive-ownership`, acquire local `ServiceOwnership`
  before opening transport/DB, use `_serialized_channel`, and support all
  existing transports through the single registry. `--plan-only` permits
  offline review; tests use simulated responses only.
* Live read-only results on ARI and Labor (2026-12-16) are recorded in
  [passive-mode-registers](research/passive-mode-registers.md). They show
  identical reviewed capability masks/current readbacks; no control actuation
  has been tested.

## 4. Shadow-mode design (no writes)

Before any active EMS command is permitted, a shadow controller should run
against real read-only evidence and record what it *would* do without
transmitting. Inputs are read-only:

1. SOFAR monitor/EMS readback evidence: operating state, mode `0x1110`,
   power-control flags `0x1105`, export/import limits `0x1106/7`,
   reactive/PF `0x1108/9`, timeout/action `0x1184/5`, Passive
   `Gdes/Blo/Bup` `0x1187/1189/118B`, PCC/battery/PV/AC telemetry, BMS/SOC/
   temperature/limits, faults, firmware/protocol/profile.
2. Optional CHINT DTSU666 passive evidence from the separate receive-only meter
   DB **only after** physical capture is authorized and available; compare
   secondary-side values and timestamps without claiming simultaneity or
   qualified primary values.
3. External reference measurement (e.g. existing local Emonio evidence) as an
   independent comparison source, never silently merged.

Shadow controller outputs (to a separate private audit DB, never the inverter):

* timestamped input snapshot references and quality/freshness;
* candidate objective/policy decision and proposed `mode`/`Gdes`/`Blo`/`Bup`
  values with units/signs/word order and clamp reasons;
* predicted vs observed PCC/battery/phase response, saturation/deadband,
  communication latency and missingness;
* safety interlocks that would block a write (stale data, fault, mode
  mismatch, ownership conflict, out-of-range request, write-rate limit,
  unresolved sign/semantic status);
* explicit `shadow_only=true` markers and no command-send capability.

Promotion gates from shadow to active control: deterministic simulated tests;
documented sign/scale/word-order validation; rate/wear budget; watchdog/
fallback behavior verified in simulation/bench; operator review of shadow
decisions over representative conditions; and a separate explicit write
authorization. Shadow mode must never write to the inverter, gateway
allowlist, production config or production DB.

## 5. CHINT passive monitoring and source separation

Existing v0.6.0 CHINT path remains independent:

* `PassiveRtuReceiver`/`ReceiveOnlyTap` expose no transmit operation; replay is
  offline; the web service never starts meter acquisition.
* Separate meter SQLite schema v1 (`sources`, `sessions`, `frames`, `exchanges`,
  `observations`) keeps original bytes/timestamps and labels synthetic vs
  passive evidence. No inverter identity/schema/API contract changes.
* CHINT values are secondary-side; primary candidates require observed ratios
  and remain unvalidated. RMS `S`, `PF`, `N` are calculated from near-time
  U/I pairs and marked `not_calculation_eligible`; `sqrt(P²+Q²)` is diagnostic
  only, never labelled apparent power.
* Physical capture remains blocked by missing galvanically isolated receive-only
  hardware, unknown meter serial parameters/address, unobserved CT/PT ratios,
  unresolved phase mapping/wiring mode and lack of authorization. No second
  master or active scan is permitted. When authorized, capture is bounded
  (e.g. <=10 min or 500 frames) and must not disturb existing inverter polling.

Shadow evaluation may compare CHINT secondary values with inverter-mapped PCC
values only as separate labelled sources with time offsets, missing/stale
coverage, polarity/phase caveats and no ratio correction unless observed and
still unvalidated.

## 6. Future write-path safety architecture (not implemented)

If/when active control is separately approved, the write service must add
defense in depth; none of these may be deferred to UI-only checks:

1. **Separate authority and process.** Dedicated write-capable EMS service and
   configuration, owner-only credentials, explicit enable flag default-off,
   persistent kill switch and separate audit database. Monitor web/API never
   exposes write endpoints. Existing read-only gateway protocol remains
   unchanged; any write gateway protocol/config is a distinct reviewed contract
   with narrow per-register/range write allowlists, authentication/TLS/loopback,
   channel ownership and no broadcast/scan/arbitrary function code.
2. **Explicit ownership and arbitration.** Acquire the same channel ownership
   lock before any write; refuse to run while production monitor or another
   owner is active unless an approved handover paused ownership; no competing
   acquisition processes. Never share one serial port concurrently.
3. **Bounds and interlocks.** Clamp commands to documented ranges, inverter
   rated power, BMS/SOC/temperature/current limits, grid profile/export/import
   limits and per-test limits; reject NaN/out-of-order `Blo > Bup`/unknown enum;
   require fresh valid telemetry and masks; block when faults/ownership/stale
   data/unknown semantics exist. Validate sign/word-order before first write.
4. **Watchdogs and fallback.** Bounded request timeout, no automatic retry
   storms, monotonic rate limiter, change-only writes with EEPROM-wear budget,
   readback verification after each write, and tested fallback to a safe
   inverter mode/standby or previous mode on communication loss or controller
   failure. Timeout/action configuration (`0x1184/0x1185`) is itself a write and
   must be part of the authorized staged plan. Never rely on a cloud service.
5. **Audit and evidence integrity.** Persist raw request/response frames,
   timestamps, values, allowed range, interlock decisions, operator identity,
   service/config/decoder versions and failure outcomes before/after
   side-effects; decode/storage failures are not communication failures; raw
   evidence remains private and never committed.
6. **Testing and staged commissioning.** Simulation and loopback gateway tests
   covering masks, signed I32/word-order, unsupported vs zero vs exceptions,
   communication failures, ownership refusal, zero unintended writes, rate
   limiting and rollback; then isolated/bench inverter tests; then supervised
   low-power short-duration physical test with independent kill switch and
   immediate restore; only then consider production control. Evidence
   checklist is in
   [external-energy-management §5](research/external-energy-management.md#5-evidence-required-before-the-first-controlled-physical-write).

## 7. Staged roadmap

| Stage | Content | Status / gate |
|---|---|---|
| 0 | Read-only research docs, provenance catalogue, fixed FC03 diagnostic tool, synthetic regression tests, live read-only baseline on ARI + Labor | **Completed**; no writes |
| 0b | Read-only EMS core: normalized model/signs, validation, strategies A–E, phase analysis, constraints, simulator, separate research DB, historical replay, shadow runner (disabled default), comparative reporting, GET API and hidden-by-default workspace | **Completed on this branch**; no writes |
| 1 | Operator-authorized periodic read-only monitoring of EMS-relevant readbacks (if needed) and matched observations with independent meters; resolve ARI `0x1060`/EPS/safety-profile hypotheses | Separate authorization; never expand production polling or gateway allowlist without review |
| 2 | CHINT passive physical capture with isolated receive-only tap and offline comparison | Blocked by hardware/serial-parameter/ownership/authorization prerequisites |
| 3 | Offline/online shadow mode using read-only evidence; metrics/decision audit; no command transmission | **Implementation foundation completed (disabled by default)**; future deployment needs operator-approved `--ems-config` shadow activation and representative data |
| 4 | Write-capable EMS prototype on isolated bench/simulated gateway; sign/scale/safety/fallback validation | Separate design/authorization; not part of current read-only gateway/protocol |
| 5 | Supervised low-power controlled physical test with backup, rollback, independent watchdogs and evidence checklist | Requires explicit written operator authorization and all evidence gates |
| 6 | Optional production EMS operation | Only after proven safety, reliability, wear and operational ownership model; monitor remains independent/read-only |

## 7b. Phase 3 live commissioning findings (2026-12-16)

The read-only shadow subsystem was commissioned live on the monitoring host
with both operational installations (private ignored `config.ems.toml`,
`serve --ems-config`, one monitoring acquisition worker per device, one EMS
shadow runner, no gateway/tunnel restart and no allowlist change). Both ARI
(`remote_rtu`) and Labor (`solarman_v5`) contributed valid measurement frames;
five strategies produced hypothetical decisions for both with conservative
500 W research limits and `fixed_battery_power` +100 W; simulations were
explicitly synthetic-only; production acquisition success/latency remained
consistent with the pre-EMS baseline. Full sanitized results are in
[ems-live-commissioning](research/ems-live-commissioning.md).

Key remaining physical-control prerequisites confirmed by live evidence:

1. **Fresh dynamic BMS charge/discharge power limits** are not available in
   the normalized frames (persisted diagnostic current limits A exist but are
   stale; no verified W limit source). A freshness/cadence design and a
   separately authorized reviewed acquisition plan (not a scan) are required.
2. **Fresh fault/warning and operating-state gating**: fault indicators and
   energy storage mode exist in auxiliary research/diagnostic evidence but are
   stale relative to the 5 s electrical freshness bound; persisted diagnostic
   fault words are mapped but stale snapshots must not be treated as confirmed
   fault-free. Per-measurement age policy or authorized higher-cadence reviewed
   acquisition is needed before gating writes.
3. **Aligned DC bus/state timing** is sparse/asynchronous, especially Labor;
   keep timestamps separate and plan optional reviewed acquisition alignment.
4. **Independent PCC sign validation** remains pending; normalized SOFAR PCC
   inversion is protocol/community-consistent and tested but not physically
   validated with a reference instrument.
5. **Labor inverter phase active power** remains capability-mask unsupported;
   use PCC phase powers for phase-aware comparison and do not bypass mask policy.
6. **Verified Passive Mode command semantics** (Gdes tracking/timing/accuracy,
   Blo/Bup window/equal-bound behavior, timeout fallback, volatile vs EEPROM
   write endurance, interaction with BMS/SOC/temp/grid/EPS) remain unverified.
7. A **separate write-capable architecture** is still required before any active
   control: authenticated restricted write protocol/gateway, explicit write
   allowlist, command readback verification, watchdog/timeout fallback,
   change-only write/wear protection, restoration of autonomous mode,
   independent shutdown and supervised low-power bench/field commissioning.

The live shadow subsystem remains read-only and can keep running while these
prerequisites are addressed.

## 8. Failure and security invariants

* Never fabricate values or substitute zero for unavailable/unsupported data;
  preserve raw words and provenance.
* A device/communication failure never stops another device/worker; EMS
  failures never fabricate measurements or bypass safety limits.
* Never commit config, credentials, tokens, private paths/endpoints, databases,
  backups, serial numbers or screenshots; gateway token files remain owner-only
  0600 outside Git; TLS/hostname verification and loopback-only plaintext rules
  remain unchanged.
* Do not copy license-restricted external source; community implementations are
  referenced as corroborating evidence only.
* Preserve historical compatibility wrappers, schema v9 migrations, existing
  test assertions and documentation navigation.
