# Control capability completion, firmware semantics, live Emonio and profiles

Status: 2026-12-21, software/offline development on the branch based on deployed
revision `f205c2dd015f22550459bfde964f108f1e48c5cf`. No physical inverter
experiment, register write, firmware migration, electrical/capacitor change,
inverter setting change, gateway change or production service restart was
performed by this increment. Labor remains strictly read-only and autonomous in
Self-use mode. All new write-adjacent paths are disabled by default and every
physical execution still requires the existing explicit authorization, fresh
preflight, deployed gateway rule, immediate readback verification and exact
ordered restoration path.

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

## 4. Live Emonio measurement integration (disabled by default)

`src/ari_sofar/ems/emonio.py` adds a read-only file feed over the newest
`measurements.csv` produced by the **existing Emonio Viewer recording**. It does
not open a socket, start a Modbus/TCP master, create a competing acquisition
process or write to the Viewer recording; Emonio Viewer remains the sole owner
of the meter connection.

Configuration `[ems.emonio]` is disabled by default (`enabled = false`). When
explicitly enabled with `recordings_dir` or `file_path`, each EMS frame receives
independent normalized channels (`emonio_l1/l2/l3/total_*`, frequency, energy)
with preserved record timestamp, quality, phase mapping, sign convention and
synchronization uncertainty. Emonio values remain separate from SOFAR values
and are never merged into SOFAR PCC measurements. Missing, stale, invalid or
empty recordings remain explicit missing/stale/invalid evidence. In the current
operator topology Emonio is upstream of both the transformer-fed DC branch and
CHINT, so its boundary metadata is preserved and not assumed equal to SOFAR PCC.

## 5. Supervised regulation proposals (disabled by default)

`src/ari_sofar/ems/regulation.py` adds `ems_supervised_regulation_v1` and
`[ems.regulation]` (`enabled = false` by default; modes `proposal_only` or
`simulation_only` only). It evaluates bounded advisory aggregate Passive
Gdes/Blo/Bup proposals with:

* disabled-by-default config; explicit failure when no independent Emonio source
  is available/stale/invalid when required;
* Passive-mode prerequisite (`required_operating_mode = 3`) and frame validation
  blockers;
* optional independent Emonio discrepancy bound (never silently merged);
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
* `tests/test_ems_live_emonio_regulation.py`: disabled-by-default config,
  live file feed available/stale/invalid/missing behavior and read-only source,
  regulation blockers/deadband/step/rate/deadband behavior, ShadowRunner
  integration and persisted frame metadata.

Existing control/EMS/command/browser contracts were preserved; the full
regression suite is run before publication/deployment as requested.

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
* Emonio integration intentionally depends on the existing Viewer recording
  file being written; it performs no direct Emonio Modbus polling. The Emonio
  measurement boundary (upstream of transformer branch and CHINT) is preserved,
  not equated to SOFAR PCC.
* V112/V120 static firmware findings are code/interpretation evidence; causal
  effects on observed energy-balance residuals and control loops remain
  unproven and require future authorized measurement/external experiments.


## 9. Viewer integration, live Emonio Viewer API and exact blockers (2026-12-21 integration)

The worktree capability work was integrated into `research/external-energy-
management` and extended so the functionality is directly usable in the
existing Viewer without adding physical command authority.

### 9.1 Live independent Emonio measurements

* **Preferred live source:** `[ems.emonio] viewer_url` + explicit `device_id`
  points at the already-running local ARI Emonio Viewer
  (`http://127.0.0.1:8787`, loopback only, no URL credentials/path/query).
  `EmonioViewerApiSource` (`src/ari_sofar/emonio_live.py`) performs bounded
  HTTP GETs only to `/api/v1/devices`, `/api/v1/devices/{device_id}` and
  `/api/v1/diagnostics/{device_id}`. It never opens a Modbus/TCP connection,
  starts a poller, starts/stops Viewer recording, or sends any command.
* **Fallback source:** the existing read-only `measurements.csv` file tail
  remains supported for offline or recorded Viewer data. The source is disabled
  by default in `config.ems.example.toml`.
* **Freshness and validity:** metadata preserves Viewer state/acquisition state,
  sample quality (`VALID`/`DEGRADED`/invalid), cycle ID, start/finish UTC,
  Viewer-reported sample age, computed age vs max age, warnings, register map
  identity and error reason. Stale/offline/invalid/unavailable states are
  explicit and never labeled fresh; invalid quality yields no usable channels.
* **Phase alignment and provenance:** every phase channel records Viewer block
  `phase_a/b/c/total` → mapped phase `L1/L2/L3/TOTAL` (configurable mapping,
  default A→L1, B→L2, C→L3), source field, cycle timestamps, quality and sign
  convention. Viewer-derived phase sums/deltas are preserved separately and
  never substituted for the meter-reported TOTAL. The present topology
  (Emonio upstream of the transformer branch and CHINT) is preserved in
  boundary metadata; values are never merged into SOFAR PCC.
* **API:** `GET /api/v1/emonio/live` returns the read-only contract
  `emonio_live_viewer_feed_v1` with status, metadata, channels, phase alignment
  and provenance. It works independently of the EMS shadow runner/recording
  state.
* **Viewer UI:** a compact collapsible `Independent Emonio P3` strip below the AC
  workspace shows SOFAR PCC active power and independent Emonio
  P/Q/U/I/PF side by side per phase and TOTAL, with a live freshness badge,
  phase alignment and source note. `Details / provenance` opens a drawer with
  full channel table, freshness/age, cycle/quality, Viewer/transport/firmware,
  register map, phase alignment, sign conventions, synchronization uncertainty,
  Viewer-derived arithmetic, channel provenance and boundary notes. It polls
  the local service endpoint every 2 s when the page is visible.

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
blocked; Labor remains read-only.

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
  control-proposal body for the existing authorized workflow, Emonio
  supervision state and stored-frame evidence. Inspection-only; there is no
  execute/apply control, and physical execution remains exclusively through
  the existing interactive control workflow.

## 10. Guarded proposal transfer, Emonio live history and response-chart integration (2026-12-21, based on deployed `fb733f3`)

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
* Read-only evaluation keeps independent Emonio freshness/discrepancy,
  Passive-mode prerequisite, configured battery bounds, active fault/warning and
  BMS protection blockers. Advisory Gdes/Blo/Bup values are clamped to the
  intersection of configured EMS limits and the existing reviewed control
  bounds (`Gdes -500..400 W`, `Blo -200..400 W`, `Bup 0..400 W`) so an
  eligible proposal can pass existing propose validation.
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

### 10.2 Bounded live Emonio history and Electrical Response charts

* `EmonioLiveHistory` (`src/ari_sofar/emonio_live.py`) keeps a bounded
  in-memory history (1,800 samples) of fresh available independent Emonio
  Viewer samples. Only fresh, valid/derived samples are appended; duplicate
  timestamp/cycle pairs are ignored. Stale, offline, invalid or connection-loss
  updates replace status metadata without appending, repeating or fabricating
  points. Timestamps, signs, units, quality and provenance are retained
  unchanged.
* `GET /api/v1/emonio/history` returns `emonio_live_history_v1` with bounded
  start/end (maximum 2 h), optional normalized `emonio_*` channel filter (up to
  60) and per-channel series points plus source metadata/provenance. A fresh
  sample is also recorded by `GET /api/v1/emonio/live`; when enabled, a runtime
  background sampler polls the configured read-only source every 2 s.
* The Inverter Control `Electrical response` chart adds `Emonio P3
  (independent)` as a selectable source for P/Q/U/I/S/PF phases alongside SOFAR
  channels in the same synchronized UTC plots. Emonio series are never marked
  estimated and do not receive SOFAR sign/boundary reinterpretation; sample
  inspection shows independent-source classification, Viewer source,
  measurement location, boundary note, point provenance and Viewer request
  provenance/diagnostics. Stale/disabled/unavailable Emonio source states
  surface an explicit chart warning.
* Requested apply/restore events are rendered as distinct `requested` markers
  and never as verified parameter changes; verified readback changes, refused,
  failed, uncertain and unverified outcomes keep their existing distinct
  markers. Existing default channels and saved preferences remain unchanged.

### 10.3 Verification coverage

* `tests/test_supervision_integration.py` covers live Emonio history
  dedupe/window/API validation, persistent service rate-limit/history/no auto
  execution, stale/invalid/connection-loss blockers, advisory/profile transfer
  success and refusal, blocked candidate preservation (PCC bias, feed-in modes
  2/3, extended Passive, watchdog), rejected apply, zero-transmission
  restoration and interrupted sessions.
* `tests/test_control_response_browser.py` verifies simultaneous SOFAR/Emonio
  chart series, independent provenance inspection, stale-source warning and
  requested command markers; `tests/test_capability_completion_browser.py`
  exercises profile/advisory transfer buttons, refusal without a session and
  proposal-only transfer into an active session without writes.
