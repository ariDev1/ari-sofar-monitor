# PCC feedback-path investigation — corrected evidence and commissioning plan

> **Archival draft (historical, unverified):** preserved from December 2026
> stashes on `archive/december-2026-unpublished-work`. Not accepted for
> production and not authoritative against later published research; see
> [ARCHIVE.md](../../ARCHIVE.md) for superseded findings and status.

Status: 2026-12-19, read-only preparation. No inverter setting, mode, gateway
rule, service, hardware connection, bus termination, or protection was changed.
Labor remains read-only; no second Modbus master is introduced.

This document is the current evidence correction and practical commissioning
plan for the ARI/Labor PCC feedback-path investigation. Earlier research
documents remain historical evidence records; where they state the
2026-12-14 `0x1029=0` reading as ARI's current EPS configuration, this document
supersedes that statement.

## 0. Evidence corrections (authoritative)

1. **ARI EPS configuration is physically confirmed enabled.** Operator-supplied
   LCD photographs dated 2026-12-19 show ARI EPS enabled. The previously stored
   digital value `0x1029=[0]` (`emergency_power_supply_disabled`) is a
   **2026-12-14 acquisition only** and must not be presented as ARI's current
   configuration. The exact current enum (`1` enabled/no cold start vs `2`
   enabled/with cold start) is not established by the photographs and requires
   a fresh read-only `0x1029` read. Labor's `0x1029=[1]` is likewise a
   2026-12-14 digital observation pending fresh confirmation. Evidence class:
   ARI LCD photographs = operator-supplied physical observation; digital
   values = historical acquired evidence.
2. **ARI installation topology is operator-provided, not independently
   verified wiring.** The schematic supplied by the operator places the Emonio
   upstream of the experimental DC circuit supply and the CHINT inverter
   branch. Record this explicitly as **operator-provided topology (schematic
   supplied by the operator)**. It does not by itself establish exact CT
   locations, phase
   orientation, meter wiring mode, or that Emonio/CHINT/inverter measure the
   same current path. Physical verification remains required.
3. Existing historical evidence for `0x1060` (ARI `1` meter selected, Labor
   `0` not used, 2026-12-14 reviewed-exception read), `0x1062=40` on both,
   `0x1023/0x1024=0/0` on both, `0x1038=1` and `0x1035=0` on both remains
   attributed to its observation dates. A fresh read-only comparison is
   prepared in section 1; no fresh values are asserted yet.
4. The known historical Emonio-versus-SOFAR-PCC active-power discrepancy is
   retained as an existing calibration/measurement-boundary constraint, not
   re-reported as a new finding.

Related documents: [ARI/Labor regulation comparison](ari-labor-regulation-comparison.md),
[external energy management](external-energy-management.md),
[CHINT integration](../chint-integration.md),
[CHINT physical integration](../chint-physical-integration.md),
[Emonio validation procedure](../emonia-validation.md).

## 1. Fresh read-only configuration comparison (prepared; execution requires exclusive ownership)

### 1.1 Why the production diagnostics schedule cannot provide the requested fresh values

Current production configuration uses diagnostics catalogue
`sofar_g3_aux_122_research@0.10.0-candidate11` for both devices:

- The reviewed `pcc_source` plan reads `0x1062` (CT ratio) and includes
  `0x1060` (PCC sample mode) only under an explicit mask exception that is
  disabled by default. Production evidence therefore records
  `0x1060` as `mask_exception_not_authorized` rather than fresh data.
- `eps_control 0x1029` is defined in the targeted research catalogue
  `candidate7` / `regulation_research.py`, not in the production
  `candidate11` diagnostics plan selected by the running service.
- The existing production service currently owns both active acquisition
  channels: ARI via `remote_rtu` gateway channel `inverter_1` and Labor via
  `solarman_v5`.
  `tools/regulation_probe.py` requires exclusive `ServiceOwnership` and refuses
  before opening any transport or writing any database row when the production
  service is active.

Do **not** stop or restart the production service, expand the gateway allowlist,
or alter the running diagnostics plan for this investigation. Prepare the
bounded read-only probe for a separately approved exclusive-ownership window.

### 1.2 Existing reviewed mechanism and exact prepared scope

Use the existing `regulation_research.py` catalogue/probe and
`tools/regulation_probe.py`. It is FC03-only, fixed-address/word allowlist,
raw-before-decode, one initial attempt plus at most one transient retry, no
retry of Modbus exceptions, preserves capability masks, and applies only the
pre-existing nonpersistent research exceptions for `0x1060` and
`0x1069–0x106B`.

Relevant plans:

| Plan | Requests (FC03) | Purpose |
|---|---|---|
| `pcc_source` | `0x1060/1` (reviewed mask exception), `0x1062/1` | Fresh PCC sample mode and configured CT ratio |
| `eps` | `0x1029/1` | Fresh ARI and Labor EPS control enum |
| `input_channels` | `0x1011/4` ARI; `0x1011/1`, `0x1013/1`, `0x1014/1` Labor (never `0x1012` on Labor) | Confirm DC input channel routing values |
| `country_profile` | `0x2000/4` mask, then `0x2004/1`, `0x2005/1` if valid | Confirm raw country/safety profile context |
| `regulation_refresh` | `0x1023/1`, `0x1024/1`, `0x1035/1`, `0x1038/1`, `0x1046/1`, `0x104B/1`, `0x104C/1`, `0x104D/1`, `0x104E/1`, `0x1105–0x1109`, `0x1110` | Confirm reviewed control context unchanged |

Minimum required fresh comparison (use `--plans pcc_source,eps`; add
`regulation_refresh,country_profile,input_channels` only if the operator
approves the wider bounded scope in the same window):

```sh
.venv/bin/python tools/regulation_probe.py \
  --config config.toml \
  --confirm-exclusive-ownership \
  --plans pcc_source,eps \
  --ledger /path/to/local/pcc-eps-fresh-ledger.json
```

Execution conditions and acceptance:

1. Separate operator authorization for the exclusive-ownership window; no
   competing local worker/CLI/service owns ARI or Labor; no second master; no
   gateway/config change required by this tool.
2. Ledger must contain per-device, per-attempt original words, timestamps,
   mask evidence/status, exception status, raw words before decode and
   success/partial outcomes for both ARI and Labor.
3. Record `0x1060`, `0x1062`, `0x1029` with observation timestamps beside the
   historical 2026-12-14 values; replace the stale ARI `0x1029=0` current
   statement only after the fresh physical read succeeds.
4. If the probe reports `ServiceOwnershipError`, stop: no request was made and
   no database row was written.

**Not executed in this preparation pass:** the production service is running.
The fresh comparison remains prepared, bounded and ready for an approved
exclusive read-only window.

## 2. Existing CHINT passive acquisition implementation review

Implemented and synthetic/offline-tested in the repository:

- `registers/chint_dtsu666_research.toml` (`chint_dtsu666_research@0.1.0-candidate2`):
  CHINT namespace definitions for phase/total voltage/current/active/reactive
  power/PF/frequency, energy counters, and configuration registers
  `0x0000` firmware, `0x0003` wiring mode, `0x0006` CT ratio, `0x0007` PT
  ratio. Fixed F32 high-word-first decoding, scales applied exactly once.
- `ari_sofar.chint.rtu`: CRC-16, FC03 frame parsing, inter-frame
  reconstruction, request/response association, exception/duplicate/timeout/
  partial/malformed evidence, `PassiveRtuReceiver`, `ReceiveOnlyTap` (no write
  method, `write()` raises `PermissionError`).
- `ari_sofar.chint.decoder`: secondary-side values; separate CT/PT primary
  candidates only when both observed ratio registers are present and valid;
  signed P/Q preserved without import/export mapping; PF convention inductive
  positive/capacitive negative; near-time RMS S/PF/N calculated separately;
  never calculation-eligible.
- `ari_sofar.chint.store`: separate append-only SQLite schema v1
  (`meter_sources`, `capture_sessions`, `frames`, `exchanges`, `observations`),
  raw frames/exchanges committed before decode, source label and synthetic flag.
- `ari_sofar.chint.ingest`, `read`, `comparison`, `registry`: replay ingestion,
  GET-only queries/API/UI, offline nearest-time comparison against inverter
  PCC values, sign-disagreement and coverage reporting, explicit `simultaneous:
  false`; local private `meters.toml` registry.
- CLI: `ari-sofar meters list|status|replay|frames|compare`.
- Existing comparison mapping already distinguishes CHINT secondary values
  from inverter-reported values and does not promote primary values.

Implemented since the preparation pass:

1. **Live receive-only capture front-end.** `ari_sofar.chint.capture` and
   `ari-sofar meters capture` read only from a read-only source, enforce
   <=600 s/<=500 frames and preserve raw chunks; output is timestamped JSONL
   compatible with `meters replay`. It has no transmit method and requires
   `--confirm-receive-only`.
2. **Offline three-source comparison and plots.** `ari_sofar.three_source` and
   `ari-sofar meters compare-three-source` combine Emonio, native CHINT and
   SOFAR PCC exports with explicit clock offsets, phase-mapping uncertainty,
   CT/PT provenance, per-phase/total statistics and discrete-marker SVG plots.

Still missing / required before field use:

1. **Physical capture authorization/hardware** (see section 3): isolated
   receive-only tap/adapter and host at ARI and Labor.
2. **Private meter registry and meter database for real captures.**
   `config.toml` currently has no `meter_registry`/`meter_database` configured,
   and no physical CHINT capture exists; all shipped meter evidence is
   `synthetic_fixture`. Use `--registry`/`--database` offline or configure a
   private registry/DB only in a separately approved deployment.
3. **Private Emonio export selection and synchronized field-capture window**
   (the comparison utility is implemented; actual synchronized captures remain
   an operator-authorized field activity).

## 3. Hardware and software prerequisites for physical receive-only CHINT capture

### 3.1 Existing hardware context

- **ARI:** production uses the Omarchy gateway with the existing FTDI FT232R
  USB/RS485 adapter on the ARI inverter RS485/remote port (`inverter_1`),
  controlled through the authenticated tunnel. That adapter/channel is the
  active single owner for ARI inverter acquisition/control. It is **not** the
  inverter's meter RS485 bus (SOFAR COM pin 5 RS485+ A2/pin 6 RS485− B2 ↔
  CHINT terminals 24/25), and it must not be repurposed, shared, or used to
  poll the meter.
- **Labor:** production uses only the SOLARMAN V5 logger network path; there is
  no configured remote-RTU gateway channel or USB-RS485 adapter for Labor in
  the current configuration.
- **Both installations:** the SOFAR inverter is the existing sole master on its
  CHINT meter RS485 bus. No documented inverter/SOLARMAN forwarding path to
  arbitrary CHINT registers exists; SOLARMAN must not be used as a meter proxy.

### 3.2 Hardware prerequisites

For **each** site (ARI and Labor), on the existing inverter-to-CHINT meter bus:

1. A **galvanically isolated, hardware receive-only RS485 tap/listener**
   (preferred: hardware listen-only receiver; if a general half-duplex
   USB-RS485 adapter is used, its driver-enable/TX path must be physically tied
   disabled and independently verified). Isolation ≥2.5 kV, high input
   impedance, short stub, no termination/bias changes, no second master, no
   active requests/scans. A standard Omarchy FTDI adapter is not acceptable
   for this tap unless physically modified/verified receive-only and attached
   to the meter bus separately from the gateway's inverter channel.
2. A **free capture host/adapter path**: an additional isolated USB-RS485
   listen-only adapter and USB port on a host that can run the bounded capture
   locally (Omarchy laptop is possible only on a separate adapter/interface;
   the existing gateway service must remain untouched; alternatively a
   dedicated portable capture host). For Labor, a capture host/adapter must be
   brought to the Labor installation.
3. If simultaneous ARI/Labor captures are required for the three-source
   workflow, use **two independent isolated capture kits/hosts** with
   synchronized clocks (NTP/chrony); with one portable kit, captures are
   sequential and must be labelled non-simultaneous. Never use one adapter
   across two buses or two masters.
4. Optional line-level verification equipment (differential probe/isolated
   logic analyzer) to verify TX driver is inactive, framing bit timing, and no
   bus disturbance.
5. Physical access authorization, electrical safety review and operator
   presence; no changes to existing A/B pair, termination, bias, inverter
   meter setting or CHINT wiring.

### 3.3 Software prerequisites

- Execute existing `ari_sofar.chint` offline tests/demo to confirm parser,
  decoder, store and comparison operate before field use:
  `scripts/chint_offline_demo.py` (synthetic only; no hardware).
- Prepare a private `meters.toml` with one entry per physical meter
  (`chint_home` associated with `inverter_home`, `chint_lab` with
  `inverter_lab`); leave unknown slave address/baud/parity/ratios unset until
  observed. Model is operator-confirmed `CHINT DTSU666`; declaration is not
  acquired identity.
- Use `ari-sofar --config config.toml meters capture --source ... --output ...
  --confirm-receive-only` to produce replay-compatible timestamped JSONL and a
  companion raw-chunk JSONL. The utility caps 10 minutes or 500 frames, opens
  read-only sources only, and has no transmit method.
- Record capture host/clock source/UTC offset and software/catalogue/decoder
  versions; synchronize clocks with monitor host and Emonio host if available.
- Prepare private meter database path (separate schema v1 SQLite; not the
  inverter DB). Back up private registry/DB if eventually configured; CHINT DB
  is not covered by the inverter backup command.
- Use `ari-sofar --config config.toml meters compare-three-source` with
  explicit clock offsets and optional `--analysis-dir` for statistics CSVs and
  comparative SVG plots. Keep all raw captures/CSV private; do not commit
  operational data. See
  [CHINT capture and three-source analysis](../chint-capture-and-three-source-analysis.md).

## 4. Acquisition and comparison workflow (native CHINT + SOFAR PCC + ARI Emonio)

### Stage A — fresh read-only configuration baseline

1. Obtain approved exclusive-ownership window; run the `regulation_research`
   probe in section 1.2 for `pcc_source,eps` (optionally wider reviewed plans).
2. Record ARI/Labor `0x1060`, `0x1062`, `0x1029`, firmware/protocol/model,
   capability masks, `0x1023/0x1024`, `0x1038/0x1035`, and Emonio/topology
   evidence. Do not present historical `0x1029=0` as current.
3. Preserve ledger privately; append results to the research comparison.

### Stage B — passive CHINT capture on existing inverter-meter buses

Per site (repeat for ARI and Labor):

1. Confirm exclusive local ownership of the **capture host/adapter**, not the
   inverter RS485 gateway channel; confirm no other tap/tool opens the meter
   bus; meter and inverter remain energized and normally polled.
2. Verify with differential probe/logic analyzer that the listen-only adapter
   TX driver is inactive; record hardware/isolation details.
3. Capture ≤10 minutes or ≤500 frames, whichever first, with UTC timestamps.
   Observe existing inverter↔CHINT traffic only; do not send FC03 from the
   workstation. Stop immediately on inverter/meter comm alarm, bus disturbance
   or unexpected traffic.
4. Derive from observed traffic only: meter slave address, baud, framing
   (data/parity/stop), function code, requested start addresses/counts, polling
   cadence and response words; identify whether the inverter requests phase
   U/I/P/Q/PF or only other register groups. Record `0x0000`,`0x0003`,
   `0x0006`,`0x0007` only if actually requested; otherwise leave unknown.
5. Store raw capture privately outside Git; create/update the private meter
   registry entry with only observed parameters (unknown stays unknown).
6. Capture (read-only source) and replay offline into the separate meter DB:

```sh
ari-sofar --config config.toml meters capture \
  --source /path/to/isolated-read-only-source \
  --output /path/to/local/ari_chint_capture.jsonl \
  --max-seconds 600 --max-frames 500 --confirm-receive-only

ari-sofar --config config.toml meters replay \
  --registry /path/to/local/meters.toml \
  --meter chint_home \
  --capture /path/to/local/ari_chint_capture.jsonl \
  --database /path/to/local/ari-sofar-meters.sqlite \
  --mode passive_capture --source-label passive_capture
```

Use `--meter chint_lab` and the Labor capture for Labor. Confirm replay output
has raw frames/exchanges, zero transmit capability, source label
`passive_capture` (not synthetic), and reports missing registers rather than
inventing observations.

### Stage C — synchronized SOFAR and Emonio evidence

1. **SOFAR PCC telemetry:** use existing production acquisition (no extra
   polling, no second master). Export exactly the capture window from the
   read-only operational database/API: PCC total/phases
   `0x0488/0x0493/0x049E/0x04A9`, PCC currents `0x0492/0x049D/0x04A8`,
   inverter total/phases `0x0485/0x048F/0x049A/0x04A5` where applicable, AC
   LOAD/EPS signed values, battery/PV/DC bus/operating state and raw words.
   Preserve timestamps and firmware/protocol identities.
2. **Emonio:** record/export the same steady interval from Emonio P3/Viewer in
   its native format (the existing private example has `record_utc`,
   `sample_age_ms`, `quality`, A/B/C/T voltage/current/signed P/Q/S/PF/freq/
   energy). Preserve original UTC timestamps, quality flags and clock offset.
   Record that the operator schematic places Emonio upstream of the
   experimental DC supply and CHINT inverter branch; do not treat it as
   verified wiring or assume same-point equality with CHINT/inverter.
3. Use steady-state windows (recommended 3–10 minutes, no switching
   transients). For synchronized intervals start captures/export on common UTC
   time; record actual clock offset (NTP offset or manual). If simultaneous
   ARI and Labor captures are unavailable, label sequential captures
   non-simultaneous and match conditions explicitly.

### Stage D — two-source and three-source comparison

1. Run existing CHINT-vs-inverter comparison per site/window:

```sh
ari-sofar --config config.toml meters compare \
  --meter chint_home \
  --start 2026-12-19T00:00:00+00:00 \
  --end   2026-12-19T00:10:00+00:00 \
  --tolerance 2.0 \
  --registry /path/to/local/meters.toml \
  --database /path/to/local/ari-sofar-meters.sqlite
```

Repeat with `chint_lab` for Labor. Inspect: requested/accepted register
coverage, meter vs inverter observation counts, time offsets, paired
differences, sign disagreements, phase mapping, coverage/missing data, energy
integration caveats and source labels. The tool intentionally reports
`simultaneous: false`; do not call nearest-time pairs same-instant readings.
2. Compare native CHINT secondary values with Emonio and inverter in the same
   private window using window statistics (median/mean, per-phase U/I/P/Q/S/PF,
   sample counts, clock offset). Keep three columns separate; never replace one
   source with another, apply CT/PT correction unless ratios were observed
   (still unvalidated), or invert signs silently.
3. Classify the evidence using the existing CHINT comparison matrix:
   - **A: CHINT ≈ Emonio, SOFAR differs** → inverter-side processing/filtering/
     scaling/calibration, telemetry-vs-control path or firmware-dependent
     source handling.
   - **B: CHINT ≈ SOFAR, Emonio differs** → physical boundary/CT orientation/
     ratio/phase/phase-angle or different measurement point (especially relevant
     given the operator-provided Emonio-upstream topology).
   - **C: CHINT traffic differs ARI vs Labor** (requested register groups,
     polling cadence, slave/parameter/framing or interpretation) → different
     meter polling/configuration/firmware path.
   - **D: all three agree, regulation differs** → internal control algorithm/
     firmware/safety profile/effective EPS or Unbalanced Support.
   Always report missing/unresolved cases; do not force one of A–D if capture
   lacks the needed registers.

## 5. Which inverter-reported PCC values correspond to native CHINT data?

The existing comparison mapping deliberately treats these as candidate
correspondences, not proven passthrough:

| Inverter-reported channel | Candidate native CHINT source | Native CHINT registers |
|---|---|---|
| `pcc_current_l1/l2/l3` | `grid_current_ia/ib/ic` (phase A/B/C assumed L1/L2/L3) | `0x200C`, `0x200E`, `0x2010` F32 secondary A |
| `pcc_active_power_l1/l2/l3` | `grid_active_power_a/b/c` (signed; sign not mapped) | `0x2014`, `0x2016`, `0x2018` F32 secondary W |
| `pcc_active_power_total` | `grid_active_power_total` | `0x2012` F32 secondary W |
| PCC phase Q/PF (`0x049x` etc; masks unsupported zero) | `grid_reactive_power_a/b/c`, `grid_power_factor_a/b/c` | `0x201C`, `0x201E`, `0x2020`; `0x202C`, `0x202E`, `0x2030` |
| Inverter AC voltages `ac_voltage_l1/l2/l3` | `grid_voltage_ua/ub/uc` | `0x2006`, `0x2008`, `0x200A`; **not same-point proven** (inverter AC vs CHINT phase voltage) |
| Inverter total PF `0x04BD` | `grid_power_factor_total` | `0x202A`; inverter PF semantics unresolved |

How to determine actual correspondence and firmware-path difference:

1. From passive capture, record exactly which CHINT registers the inverter
   requests. If it never requests phase P/current registers, inverter PCC
   values cannot be raw passthrough of those native values.
2. Compare raw CHINT words/scaled secondary values per phase/timestamp against
   inverter registers using the existing comparison; account for inverter
   quantization, request latency and any documented normalization/sign
   convention. A match supports meter-derived values; a mismatch with nonzero
   inverter PCC does not.
3. Test firmware-path hypotheses from observed traffic and values:
   - ARI `0x1060=1` meter mode vs Labor `0x1060=0` not-used: if ARI PCC aligns
     with captured CHINT values while Labor doesn't (or requests differ), the
     differing PCC source/fallback path is directly supported.
   - If both align with CHINT despite mode difference, mode 0 may still sample
     meter telemetry for display or fallback; if neither aligns, investigate
     internal scaling/filtering/telemetry-vs-control split and firmware
     differences (`V120005/01.36` vs `V112351/01.08`).
   - Use the operator topology (Emonio upstream of experimental DC circuit
     supply and CHINT inverter branch) to interpret Emonio vs CHINT/inverter
     boundary differences; do not attribute them to firmware without checking
     point/phase/CT alignment.
4. Preserve raw traffic and all source labels; no automated correction or
   sign remapping.

## 6. Practical commissioning sequence and stop conditions

1. **Evidence reset:** update research records with the 2026-12-19 EPS LCD
   correction and operator-provided topology (done in this document and linked
   corrections); do not use Dec14 `0x1029=0` as current.
2. **Hardware readiness:** obtain/verify isolated receive-only tap/adapter for
   ARI and Labor, separate from Omarchy gateway adapter; verify TX disabled
   with differential probe; confirm no termination/bias/wiring change; stage
   private registry/capture tool and meter DB path.
3. **Fresh config read-only window:** under separate authorized exclusive
   ownership, run `tools/regulation_probe.py --plans pcc_source,eps` (plus
   optional reviewed plans) on both; preserve ledger; update `0x1060/0x1029`
   evidence with timestamps. Stop if ownership is unavailable or any exception/
   unexpected value occurs; do not write inverter registers.
4. **Passive CHINT capture:** bounded ≤10 min/≤500 frames on ARI meter bus, then
   Labor meter bus (or simultaneous with two kits); verify no bus disturbance;
   stop on any comm alarm; replay offline into separate meter DB; check raw and
   decoded evidence.
5. **Three-source window:** collect steady-state SOFAR PCC + Emonio + CHINT in
   synchronized/near-synchronized windows; run existing `meters compare`;
   perform private three-source window comparison; record classification A–D.
6. **Decision:** if Case A/C/B explains the discrepancy, report the identified
   source/measurement difference without changing settings. If Case D remains
   and firmware/EPS/Unbalanced Support cannot be separated read-only, propose a
   separate explicitly authorized ARI-only control test (not part of this
   read-only plan); any future test still requires the existing BMS/fault/
   ownership/watchdog/restoration preflight and must preserve Labor read-only.

Rollback for capture only: stop capture/replay process, disconnect only the
receive-only tap, verify inverter/meter communication and absence of alarms,
remove/disable private meter entry if desired, retain all raw evidence; never
modify existing A/B pair, termination or bias.
