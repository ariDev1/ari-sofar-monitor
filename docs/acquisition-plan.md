# Prioritized, bounded acquisition plan (v0.4.2)

Everything below is read-only (FC03 only). Priority 1, the reviewed portions of
priority 2, and priority 3/3b were **executed on 2026-12-12** with
operator-authorized, exclusive logger ownership; results are in
[battery and BMS coverage](battery-bms-coverage.md).
Later priorities remain proposed. No register write, selector write,
schedule/page selector, reset-on-read register or unrestricted scan is proposed
or was performed.

## Rules that apply to every step

1. Reuse the existing per-device worker and serial channel. Never open a second
   connection or run a concurrent tool against the same logger.
2. Continuous electrical acquisition (`0x0480/62`, `0x0584/6`, `0x0604/6`) keeps
   absolute priority. One optional request may run after a **completed**
   electrical cycle, only when the cycle has enough slack.
3. Original words are persisted before decoding. A decode or storage failure is
   not a communication failure.
4. Capability masks are acquired first; a definition is requested only when its
   address is mask-supported for that device.
5. Every request records device, catalogue/decoder identity, start/response
   time, latency, outcome and raw words. Deferrals and mask skips are recorded
   as "not requested".
6. `unsupported_by_mask`, `mask_not_acquired` and `deferred_*` are not device
   answers and never become measurements.
7. Interpretations stay per device; equal addresses are not assumed equal
   across 1.08 and 1.36.

## Priority 0 — no new physical requests

* Keep collecting the existing electrical blocks. The AC request already
  contains every Q/PF/S address in the request; no additional Q/PF address is
  documented for these models, so there is nothing to add or scan.
* Keep the private per-register analysis
  (`scripts/analyze_ac_evidence.py`) available for re-running on demand.

## Priority 1 — BMS mask — **executed**

| Item | Value |
|---|---|
| Address | `0x9000` |
| Count | 4 (U64 mask) |
| Protocol | Modbus function code 03 |
| Document | SOFAR Modbus Protocol – General (2021), page 28, "BMS system mask" |
| Result | Success on both devices; identical mask `0x000000010FFFFFFF` |
| What it does **not** prove | Installed modules, capacity or semantic validity of downstream words |

## Priority 2 — BMS and battery metadata — **executed**

One request per completed electrical cycle, mask-gated. All reviewed items
succeeded on both devices; `0x066A` was mask-declared unsupported and not
requested.

| Parameter | Address | Count | Document | Result |
|---|---|---|---|---|
| Manufacturer words | `0x9007` | 4 | 2021 PDF p. 28 | `BTS 5K` on both (trailing NUL padding) |
| BMS version | `0x900B` | 1 | 2021 PDF p. 28 | raw 10033 / 10012; encoding unresolved |
| Cell type | `0x900C` | 1 | 2021 PDF p. 28 | raw 0 / 0; code table unresolved |
| Pack layout | `0x900D` | 1 | 2021 PDF p. 28 | `0x0201` on both |
| BMS alarms | `0x9016` | 2 | 2021 PDF p. 28 | device_1 bit 28 set, device_2 zero; meanings unresolved |
| Battery block mask / cycle count | `0x0600` ×4 / `0x060A` | 4 / 1 | V1.22/HA-Solarman | mask success; cycles 0 / 64 |
| Battery totals mask / totals | `0x0640` ×4, `0x0667–0x0669` | 4 / 3 | sofar-modbus battery.py | success; SOC/SOH agree with live block |

Alias note: `0x900D` high byte is the parallel-group count and the low byte the
packs per group. It is not relabelled as a total module count without the
documented derivation.

## Priority 3 — internal mask and rated power — **executed**

`0x06C0` was read on both devices. Both masks declare `0x06ED` unsupported, so
**no rated-power request was made** on either device. Rated AC power therefore
stays unavailable from the device, even though the model nameplate is known
externally.

## Priority 3b — BTS pack block and battery configuration — **executed in v0.4.1**

Read-only, **no selector write**, with operator authorization:

| Step | Address | Count | Document | Result |
|---|---|---|---|---|
| 3b-i | `0x9022` | 1 | sofar-modbus device.py online groups | `0x0003` on both; mask bit declared clear (reviewed exception) |
| 3b-ii | `0x9040` | 4 | 2021 PDF p. 29 | `0x03FFFFFFFFFFFFFF` on both |
| 3b-iii | `0x9044` | 1 before/after | sofar-modbus battery_pack.py | `0x0000` before and after on both |
| 3b-iv | `0x9072` / `0x9073` | 1 / 1 | sofar-modbus | ARI 51.5 / 103.8 Ah; Labor 253.3 / 107.9 Ah (unresolved) |
| 3b-v | `0x9074` | 1 | sofar-modbus | 0 / 64; matches `0x060A` |
| 3b-vi | `0x1048–0x1052` | 1 each | V1.22 battery configuration; sofar-modbus settings.py | configuration profile read; 200 Ah/450 V contradicts the installation and is not used for energy |
| 3b-vii | `0x0696` / `0x069A` | 2 / 2 | V1.22 / HA-Solarman lifetime counters | 3.0 / 0.6 kWh and 1326.2 / 360.8 kWh |

These identify one served pack, not all packs. Per-pack cell data still
requires the `0x9020` selector write and remains excluded. The pack block is
multiplexed: only the currently served pack is visible, and values are not
combined when the served identifier changes.

## Priority 3c — PCC source configuration — **executed in v0.4.2**

| Step | Address | Count | Document | Result |
|---|---|---|---|---|
| 3c-i | `0x1060` | 1 | V1.22 row 560 PCCSampleMode | ARI `1` (power meter selected); Labor `0` is an unpopulated response word on `V112351` and does **not** establish meter disabled/unselected. Mask bit clear (reviewed exception). |
| 3c-ii | `0x1062` | 1 | V1.22 row 562 CT_rate | `40` on both; mask-supported |

The operator confirms both installations use identical CHINT DTSU666 meters;
Labor’s unpopulated `0x1060` response does not imply meter absence or disabled
PCC metering. No meter identity/status register exists in the inspected
protocols, and no documented inverter/logger forwarding of meter-register
requests was found. The separate CHINT catalogue is documentation only;
meter-side access is reserved for v0.4.3 after separate review. `0x1062` is a
configuration value, not proof that a meter is communicating.

## Priority 4 — not proposed

* `0x1060` PCC sample source: masked unsupported on both devices. No request.
* `0x9020` or any pack selector: requires a write. **Excluded.**
* `0x1044` and any other battery selector: requires a write. **Excluded.**
* `0x1111` and other schedule/page selectors: excluded.
* Any undocumented, reset-on-read or scan-style block read: excluded.
* A cloud/SOLARMAN API: not required and not proposed.
* Any Q/PF address outside `0x0480/62`: none documented; do not scan.

## Priority 5 — independent electrical validation

Follow [the Emonio validation procedure](emonia-validation.md). It needs no new
register request: it compares already stored cycles with the independent
instrument and records disagreements as observations.

## Expected information gain

| Step | New information | Not established |
|---|---|---|
| 1 | Whether the BMS mask region is exposed on each firmware | Presence, model, capacity |
| 2 | Manufacturer string, BMS version, cell type, pack layout, alarm words (if supported) | Nominal/usable kWh, cycle count, cell-level data |
| 3 | device_2 rated AC power | Any battery property |
| 5 | Sign, scale and phase-assignment evidence for total Q and P | Per-phase Q/PF, because the devices do not expose them |

No step in this plan can produce per-phase Q or PF from the inverters: those
registers return `0x0000` and are mask-declared unsupported on both devices.


## v0.4.3b1 operating-state and internal DC bus follow-up

The bounded state-transition run reused the existing v03 catalogue, which alone
adds one `0x0404/1` request after the three electrical blocks. See
[operating-state acquisition](operating-state-acquisition.md) for the root
cause of the low historical state coverage, the cadence evaluation and the
proposed bounded acceptance procedure. The existing `0x06CC` internal DC-bus
definition and its stored evidence are reviewed in
[internal DC bus research](internal-dc-bus-research.md); neither register is
activated for production acquisition here.


## v0.4.3b3 adaptive optional-measurement scheduling

A per-device scheduler now decides whether a reviewed optional measurement
(operating state first) is due after the essential AC/PV/battery sequence, using
monotonic deadlines and a conservative latency estimate. See
[adaptive acquisition scheduling](adaptive-acquisition-scheduling.md). The
internal DC bus remains inactive, and no arbitrary-register mechanism exists.


## v0.5.0 internal DC bus integration

`sofar_hyd_g3_v05/0.5.0` adds only the reviewed `0x06CC/1` U16 ×0.1 V
definition to the base catalogue. The adaptive scheduler can acquire it after
the essential electrical and operating-state sequence only when
`dc_bus_policy = "adaptive"` (default five-second `dc_bus_interval_s`) and the cached `0x06C0/4` mask bit 12 is set. The
policy is disabled by default and no bus request is included in the current
operational configuration; historical v0.5.0 acceptance is available from the
`v0.5.0` Git tag.

## PCU selected-module telemetry

The local acquisition owner includes three optional slow FC03 blocks for the
manufacturer-documented selected PCU module:

| Block | Address/count | Decode |
|---|---|---|
| `pcu_selector` | `0x6044/1` | Selected module readback only; never written |
| `pcu_state_temperature` | `0x6020/3` | State enum `U16`; internal temperature `U16 ×1 °C`; radiator 1 `S16 ×1 °C` |
| `pcu_electrical` | `0x602C/4` | HV voltage `U16 ×0.1 V`; LV voltage `U16 ×0.1 V`; LV current `S16 ×0.1 A`; LV power `S16 ×0.01 kW` (stored as W, 10 W/LSB) |

They use `pcu_interval_s` (default 30 s), run only in optional cycle slack
after the essential 1 s plan, and never add a second poller, service or
persistence store. Each PCU group reads selector before
(`0x6044/1 -> 0x6020/3 -> 0x602C/4`) and selector again after; the
`pcu_selector` block preserves the before/after raw words in
`selector_check` and records whether they match. The group requires all four
reads to fit in cycle slack and is deferred otherwise. The RAM-first runtime
decodes the blocks from snapshots and derives module-scoped
`integrated_pcu_<module>_lv_charge_wh`,
`integrated_pcu_<module>_lv_discharge_wh` and
`integrated_pcu_<module>_lv_net_wh` from the selected module's low-side power
with the existing gap-safe integrator and compact summaries (only observed
modules are activated; selected-module integration keeps its existing bounded
gap; automatic dual-mode integration uses the reviewed 90 s default described
below and never bridges failed/stale/missing PCU samples). The Viewer shows a
collapsible **Battery PCU** panel below DC input in the left column while
preserving the existing **Battery** panel and a read-only **Battery Energy
Balance** panel beneath it in the right column. The PCU panel identifies
selected-module scope, computes the PCU-internal minus battery temperature
difference only when both inputs are fresh, and does not fabricate module 2
values, high-side current/power or conversion-efficiency estimates. See
[research/ari-pcu-population-identity-acquisition-plan-20261225](research/ari-pcu-population-identity-acquisition-plan-20261225.md)
and [research/ari-pcu-candidate-registers-readonly-20261225](research/ari-pcu-candidate-registers-readonly-20261225.md).


**Phase 8.5B timestamp/identity integrity:** selected-module and automatic
dual-module energy integration uses actual PCU capture response timestamps and
deduplicates repeated cached snapshot observations; snapshot refresh cadence
never creates synthetic observations. Invalid selector attribution or a
periodic/module transition breaks continuity without bridging. Live serial
identity is checked against persisted/verified historical identity (selected
identity record, legacy verified identities, dual restoration journal and
persisted dual capture); serial conflicts are rejected/withheld. PCU freshness
uses the acquisition window (`2 × interval + poll`, plus block `max_age_s`)
rather than the generic 15-second Viewer freshness bound, so 30/60-second PCU
captures remain live between acquisitions. No physical/selector writes are
added. See
[Phase 8.5B PCU measurement and energy integrity review](research/phase8-5b-pcu-measurement-energy-integrity-review-20261227.md).

### PCU population/identity and offline one-shot investigation

`src/ari_sofar/local_acquisition/pcu_investigation.py` adds an **offline-only**
one-shot transaction for operator-approval preparation: capture selector,
require population ≥ 2 (`0x6004/1`), capture PCU 1 identity/state/electrical,
issue at most one synthetic FC16 selector write to PCU 2, verify selector and
fresh distinct serial identity (`0x6010/11`), capture PCU 2 telemetry, issue at
most one restoration write to the original selector, and verify selector plus
original serial identity. Every step preserves raw words/timestamps; stale
responses, identity mismatches, interruption and restoration failures are
explicit outcomes with no retries or repeated selector writes. The existing
exclusive owner advances at most one transaction action per cycle only after
essential acquisition and due protection/control reads within remaining cycle
slack; no second client/poller or production write path is added. The example
gateway configuration contains only the prepared read-only allowlist additions
`0x6004/1` and `0x6010/11`; live selector writes remain unauthorized.

The last successfully verified dual-PCU capture is persisted compactly once on
verified completion in the owner-only atomic JSON file
`~/.local/state/ari-sofar-local-acquisition/pcu-investigation-last-verified.json`
(schema `ari_sofar_pcu_last_verified_v1`, mode `0600`, directory `0700`). It
retains both module identities, raw measurement words, original request/response
and capture timestamps, selector write metadata and verification flags, while
omitting large commissioning/step payloads; no continuous database writes are
added. Acquisition startup reloads and validates the checksum, schema, device
identity (`device_id`, `gateway_channel`, `slave_id`) and module identities,
rejecting corrupt, incompatible or mismatched records without fabricating a
capture; failed/interrupted investigations never replace the last verified
record. The restored historical capture keeps `fresh=false` /
`freshness="last_verified"` with its original timestamps and is never integrated
as live PCU energy.

When a successful verified one-shot result is present, `snapshot_to_latest`
projects separate historical `pcu_module_1_*` / `pcu_module_2_*` measurements
with `fresh=false`, `freshness="last_verified"` and their actual capture
timestamps/ages. The Viewer Battery PCU panel now distinguishes:

* **PCU 1 LIVE** — current scheduled `pcu_selected_*` telemetry (selector
  `0x6044` read-only bracketing and serial from the last verified identity);
* **PCU 2 LAST VERIFIED** — the last verified one-shot investigation capture;
* **STALE** — independently when current scheduled PCU 1 is stale/inconsistent
  or no verified PCU 2 capture is available;
* collapsible **Historical sequential comparison** details preserving the
  original PCU 1/PCU 2 one-shot values, order, timestamps, ages and
  `not simultaneous` qualification.

In dual-source mode the duplicated module cards are replaced by one compact
comparison table with columns `Measurement | PCU 1 | PCU 2` and rows State,
High-side voltage, Low-side voltage, Low-side current, Low-side power,
Calculated V×I, Internal temperature, Radiator temperature, Integrated charge,
Integrated discharge, Integrated net energy and Measurement age, with
independent LIVE / LAST VERIFIED / STALE indicators per module. Serial numbers,
technical provenance and the historical one-shot comparison live in
collapsible details. Continuous module-scoped energy integration remains
unchanged and never blends modules or integrates one-shot captures. See
[research/ari-pcu-offline-investigation-and-commissioning-proposal-20261226](research/ari-pcu-offline-investigation-and-commissioning-proposal-20261226.md).

### Optional automatic dual-PCU scheduler (offline implementation only; disabled by default)

`local_acquisition/pcu_dual.py` prepares optional periodic PCU 1 (30 s) and
PCU 2 (60 s) scheduling inside the existing exclusive acquisition owner. It
is disabled by default and requires an explicitly injected dedicated selector
authority. The proposed gateway authority (`pcu_telemetry_control`) is a
separate offline token/scope restricted to exact `0x6044/1 FC16 [1,2]`, valid
only while an autonomous EMS lease is active, with at most two writes per
short-lived selector-authority lease; existing manual/autonomous/commissioning
ownership is unchanged and no EMS manual handover occurs. No live gateway or
acquisition deployment enables it.

The scheduler verifies module population and serial identity for both
modules, persists a checksummed durable restoration journal before every
selector write, and bounds actions per owner cycle (`max_actions_per_cycle`,
default 3) after essential acquisition. A locally enforced bounded-trial mode
supports `trial_duration_s` (absolute persisted `expires_at`), positive
`max_selector_transactions`/`max_selector_writes` (validated so at least two
writes per transaction are reserved for target + restoration), and a
checksummed owner-only trial ledger (`pcu-dual-trial.json`); expiry or limits
stop new actions locally on Omarchy without extending on restart, while any
already-selected transaction/recovery is still allowed to restore selector 1.
The optional selected-module read-only PCU group uses the hard poll-interval
deadline (rather than the ordinary soft control budget) so essential latency
cannot starve it into false stale intervals; ordinary protection/control reads
keep their existing `cycle_budget_s` priority. Idle schedulers advance only in cycle
slack after due protection/control work; while a PCU 2 capture/restoration or
selector-recovery transaction is active, one bounded control slot is reserved
so the selector-2 exposure window cannot be starved by due control backlog
while essential reads still run first and protection cadence/freshness and the
per-cycle control cap remain intact. The exact precheck, selector-write,
identity-verification and restoration sequence is unchanged; the production
observed-latency replay reduced maximum selector-2 dwell from about 14 s to
about 5 s. Failed/uncertain restoration is blocked after a bounded
one-restore-attempt budget and requires fresh selector 1 + original PCU 1
identity verification. Per-module energy counters
are updated only on actual valid capture timestamps; cached snapshots never
refresh them and invalid/missing captures or process restarts break continuity.
The production-latency review found 60 s PCU 2 capture spacing jitter reaching
69.953 s under max-3/production scheduling, so the automatic-mode default gap
was raised from 65 s to **90 s** (still below 120 s for one missed capture);
communication-delay intervals exceeding the gap are explicitly skipped, not
bridged. The configured 0.90 s cycle budget is an estimate-based soft target:
the refreshed production latency replay measured a worst cycle of 0.869 s
below the 0.90 s soft target (the earlier 0.900961 s reading exposed an
estimator/latency-model tolerance that was corrected by recording clock-
measured latency and conservative PCU step estimates), still comfortably below
the 1 s poll interval and 4 s snapshot/API request timeout; essential reads are
not dropped to satisfy optional slack.
Automatic operation is gated at cold startup and on every acquisition cycle.
No automatic PCU 1/PCU 2 action or selector transaction is permitted until:
essential and required protection evidence are fresh; a verified active
`autonomous_control` lease owned by the EMS (`ems-autonomous:*`) is present;
the Passive profile remains exactly mode=3, GDes=0, Blo=100, Bup=400 with
timeout/action=0/0; no selector restoration obligation is pending; and
read-only startup probes have verified selector raw `[1]` plus PCU 1 identity
raw words/serial. These probes are read-only and consume no trial transaction
or write budget. A fresh bounded-trial ledger is not created and its
`started_at`/`expires_at` clock does not begin until all startup readiness
checks pass; restart preserves an already-started ledger without extension.
Loss of any prerequisite after readiness fails closed (stops the trial and
blocks new actions), while any already-selected selector-2 transaction and
restoration/recovery path remains enabled until selector `[1]` and original
PCU 1 identity are verified. Automatic captures are published end-to-end
through the existing authenticated snapshot API and Viewer projection. `snapshot_views.py` exposes the current
automatic modules as `pcu_module_1_*` / `pcu_module_2_*` measurements
(`source=omarchy_pcu_dual`, `freshness=live` while valid), while the optional
historical one-shot investigation remains separately available as
`pcu_history_module_*` measurements and in collapsible Viewer details.
Automatic measurements take precedence over historical one-shot values when
valid; historical values are never substituted for live data. Each successful
identity- and restoration-verified automatic PCU 2 capture is also preserved in
a compact, checksummed, owner-only bounded store (`pcu-dual-last-verified.json`,
single atomic record, no continuous detailed database) and reloaded before any
cycle after a restart as `pcu_dual_last_verified` (qualified `last_verified`,
never live). PCU publication, serialization, persistence, recording and Viewer
projection failures are isolated and reported explicitly without stopping
essential acquisition or suppressing restoration state. The Viewer provides a
read-only Battery Energy Balance panel (15 min / 1 h / 6 h / 24 h common
windows) using existing snapshots and RAM-first summaries, with explicit `—`
unavailable states and aligned-bucket deltas only; see
[energy-balance](energy-balance.md).
See
[research/ari-pcu-selector-firmware-memory-analysis-20261226](research/ari-pcu-selector-firmware-memory-analysis-20261226.md)
and
[research/ari-pcu-dual-acquisition-offline-20261226](research/ari-pcu-dual-acquisition-offline-20261226.md).

## Extended diagnostics (opt-in, disabled by default)

The opt-in `diagnostics_policy = "adaptive"` path uses candidate6 and the fixed
`PLANS` allowlist. It reads masks first and then one block per completed
electrical cycle for faults, energy counters, internal diagnostics, BMS
measurements, system values, battery limits/protocol and PCC context. Suggested
intervals are 60 s for fault/internal, 300 s for energy/BMS/system and 3600 s
for configuration. `0x1060` remains behind a disabled explicit mask exception;
`0x1069` is documented but mask-unsupported and not requested. This plan does
not change operational configuration; bounded physical acceptance is recorded
in the [physical acceptance evidence](diagnostics-physical-evidence.md). See
[diagnostics acquisition](diagnostics-acquisition.md) and
[physical acceptance evidence](diagnostics-physical-evidence.md); detailed
procedure remains in Git history at tag `v0.6.4`.


## v0.6.0 signed AC LOAD/EPS integration

`sofar_hyd_g3_v06/0.6.0` extends v0.5.0 with the four reviewed signed I16
AC LOAD/EPS active-power registers `0x0504/1` total and `0x050C/1`,
`0x0514/1`, `0x051C/1` phases (×0.01 kW = 10 W/LSB; consumption positive /
feedback negative). Each cycle reads the reviewed `0x0500/4` capability mask
after the unchanged AC/PV/battery essentials and requests only addresses whose
self bits are valid and whose exact mask bit is set. Raw mask and raw register
words are stored before decoding; unsupported values are exposed as unavailable,
never zero. Normalized signed values (`load_active_power_total_w`,
`load_l1_active_power_w`, `load_l2_active_power_w`, `load_l3_active_power_w`)
feed live/control views and historical series; legacy reported system load
`0x04AF` remains separate as `load_power_w`.

The main monitoring interface shows a collapsible **AC LOAD / EPS** panel
directly underneath **Grid (PCC)** with signed active power for L1, L2, L3 and
the independently reported total, using the existing bidirectional bars,
sign colours and themes. Zero, unavailable, stale and mask-unsupported states
are distinct, and sign/measurement limitations plus register provenance remain
available in cell tooltips and the existing History/Diagnostics interfaces. The
four channels are selectable under History group **Signed AC LOAD**; no
additional physical request or acquisition policy change is required.
