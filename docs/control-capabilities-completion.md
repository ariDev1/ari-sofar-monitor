# Control capability completion, firmware semantics, profiles and independent advisory

Status: 2026-12-21, software/offline development on the branch based on deployed
revision `f205c2dd015f22550459bfde964f108f1e48c5cf`. No physical inverter
experiment, register write, firmware migration, electrical/capacitor change,
inverter setting change, gateway change or production service restart was
performed by this increment. The subsequent 2026-12-21 equal-access correction
removes the former Labor read-only installation restriction: both ARI
(`V120005`/`01.36`) and Labor (`V112351`/`01.08`) now use independent explicit
per-device control enablement/commissioned command lists, firmware-specific
command profiles and device-bound remote-RTU gateway rules/authorizations. No
physical command was transmitted during that implementation/deployment, and
no ARI physical commissioning evidence is copied to Labor. Every physical
execution still requires explicit authorization, fresh preflight, deployed
gateway rule, immediate readback verification and exact ordered restoration.

## 1. Exhaustive control function audit

`src/ari_sofar/control/inventory.py` defines `control_function_inventory_v1`
and exposes it through:

* `GET /api/v1/control/inventory/{device_id}`
* `GET /api/v1/ems/devices/{device_id}/control-inventory`
* the `control_function_inventory` field of the existing control state payload.

Every reviewed function is listed with registers, command/function identity,
manufacturer evidence, software implementation status, commissioned devices and
modes, static physical-execution status and exact blockers. The audit covers:

| Function | Software | Commissioned evidence | Current physical status |
|---|---|---|---|
| Self-use / Passive `0x1110/1 {0,3}` | Implemented | ARI `0↔3` verified/restored | Available only through existing authorized control workflow |
| Passive Gdes/Blo/Bup `0x1187/6` | Implemented | ARI six-word apply/readback/ordered restore | Available only in verified Passive with authorization |
| Reactive Q / PF / output limit / input limit in `0x1105/5` | Implemented | ARI Self-use Q/PF/output/input verified/restored | Available only in verified Self-use with authorization |
| Feed-in limitation `0x1023/2` | Implemented | ARI Self-use mode 1 / 100 W verified/restored | Available with explicit `feed_in_limit` opt-in; modes 2/3 blocked |
| Remote on/off `0x1104/1 {0,1}` | Implemented | ARI Self-use `1→0→1` verified/restored | Available with explicit `remote_on_off` opt-in; never isolation |
| Extended Passive `0x1187/10` | Codec/gateway/review/restore implemented | None | **Blocked** — sign/scope/grouping unresolved, rule not offered |
| Unbalanced Support `0x1038/1` | Implemented | One ARI write rejected exception `0x04`, unchanged | **Blocked** — cause unresolved, no blind retry |
| Passive watchdog `0x1184/2` | Read-only/preflight only | None | **Blocked** — action-1 conflict/cadence unverified |
| Ramp/response `0x110A/0x110B` | Read-only/out of scope | None | **Blocked** — unit/grouping conflict, no fresh rows |
| PCC Power Bias `0x1069/1` | Read-only interpretation | None | **Blocked read-only calibration** — mask unsupported, must not falsify PCC |
| PCC Purchase Control `0x106A/0x106B` | Read-only interpretation | None | **Blocked** — mask unsupported and `0x106B` LCD/raw conflict |
| PCC Meter Control/source `0x1060`, CT `0x1062` | Read-only interpretation | Read-verified | **Blocked** — no proven selector/watch procedure |
| Peak Shaving `0x1110=4`, `0x1130–0x1135` | Read-only inventory | None | **Blocked** — parameters/conflicts/mask |
| Time-of-use / Timed `0x1110=1/2`, `0x1111`, `0x1113–0x112F` | Read-only diagnostics/display | None | **Blocked** — rule/selector semantics unverified |
| SVG `0x110C/1` | None | None | **Blocked** — mask unsupported |
| Per-phase active/reactive setpoint | None | None | **Unavailable** — no verified manufacturer API |
| Self-use ΔP deadband | Informational | None | Not configurable/no register |

The existing control APIs and UI remain unchanged in their authorization,
preflight, readback, audit and restoration behavior.

## 2. V120005 / V112351 firmware findings integration

`src/ari_sofar/control/firmware_semantics.py` encodes the static read-only
findings from `docs/research/ari-labor-internal-power-regulation-dc-bus.md`
(§9.9–§9.13) as interpretation and validity metadata. It never changes stored
values, signs or write authority.

* **Register interpretation:**
  * `0x1060`: V120005 is a persisted boolean `PCC Meter Control` field
    (readback only 0/1; default repair 1; no ARM consumer found in meter
    communication or active-power feedback). V112351 never populates the word;
    raw zero is a cleared response **placeholder**, not “meter disabled” or a
    configured mode 0. A DM/DS consumer remains unproven.
  * `0x06C5` balance current is copied from a DS telemetry word; raw zero in
    observations does not prove physical zero balancing current.
  * `0x06CF` LLC voltage and `0x06D0` buck/boost current are unpopulated zero
    fields in both builds (not measured 0 V/0 A).
  * `0x1069` PCC bias, `0x106A` purchase enable and `0x106B` purchase limit are
    populated by both ARM builders and consumed internally, but the capability
    mask declares them unsupported; `0x106B` raw zero conflicts with the ARI
    LCD 3.0 kW value.
  * `0x1023` feed-in modes 2/3 conflict across protocol revisions; only common
    modes 0/1 are offered. `0x1024` scaling is identical only over the reviewed
    non-negative 100 W range.
  * `0x118D`/`0x118F` allowed feed-in/import labels conflict with 2021
    `Gdzup`/`Gdzlo` upper/lower-bound usage.
* **Measurement validity:** V112351 applies `absf32` to the window-averaged
  internal second active-power acquisition `P2_i` before scaling, whereas
  V120005 preserves its sign. This is **not** the P1 inverter telemetry
  (`inverter_active_power_total`/phase P), which remains signed on both builds.
  `P2_i` is not exposed as a Modbus measurement and must not be reconstructed
  from PCC phase words. V120005 CAN-A repair terms enter its corrected-power
  equations; V112351 differs, but no verified direct static path to battery
  DC/DC charging or DC-bus command was found. PCC telemetry derives from DS
  `page0x45A` via `0x0488/0x0493/0x049E/0x04A9`; its upstream origin is not
  proven CHINT on either build. Firmware findings are attached as
  `frame.metadata["firmware_semantics"]`, capabilities metadata and measurement
  provenance in the EMS production adapter.
* **Control applicability:** `control_capabilities` and control state now carry
  `firmware_semantics`, `firmware_control_applicability` and per-command/
  per-function `firmware_notes`, while existing commissioning/mode/authorization
  gates remain authoritative. Static findings establish code differences, not
  runtime causality or new physical write permission.

## 3. Resolution of the five outstanding questions

`control_function_inventory()` returns a `question_resolutions` block:

| Question | Resolution in software |
|---|---|
| PCC Power Bias `0x1069` | Firmware-aware read-only calibration interpretation; physical execution remains blocked and must never falsify PCC measurements/limits. |
| PCC Purchase Control `0x106A/0x106B` | Read-only evidence/interpretation only; blocked by mask unsupported and unresolved `0x106B` readback conflict/effective limit. |
| Feed-in regulation `0x1023/2` | Modes 0/1 atomic implementation remains explicit opt-in and commissioned on ARI Self-use; mode 2/3 readback interpretations are exposed with conflict status and remain physically blocked. |
| Extended Passive `0x1187/10` | Ten-word codec/gateway rule validation/restoration implementation retained behind a separate scope; withheld/blocked by unresolved sign/scope and grouping-order questions and undeployed/not-offered gateway rule. |
| Unbalanced Support `0x1038` | Implementation retained with explicit `0x04` rejection/refusal cause recorded; remains blocked with no automatic retry until new evidence and separate authorization. |

## 4. Independent measurement boundary (offline only; no live Emonio integration)

SOFAR Monitor has no live Emonio Viewer/device dependency, localhost HTTP
client, Emonio configuration table or background Emonio acquisition task. The
live Emonio Viewer API/CSV source, runtime history buffer, API endpoints,
dashboard panel/drawer and chart channels were removed in the correction.

The pre-existing offline `EmonioRecordedAdapter` in `src/ari_sofar/ems/adapter.py`
remains a prepared recorded-data boundary accepting supplied normalized
measurements and metadata without any socket, Viewer API, configuration table or
background process. Existing generic CHINT passive-meter interfaces and offline
research capabilities remain unchanged.

## 5. Supervised regulation proposals (disabled by default)

`src/ari_sofar/ems/regulation.py` adds `ems_supervised_regulation_v1` and
`[ems.regulation]` (`enabled = false` by default; modes `proposal_only` or
`simulation_only` only). It evaluates bounded advisory aggregate Passive
Gdes/Blo/Bup proposals with:

* disabled-by-default config using only independent SOFAR production evidence;
  no external Emonio/Viewer source or prerequisite is required or contacted;
* Passive-mode prerequisite (`required_operating_mode = 3`), frame validation,
  active fault/warning and BMS protection blockers;
* configured battery bounds clamped to the reviewed existing control bounds;
* deadband and per-update max-step/rate limiting using configured research
  limits, Blo/Bup within limits, aggregate-only (never per-phase);
* mandatory existing control authorization path marker and
  `physical_transmission=false` / `physical_write_capability=false`.

When ready, the result includes an advisory `control_proposal_body` suitable
for the existing authorized interactive control propose/review/apply/readback/
restore workflow, but EMS itself never sends a command. Unsupported or blocked
conditions return explicit blocker codes and no proposal. The research frame
stores the evaluation under `metadata["supervised_regulation"]`.

## 6. Reproducible configuration profiles

`src/ari_sofar/control/profiles.py` implements
`control_configuration_profile_v1`:

* `POST /api/v1/control/profiles` captures observed/verified settings from the
  existing control state (optionally active-session `current_verified` values)
  with raw words, timestamps, semantic status, device/firmware identity and
  firmware-semantics profile; stores owner-only JSON with `integrity_sha256`.
* `GET /api/v1/control/profiles` and `GET /api/v1/control/profiles/{name}` list
  and load profiles.
* `POST /api/v1/control/profiles/compare` compares two profiles or a profile
  against current device state, field-by-field with identity/firmware warnings.
* `POST /api/v1/control/profiles/{name}/reproduce` returns an advisory ordered
  plan mapping differences to existing exact scopes/encoded words (mode,
  six-word schedule, feed-in, remote-power block, remote on/off). Unresolved,
  uncommissioned or read-only changes remain explicitly blocked.

No profile operation transmits a write or creates an authorization file.
Reproduction steps still pass through the existing authorization/preflight/
gateway/readback/restoration gates.

## 7. Offline validation

Added focused tests:

* `tests/test_firmware_semantics.py`: V120/V112 register interpretation,
  placeholder/unpopulated distinctions, feed-in conflict semantics, measurement
  validity attachment without changing values, capability/inventory firmware
  notes and blocked unresolved functions.
* `tests/test_control_profiles.py`: profile build/save/load/integrity/list,
  compare, reproduction plan encoding and blockers, API routes, and virtual
  Modbus serial bench apply/readback/exact restore using plan words.
* `tests/test_ems_supervised_regulation.py`: disabled-by-default config,
  independent regulation blockers/deadband/step/rate behavior, ShadowRunner
  integration and persisted frame metadata without any Emonio source.
* `tests/test_emonio_independence.py`: absence of live Emonio modules,
  endpoints, configuration, runtime history/tasks and UI/chart integration,
  while preserving the generic CHINT meter API and offline recorded adapter.

Existing control/EMS/command/browser contracts were preserved; affected
control/EMS/browser checks validate changes, while the full regression suite is
reserved for [testing-workflow](testing-workflow.md) triggers (release, `main`
integration, major architectural or broad uncertain changes, explicit operator
request).

## 8. Remaining limitations and deliberate blocks

* Physical execution of every new profile/reproduction or regulation proposal
  still requires the existing explicit short-lived authorization, deployed
  gateway rule, fresh electrical/fault/BMS/mask preflight, immediate readback
  and exact restoration; no new physical write path was added.
* `0x118D/0x118F` extended Passive sign/scope and ten-word FC16 grouping/order
  remain unverified; the extended scope stays blocked/withheld.
* `0x1038` Unbalanced Support exception `0x04` cause is unresolved; no retry is
  authorized. `0x1069/0x106A/0x106B` remain read-only/blocked;
  `0x110A/0x110B`, watchdog, TOU/timed/Peak Shaving and SVG remain blocked.
* Live Emonio integration is intentionally absent. SOFAR operates without any
  Emonio device, Viewer service or configuration; the pre-existing offline
  `EmonioRecordedAdapter` remains only as a recorded-data architecture boundary.
* V112/V120 static firmware findings are code/interpretation evidence; causal
  effects on observed energy-balance residuals and control loops remain
  unproven and require future authorized measurement/external experiments.


## 9. Viewer integration, capability audit and exact blockers (2026-12-21 integration)

The worktree capability work was integrated into `research/external-energy-
management` and extended so the functionality is directly usable in the
existing Viewer without adding physical command authority.

### 9.1 Standalone SOFAR dashboard (no live Emonio panel)

The recent live Emonio Viewer/device integration was removed completely: the
`Independent Emonio P3` strip and provenance drawer are gone, the dashboard
restores the compact SOFAR AC → DC → internal layout, and the SOFAR browser
makes no `/api/v1/emonio/*` or Viewer localhost requests. SOFAR Monitor assumes
no Emonio device or external Viewer. The pre-existing offline `EmonioRecordedAdapter`
architecture boundary and generic CHINT passive-meter interfaces remain.

### 9.2 Control capability maturity audit in the Viewer

The Inverter Control panel's Details popover opens a compact `Capabilities, profiles & EMS advisory` drawer containing `Control capability maturity` with:
counts and filters for commissioned/available, implemented but blocked/
uncommissioned, firmware-restricted/findings and unavailable/not implemented
functions; a table showing function/registers, classification badges,
commissioning and device capability status, exact outstanding blocker text and
code list, firmware notes and manufacturer support. The inventory now includes
`exact_outstanding_blocker` for every reviewed function. The peak-shaving entry
correctly notes that ARI read-only thresholds were acquired while mode 4/write
trigger semantics remain unavailable. The audit remains read-only and never
grants physical write authority.

Manufacturer-supported capabilities with unresolved applicability are not
implemented as physical writes: passive watchdog (`0x1184/2` action-1 conflict,
reset cadence, stored 0/0 policy), ramp/response (`0x110A` unit conflict,
`0x110B` interaction/fresh readback), PCC bias/purchase (`0x1069`/`0x106A`/
`0x106B` mask unsupported, `0x106B` LCD/raw conflict, calibration risk),
Peak Shaving/TOU/timed (rule/push/mode semantics, mask-unsupported fields), SVG
(mask unsupported/V1.22-only), per-phase setpoints (no verified register API),
and Self-use deadband (no register). Their exact blockers are surfaced in the
Viewer; the already-commissioned ARI paths (mode, six-word Passive schedule,
Q/PF/output/input, feed-in modes 0/1, remote on/off) remain gated by the
existing authorization/preflight/gateway/readback/restoration workflow.
Extended Passive and Unbalanced Support remain implemented but physically
blocked. Operator commissioning is independently configurable for every
inverter including Labor; ARI physical evidence is not inherited.

### 9.3 Configuration profiles and EMS advisory inspection

* The same drawer includes `Configuration profiles`: save the current
  observed/verified snapshot (optionally active-session verified values),
  inspect all fields with raw words/timestamps/semantics, compare saved
  profiles or a profile against current state, and prepare an advisory
  reproduction plan listing ordered encoded-word steps, required scopes and
  explicitly blocked changes. Unresolved watchdog/ramp/PCC/mode fields carry
  exact blocked reasons. No profile action transmits or authorizes a write.
* The same drawer includes `EMS advisory proposals`: the read-only
  `GET /api/v1/ems/devices/{device_id}/supervised-regulation` performs an
  on-demand read-only evaluation when regulation is enabled (no storage/write)
  or reports disabled status; the Viewer shows status, exact blockers,
  regulation config, advisory Gdes/Blo/Bup proposal when ready, prepared
  control-proposal body for the existing authorized workflow and stored-frame
  evidence. Inspection-only; there is no
  execute/apply control, and physical execution remains exclusively through
  the existing interactive control workflow.

## 10. Guarded proposal transfer, independent supervision and response-chart markers (2026-12-21, based on deployed `fb733f3`)

This increment builds on the deployed capability-completion revision without
adding any physical command path. Every unresolved candidate restriction is
preserved: PCC Power Bias `0x1069`, feed-in modes 2/3 on `0x1023/2`, extended
Passive `0x118D`/`0x118F`, and watchdog `0x1184`/`0x1185` remain read-only or
blocked in the inventory, control state, profile reproduction/transfer and
prepared command review. No new physical command, broadcast, write or
automatic execution was authorized.

### 10.1 Persistent advisory supervision and guarded transfer

* `SupervisedRegulationService` (`src/ari_sofar/ems/supervisor.py`) is created
  once per runtime so evaluation sequence, bounded history (240),
  proposal-engine rate limiting and transfer audit (64) persist across Viewer
  requests and background evaluations. The background evaluation loop uses
  `[ems.regulation].evaluation_interval_s` (validated `0.5..60`, default `2`).
* Read-only evaluation uses only independent SOFAR measurements and keeps the
  Passive-mode prerequisite, configured battery bounds, active fault/warning
  and BMS protection blockers. Advisory Gdes/Blo/Bup values are clamped to the
  intersection of configured EMS limits and the existing reviewed control
  bounds (`Gdes -500..400 W`, `Blo -200..400 W`, `Bup 0..400 W`) so an
  eligible proposal can pass existing propose validation. No Emonio Viewer,
  device or external source is required or contacted.
* `POST /api/v1/ems/devices/{device_id}/supervised-regulation/transfer` accepts
  an empty JSON object only. It transfers an eligible `proposal_ready`
  proposal with `change_requested=true` into the existing guarded control
  session's proposed values via the existing `propose` step. It never reviews,
  applies, restores or transmits; no active session or validation refusal
  returns 409 with explicit blockers. `closed_loop` metadata always reports
  `automatic_physical_execution=false`, `requires_operator_transfer=true` and
  `requires_existing_control_authorization=true`.
* `POST /api/v1/control/profiles/{profile_name}/reproduce/transfer?device_id=...`
  maps only eligible profile reproduction differences into existing guarded
  propose keys/raw words. Any identity mismatch, blocked change or empty
  difference returns 409 `profile_not_transferable`; the transfer remains
  proposal-only and requires explicit review/apply/restore.
* Viewer `Details` popover drawer adds profile and advisory transfer buttons
  with explicit refusal/transfer status. After a successful transfer the
  existing Inverter Control panel is notified to refresh its proposal state;
  no review or apply button is triggered automatically.

### 10.2 Response-chart requested markers (no Emonio chart source)

The live Emonio history buffer, `/api/v1/emonio/history` endpoint, runtime
background sampler and `Emonio P3 (independent)` chart source/fields/controls
were removed. The Electrical Response chart retains its previous SOFAR sources
and defaults. Requested apply/restore events are rendered as distinct
`requested` markers and never as verified parameter changes; verified readback
changes, refused, failed, uncertain and unverified outcomes keep their existing
distinct markers.

### 10.3 Verification coverage

* `tests/test_supervision_integration.py` covers independent persistent
  service rate-limit/history/no auto execution, advisory/profile transfer
  success and refusal, blocked candidate preservation (PCC bias, feed-in modes
  2/3, extended Passive, watchdog), rejected apply, zero-transmission
  restoration and interrupted sessions without any Emonio dependency.
* `tests/test_control_response_browser.py` verifies requested command markers;
  `tests/test_capability_completion_browser.py` exercises profile/advisory
  transfer buttons, refusal without a session, proposal-only transfer into an
  active session without writes, and the absence of the Emonio panel, drawer,
  chart source and HTTP requests with the compact SOFAR layout restored.
