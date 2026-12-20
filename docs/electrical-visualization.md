# SOFAR electrical visualization implementation

Status: presentation implementation on `research/external-energy-management`,
application version **v0.9.2.5**.

Authoritative reference: **ARI Emonio Viewer v0.4.33** —
[ariDev1/ari-emonio-viewer](https://github.com/ariDev1/ari-emonio-viewer),
branch `testing`, tag `v0.4.33`, commit
`e07a9f595e253321b50e3f097c5fd7f49b5efef1`, document
`docs/ARI_ELECTRICAL_VISUALIZATION_STANDARD.md`.

This document is the SOFAR-specific implementation record; it adopts the
published standard and does not define a competing palette or direction
convention. The standard is presentation-only. It does not change acquisition,
FC03 request plans, gateway ownership/rules, decoding, register scaling/signs,
stored raw words or decoded values, calculations, energy integration,
historical evidence, retention, database schema, control authorization,
restore safeguards, or any physical-control path. No diagnostic register read,
write, scan or service restart is added.

## 1. Shared electrical and channel tokens

`frontend/css/base.css` defines the exact standard tokens for all three themes.
SOFAR's established `--quantity-*`, `--phase-l1/l2/l3/total`,
`--power-positive/negative` and `--plot-*` names are compatibility aliases with
the same values as the standard; they do not introduce a second palette.
`--quantity-nonactive` uses the neutral apparent-power token (N is an unsigned
non-active magnitude, not signed Q). `--quantity-soc` remains a battery state
indicator and is not an electrical power/quantity directional token.

| Token | Dark | Light | Instrument |
|---|---|---|---|
| `--electrical-voltage` | `#70d7ff` | `#0069a8` | `#35e0ff` |
| `--electrical-current` | `#4fd1c5` | `#00776a` | `#2ee6c4` |
| `--electrical-active-forward` | `#ff7d7d` | `#bc3030` | `#ff5348` |
| `--electrical-active-reverse` | `#76e2a0` | `#1c7a44` | `#2bff88` |
| `--electrical-active-zero` | `#9aa9b8` | `#4f6174` | `#8fb7a5` |
| `--electrical-reactive` | `#ffd166` | `#8a5a00` | `#ffb000` |
| `--electrical-apparent` | `#a7b4c1` | `#52616f` | `#a6cdbc` |
| `--electrical-pf` | `#a7b4c1` | `#52616f` | `#a6cdbc` |
| `--electrical-frequency` | `#a7b4c1` | `#52616f` | `#a6cdbc` |
| `--electrical-unavailable` | `#6f7f8f` | `#667480` | `#5c7c6c` |
| `--phase-a` / `--phase-l1` | `#70d7ff` | `#0069a8` | `#35e0ff` |
| `--phase-b` / `--phase-l2` | `#b7a6ff` | `#5b3fa3` | `#c792ff` |
| `--phase-c` / `--phase-l3` | `#ff8bd1` | `#ad1f76` | `#ff7ad9` |
| `--phase-t` / `--phase-total` | `#dce6ee` | `#536577` | `#d9ffe6` |

`--plot-p`, `--plot-q` and `--plot-angle` resolve to
`--electrical-active-forward`, `--electrical-reactive` and
`--electrical-apparent`. Operational tokens (`--good`, `--warning`, `--danger`,
`--accent`) retain their established meaning in status, diagnostic, warning,
control and authorization areas and are not used as electrical value colors.

## 2. Channel identification

Channel identity is separate from electrical quantity and active-power
direction. Red/green are never permanent phase or Total channel colors.

| Channel | Color family | Marker |
|---|---|---|
| L1 / phase A (and PV1 input) | Cyan / blue | Circle |
| L2 / phase B (and PV2 input) | Violet | Square |
| L3 / phase C | Pink / magenta | Diamond |
| Total | Neutral white / silver / gray | Larger hollow ring |

The marker shapes are applied to discrete history samples and their legends,
the history phase controls, the Four-Quadrant phase selectors, and the
Electrical Response chart sample points/legends. Text labels (`L1`, `L2`,
`L3`, `Total`/`TOTAL`, `PV1`, `PV2`) and marker shapes carry the identity as
well as color. For compatibility with existing pointer/keyboard sample
inspection, square and diamond samples keep a transparent circular hit target;
the visible marker is the standard shape. Active-power history plots never use
permanent red/green channel identification.

## 3. Measurement-direction matrix

The operator-approved directional intent is **red = energy supplied /
forward at that boundary** and **green = energy returned / reverse at that
boundary**. Register arithmetic sign is never mapped globally to color.

| Measurement point | Field and register | Native register sign convention | Existing displayed sign convention | Physical reference source | Meaning of each direction | Proposed / implemented color mapping | Evidence | Qualification / unresolved uncertainty |
|---|---|---|---|---|---|---|---|---|
| Inverter AC | `inverter_active_power_total` `0x0485`; `inverter_active_power_l1/l2/l3` `0x048F/049A/04A5`; phase sums/differences derived same boundary | I16 ×10 W; documented output/discharge positive | Raw signed decoded value preserved in instrument and history; EMS normalizer uses +1 | Inverter AC terminals | `+` supplied towards AC loads; `−` returned towards inverter; `0` neutral | `+` red `--electrical-active-forward`; `−` green `--electrical-active-reverse`; `0` `--electrical-active-zero` | `registers/sofar_hyd_g3.toml`; `ems/normalize.py` output-positive note; negative observations during zero-PV charging/absorption | Documented and operationally consistent; not independently meter-validated; catalogue `sign_status=unvalidated_preserved`; diagnostic mask-unsupported phase P keeps value and `†` |
| Grid (PCC) | `pcc_active_power_total` `0x0488`; phases `0x0493/049E/04A9` | I16 ×10 W; documented SOFAR telemetry convention positive export / negative import | Raw signed decoded value preserved in instrument and control “Grid now”; backend EMS normalizer multiplies by −1 to internal import-positive criteria | Grid PCC — meter/CT or inverter estimate depending `0x1060`; ARI mode 1, Labor mode 0 but physical source unresolved | Intended red = import from grid; green = export towards grid; native documented convention would map native `−` to import / native `+` to export | **Neutral `--electrical-active-zero` for both native signs with explicit “direction unvalidated” title/aria qualification**, because local import/export direction is not independently validated | `docs/ems.md`; `ems/normalize.py`; `docs/research/pcc-sample-mode-chint-synchronized-comparison-plan.md` (sign-to-import/export unresolved for SOFAR and CHINT); phase-6 validation pending | Unresolved; do not infer export/import from a negative/positive native value or apply red/green until independent PCC sign/phase/CT evidence exists |
| AC LOAD / EPS | `load_active_power_total` `0x0504`; phases `0x050C/0514/051C` | Signed I16 ×10 W; documented consumption positive / feedback negative | Raw signed value preserved; normalized fields preserve same value (+1) | AC LOAD/EPS output port; physical boundary not proven on-grid; distinct from system load `0x04AF` | Intended red = load consumption; green = power returned towards inverter | **Neutral `--electrical-active-zero` for both signs with explicit “direction unvalidated” qualification** | `registers/sofar_hyd_g3_v06.toml`; `docs/research/unbalanced-support-rejection-power-control-and-signed-load-analysis.md` (all observed LOAD values positive, zero negative samples; boundary unproven) | Unresolved; negative reverse convention never observed; physical port/boundary unverified |
| Battery | `battery1_power` `0x0606`; battery current `battery1_current` `0x0605` | Signed I16; power ×10 W; documented **charge positive / discharge negative** | Raw signed value preserved; EMS adapter +1; direction label Charging/Idle/Discharging derived from same sign | Battery DC interface | Red = discharging (energy supplied by battery); green = charging (energy returned to battery) | Native `+` (charging) → **green reverse** `--electrical-active-reverse`; native `−` (discharging) → **red forward** `--electrical-active-forward`; `0` neutral. Current remains current quantity token, signed value preserved | SOFAR 2021 protocol `0x0605/0x0606`; `docs/measurement-source-architecture.md` battery observations; SOC/lifetime counter consistency; `docs/research/labor-sustained-charging-energy-balance.md` | Documented and observationally consistent; not independently meter-validated; BMS total current sign/scale remains unresolved |
| PV / DC input | `pv1_power` `0x0586`; `pv2_power` `0x0589` (U16 ×10 W); `pv_interface_combined_power` derived same-block sum | Unsigned U16; positive = energy drawn from DC input; reverse flow not supported | Positive value preserved unchanged; derived total carries calculated `*` | PV1/PV2 DC input interfaces; input designations, not established solar source | Red = energy drawn from DC source (forward at DC input); reverse negative not supported/documented | `+` red `--electrical-active-forward`; synthetic negative is neutral `--electrical-active-zero` with qualification; `0` neutral. Never implies purchased grid electricity | `registers/sofar_hyd_g3.toml`; `docs/measurement-availability-inventory.md`; `ems/normalize.py` PV interface note | Positive DC-input meaning documented; source identity (solar/external) not established; reverse flow unsupported by U16 register |
| Reactive power Q (all points) | `inverter_reactive_power_total` `0x0486`; phase/ PCC Q registers; estimated `|Q|` derived | Signed I16 var (or derived unsigned magnitude); direction sign provisional | Signed numeric value preserved; estimated `|Q|` marked `*≈` and unsigned | Respective measurement point | Polarity not mapped to leading/lagging or import/export | **Amber/yellow `--electrical-reactive` for both positive and negative values**; signed numeric value, zero-centered bar/history direction and axis labels preserve polarity; never red/green | `docs/reactive-power-investigation.md`; derived reconstruction rules | Q sign convention/direction unresolved; PCC Q/PF mostly mask-unsupported; `|Q|_est` is unsigned estimate |
| Apparent power S | Reported `0x0487/0x048A`; calculated inverter S and estimated PCC S | Reported I16 mask-unsupported; calculated `U_RMS×I_RMS` / `U_PCC_est×I_PCC` | Reported values hidden when mask-unsupported; calculated values marked `*`/`*≈` | Respective measurement point | Magnitude, not directional | Neutral silver/gray `--electrical-apparent` | `docs/measurement-integrity.md`; `docs/electrical-reconstruction.md` | Reported S zero/mask-unsupported; PCC voltage estimate experimental/unvalidated |
| Power factor PF | Reported total `0x04BD`; phase candidates; calculated `P/S` | Reported total constant −1.000/−0.999 unresolved; phase candidates zero/mask-unsupported | Reported unresolved values not displayed as validated measurements; calculated PF signed and marked `*` / `*≈` | Respective measurement point | Not directional | Neutral `--electrical-pf` | `docs/reactive-power-investigation.md`; measurement-integrity | Reported total semantics unresolved; calculated `|PF|>1` preserved with qualification |
| Frequency / voltage / current | `ac_frequency` `0x0484`; AC/PCC/PV/battery voltage & current; DC bus voltage candidate `0x06CC` | Magnitudes (RMS); battery current signed | Preserved | Respective point | Electrical quantities, not active-power direction | Frequency neutral `--electrical-frequency`; voltage cyan `--electrical-voltage`; current turquoise `--electrical-current` | Register catalogue and measurement source architecture | DC bus candidate provisional; current is a quantity token, never directional red/green |
| Setpoints / proposed / verified readback | `Gdes 0x1187`, `Blo 0x1189`, `Bup 0x118B`, remote Q/PF/limit targets, proposed values and readback targets | Documented command conventions (e.g. Gdes + import / − export; Blo/Bup + charge / − discharge) | Command engineering value and exact verified readback, visually distinct from measured values | Command/configuration target, not a measured power flow | Not measured power flow | **No electrical directional red/green or quantity tokens**; retained proposed/verified/command styling and explicit labels | `docs/research/passive-mode-registers.md`; control UI contract | Command target/readback verification does not establish physical measured response or validate telemetry sign |

Derived phase sums/differences inherit the same measurement boundary mapping as
their source boundary. Device energy counters are accumulated counter evidence,
not instantaneous directional power flows, and are presented as neutral
device-reported values.

## 4. Native and displayed sign preservation

- Raw Modbus words, decoded values, scaling, and two's-complement sign
  interpretation are unchanged and still persisted before decode.
- The instrument, history, tooltips and sample inspectors continue to display
  the original decoded sign for every reported measurement.
- The EMS backend's normalized PCC value (positive import) remains a separate
  internal criteria input, explicitly labelled in Inverter Control. It does
  not replace or recolor the raw measured instrument value.
- Battery charging (`+` native) is colored green through a boundary-specific
  mapping only; its stored/displayed numerical sign remains positive.
- Grid PCC and AC LOAD/EPS directional colors are withheld because their local
  direction is unvalidated; their arithmetic signs remain visible and stored
  unchanged.
- Positive reactive values keep an explicit `+` in established formatting;
  negative values keep `−`/`-`; neither uses active-power red/green.

## 5. Numerical, quality and uncertainty presentation

- **Measured finite values** (including exact zero): preserved canonical value
  and established SOFAR precision/units; colored by quantity, or by verified
  boundary direction for active power. Zero active power is neutral
  `--electrical-active-zero`; classification uses the numeric value, not the
  rounded display text.
- **Missing, non-finite/invalid, or unsupported (non-diagnostic)** values:
  shown as `—` / `INVALID` with muted `--electrical-unavailable`; bars hidden;
  never converted to zero.
- **Stale measurements**: retain their last text/value but use muted
  `--electrical-unavailable` for numeric presentation and dimmed bars
  (`opacity: .35`); the existing stale warning badge remains operational
  warning colored.
- **Provisional / diagnostic / calculated / estimated**: preserve the existing
  origin/qualification indicators (`*`, `†`, `≈`, `*†≈`, `*≈`), labels,
  source/formula/assumption tooltips and distinct calculated/estimated states.
  Provisional values retain their quantity/direction token and semantic-status
  tooltip rather than being converted to unavailable. Diagnostic mask-
  unsupported phase active power keeps its arithmetic/directional presentation
  with `†` and is excluded from production aggregates and energy.
- **Unvalidated direction**: active power at Grid PCC and AC LOAD/EPS (and
  synthetic reverse PV) uses neutral `--electrical-active-zero` with explicit
  “unvalidated” qualification in the value title and accessible label; red/
  green are not applied. A nonzero unvalidated active value carries the
  existing subtle `†` qualification indicator (legend: diagnostic or
  unvalidated source or direction) in live tables/keys, phase sums, quadrant
  readouts, history sample inspection and Electrical Response sample
  inspection; a confirmed exact zero uses the same neutral active-zero token
  **without** the `†` direction qualification. Collapsed summaries retain the
  signed numeric value and unvalidated tooltip.
- **Unavailable estimates**: estimated `|Q|` and PCC estimated quantities use
  muted neutral when withheld/unavailable and keep `*≈`/`≈` provenance when
  present. Unsigned estimates never become signed Q vectors or quadrants.
- **Operational areas** (System Log, Activity Log, warnings, faults,
  authorization, restoration) keep their independent `--good`, `--warning`,
  `--danger`, `--accent` semantics. Baseline comparison Δ is a derived neutral
  comparison readout, not operational good/warning or directional power.

## 6. Charts, vectors and inspectors

- **History plots** preserve exact stored samples, gap-aware step traces,
  rolling trend, zero-centered signed axes, manual Y range, synchronized
  multi-unit plots, command-event markers, baseline markers and keyboard
  inspection. Channel color and marker shape identify series; sign/direction
  remain in values, position and axis labels. Energy-over-range tables keep
  each channel's evidence; energy calculations are unchanged.
- **Four-quadrant diagram** keeps equal axis scales, canonical signs and
  quadrants. Additive plot components show the horizontal P component in the
  boundary directional color (red/green/neutral; neutral for PCC), vertical Q
  component in amber for either sign, dashed Q projection and neutral derived
  angle arc. The resultant vector and endpoint use the selected channel color;
  the angle annotation uses the neutral derived `--plot-angle` token. Numeric
  summaries use P directional, Q amber, S/N/angle neutral apparent, PF neutral,
  and muted unavailable tokens. No signed vector is drawn without valid
  reported signed Q.
- **Electrical Response charts** keep synchronized per-unit plots, layers,
  trend, command-event outcome markers and preferences. Mixed measurement
  points use a non-conflicting channel-identity palette
  (`--phase-a/b/c/t`: cyan/violet/magenta/neutral) plus channel marker shapes
  and explicit measurement-point/phase legends; directional red/green,
  reactive amber and operational status colors are never permanent channel
  identities. Sample inspection in the response chart preserves exact
  provenance/raw evidence, qualification and one-line value/unit presentation.
- **Sample inspectors** display the value and unit on one non-wrapping line
  (`white-space: nowrap`) and keep full stored provenance in expandable details
  and clipboard JSON. Precision, raw words, timestamps, catalogue/decoder
  identity, origin and qualification are preserved; missing samples remain
  `—`/`INVALID`.
- **CHINT smart-meter evidence** applies the same quantity tokens to displayed
  values and chart points; grid active-power sign remains neutral/unvalidated
  because CHINT positive/negative active energy is not mapped to import/export.
  Diagnostic measurement tables use quantity tokens, muted stale/unavailable
  handling and keep their technical semantics/columns unchanged.
- **Research Recording** contains recording lifecycle, logical frame/decision
  counts and storage accounting; it has no electrical measurement statistics to
  recolor and its operational state styling is unchanged.
- **Animated measurement bars** retain attack/decay/trail/peak persistence,
  timing/scale logic and signed zero-center geometry. Bar colors follow the
  boundary direction mapping: inverter AC positive side red/negative green;
  battery positive side (charging) green/negative red; PV positive red;
  Grid PCC and AC LOAD/EPS neutral; reactive Q amber both signs; unavailable/
  invalid bars hidden and stale bars dimmed. When an active-power measurement
  reaches exact zero, the direction state becomes `zero`, residual level,
  trail and peak geometry settle to zero, zero-geometry peak markers are
  hidden, and all remaining bar/tick colors use neutral
  `--electrical-active-zero`.
- **Electrical Response layer controls** independently reflect Samples, Step
  trace and Trend selections: unchecking Samples removes discrete sample
  markers, unchecking Step trace removes the step/hold path while retaining
  samples/trend, and the Trend layer (rolling mean/median) renders only while
  enabled; enabling Trend declutters by disabling Step trace as before, and
  the operator can re-enable both.

## 7. Implementation files

- `frontend/css/base.css`: standard electrical/channel tokens for Dark, Light
  and Instrument; compatibility aliases; shared electrical utility classes.
- `frontend/js/color-semantics.js`: shared boundary/direction resolver,
  channel marker helper, quantity/direction/quality presentation classes and
  accessible direction qualification. No panel makes independent sign/color
  decisions.
- `frontend/js/measurements.js`, `quadrant.js`, `history.js`, `history-config.js`,
  `chart.js`, `control-response.js`, `inverter-control.js`, `workspace.js`,
  `internal.js`, `meter.js`, `drawers.js`: consume the shared helpers; existing
  measurement calculations, stored evidence, chart data, control paths and API
  usage are untouched.
- `frontend/css/measurements.css`, `science.css`, `control.css`, `layout.css`:
  token-driven value/bar/marker presentation; operational CSS areas untouched.
- `frontend/index.html`: channel marker attributes for quadrant phase labels
  (no script/CSP change).

## 8. Remaining unresolved electrical semantics

These are documented unresolved items and are not guessed by presentation:

1. **Grid PCC active-power sign / phase / CT orientation** — local physical
   import/export validation (Emonio P3 PCC sign/phase/CT) remains pending;
   native telemetry sign is preserved and directional colors remain withheld.
2. **AC LOAD/EPS direction and physical boundary** — negative/feedback samples
   have not been observed; the on-grid AC LOAD/EPS port boundary is unproven;
   directional colors remain withheld.
3. **Battery power/current independent validation** — charge-positive is
   documented and observationally consistent with SOC/counters but not
   independently meter-validated; BMS total current sign/scale remains
   unresolved.
4. **Reactive power sign meaning** — signed Q (including inverter total
   `0x0486` and estimated magnitudes) has no validated leading/lagging or
   import/export convention; both signs stay amber with polarity in the
   numeric value/axis only.
5. **Reported power factor `0x04BD`** — constant negative near-unity value and
   constant `|PF|>1` candidate semantics remain unresolved; withheld from
   validated measurement presentation.
6. **PV/DC input source identity and reverse flow** — input designations do not
   establish solar origin; reverse flow is unsupported by U16 registers.
7. **CHINT meter active/reactive sign -> import/export mappings and counter
   reset timing** — remain unresolved; CHINT values remain independently
   labelled evidence, never substituted for inverter measurements.
8. **Device energy counter reset boundary / continuity** — inverter reset
   timezone and continuous-increment semantics remain unresolved; counters are
   diagnostic/documented device readings, never fabricated integration.

No production service restart, database migration, configuration edit,
acquisition change, physical control action, commit, push, tag or deployment is
part of this presentation implementation.
