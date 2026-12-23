# ARI supported-command control authority for Labor's zero-PV capacitor-connected positive-charging operating point — 2026-12-22

**Devices / evidence:** all preserved ARI (`inverter_home`, V120005 / protocol
01.36) physical-control history and time-series evidence from 2026-12-18..21,
plus the preserved 2026-12-22 Labor (`inverter_lab`, V112351 / protocol 01.08)
capacitor-only Self-use reference. **Scope:** read-only analysis of preserved
private evidence; no device, gateway, service, configuration, firmware,
electrical wiring, capacitor or load change and no new experiment. Raw
evidence stays outside Git; sanitized deterministic plots are in
[`assets/ari-control-authority-20261222/`](assets/ari-control-authority-20261222/).

Authoritative derivation and evidence-classification details are in §9.21 of
[`ari-labor-internal-power-regulation-dc-bus.md`](ari-labor-internal-power-regulation-dc-bus.md).
Reusable offline analyzer: `research/measurement/analyze_control_authority.py`;
synthetic tests: `research/measurement/test_control_authority.py`.

> **§9.27 addendum (2026-12-22):** The missing zero-PV post-trigger Gdes
> sensitivity is now measured by the preserved manual sessions (latest manual
> evidence bundle, 14:34–18:23 UTC; 10 session/Blo/load-matched post-trigger
> groups, 25 intervals with Gdes span ≥100 W). At fixed Blo/Bup=400, battery
> power remained exactly Blo-locked (slope **0.0000 W/W**) across Gdes
> −500…+154 W; within-group inverter slope was +0.0069±0.0091 W/W and raw PCC
> slope +0.0044±0.0096 W/W (both consistent with zero/no practical effect;
> Gdes ±150 W produced ≤~4 W PCC scatter, large negative −412/−500 W at Blo=50
> gave ~−7…−10 W scatter within the 10 W register quantisation/residual
> scatter). Gdes did not lift output off the Blo floor toward Bup; Bup itself
> was not varied post-trigger in this evidence. A zero-PV Gdes sweep at
> Blo=150/100/180/90/50 reproduces the coupled scalar law (battery ≈ Blo, raw
> PCC ≈ −(~52–60 + ~1.0·Blo)); post-trigger Gdes is therefore not an
> independent grid/charge axis at reported-telemetry level in tested local
> states. Q/PF tests in 17:41–17:46 UTC were on a zero-PV reported Self-use
> state and reproduced reported reactive/PF shifts without a clean active-grid
> axis; active output-limit raw 0/10 also did not zero inverter output in that
> state. The earlier §9.22 classification B (missing post-trigger Gdes
> experiment) is superseded for Gdes by these measurements; **Bup post-trigger
> zero-PV and synchronized independent calibrated AC/PCC + DC metering remain
> unmeasured**, so the physical energy-balance limitation remains. See
> [preset removal, latest experiments and adaptive EMS §9.27](preset-removal-latest-experiments-and-adaptive-ems-20261222.md).

## Result: **C — demonstrably insufficient**

ARI's existing supported/documented commands do **not** provide independent
control authority to set positive battery charging and reported/physical grid
exchange independently at zero PV. The only robust supported active direction
is Passive `Blo`, which is state/history-gated and moves battery, inverter AC
and reported PCC together (≈ +1 : −1 : −1 W per W of charge). `Gdes` shows no
measurable local active effect; `Bup` is unidentified/nonbinding in the tested
range; `Q`/`PF` strongly change reactive current/phase currents (PV-reported
only) but have no verified active DS-law path and nonmonotonic/confounded
active changes with no zero-PV experiment. No zero-PV ARI command state
combines positive battery charging with near-zero reported PCC.

## Evidence boundary and inventory

* Control-audit SQLite: 80 sessions (43 ARI restored, 35 ARI preparation-only,
  2 Labor restored), 335 physical-command rows, 333 applied physical writes all
  `write_acknowledged_readback_verified` with immediate FC03 readback match
  true (333/333), 31 refused audit events (no transmission). ARI commands:
  Dec17 61, Dec18 98, Dec19 63, Dec20 98, Dec21 8 (plus Labor Dec21 7). No
  Dec22 ARI command/bundle exists.
* Original-state replay over all applied writes/restores has 0 mismatches
  against captured originals for both devices. Auxiliary polling corroborates
  schedule/mode/flags in 50/55 covered Dec19 checks and 7/8 Dec21 checks; the
  six unverified checks are final schedule restores superseded by immediate
  mode restore before the next poll (FC03 readback was still verified).
* Preserved time series: Dec19 ARI 16,465 unique deduplicated cycles
  (08:23:39–15:11:28 UTC, 0 value conflicts) and Dec21 20:10–20:46 UTC
  (2,462 ARI + 2,256 Labor cycles). Dec18 and Dec20 have **only command-time
  pre-write snapshots** (267 ARI snapshots), no settled pre/post windows.
* Reported PV interface power is treated as a condition (zero vs nonzero
  telemetry, ~180–220 W when nonzero, including night snapshots; not asserted
  solar irradiance). All Dec18/20 and Dec21 ARI commands report nonzero PV;
  zero-PV ARI control sweeps exist only on Dec19.
* **No contemporaneous independent calibrated AC/PCC or DC battery meter,
  native CHINT capture or Emonio recording exists for Dec18–22.** The prior
  Dec14 Emonio summary is non-contemporaneous (raw CSV absent) and is not used
  to validate these points. All numeric quantities are inverter-reported unless
  stated otherwise.
* Sign conventions: battery positive = charging; inverter AC positive =
  output/discharge; raw PCC active follows the raw SOFAR register/decoder sign
  (**positive export, negative import**). Snapshot normalized import-positive
  `metrics.pcc_total_w` is converted once by −1 in the analyzer/CSV.

## Key reconstructed operating points

| Window UTC (2026-12-19 unless marked) | Setting / class | n | Bat W | Inv AC W | Raw PCC W | LOAD/EPS W | `0x04AF` W | PCC L1/L2/L3 A | Residual P W |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|
| 08:47:35–08:52:05 | Self-use 0 early, zero PV | 261 | −63.72 | +76.51 | −0.15 | 171.72 | 79.85 | 7.62/7.77/7.67 | +12.80 |
| 09:24:51–10:03:58 | Self-use 0 long, zero PV | 2313 | −51.76 | +73.79 | −0.42 | 171.08 | 75.37 | 7.50/7.84/7.73 | +22.02 |
| 08:52:29–09:00:01 | Passive `0/50/400`, pre-trigger, zero PV | 579 | +10.79 | +7.37 | −55.20 | 171.99 | 62.47 | 7.55/7.80/7.76 | +18.17 |
| 09:02:00–09:24:49 | Passive `0/100/400`, pre-trigger, zero PV | 1736 | +9.26 | +9.12 | −53.59 | 165.18 | 62.76 | 7.32/8.05/7.50 | +18.38 |
| 10:12:39–10:13:20 | Passive `0/320/400`, triggered, zero PV | 46 | +320.0 | −306.30 | −377.17 | 177.39 | 70.00 | 7.65/7.87/7.88 | +13.70 |
| 10:13:33–10:14:01 | Passive `0/66/400`, triggered, zero PV | 27 | +69.26 | −56.30 | −131.48 | 180.00 | 74.44 | 7.63/7.82/7.87 | +12.96 |
| 10:14:01–10:57:47 | Passive `0/50/400`, triggered, zero PV | 3283 | +50.00 | −32.17 | −104.24 | 174.99 | 72.08 | 7.62/7.81/7.76 | +17.83 |
| 10:59:38–11:04:01 | Passive `0/330/400` then repeat `0/50/400`, zero PV | 17+299 | +330.0 / +50.0 | −305.29 / −30.87 | −380.00 / −103.78 | 180 / 178.46 | 75.29 / 72.91 | 7.72/7.82/7.72 and 7.67/7.80/7.76 | +24.71 / +19.13 |
| 2026-12-21 20:27:30–20:44:57 | Passive Blo 200→110→150→170→120, **PV1 ~182–191 W** | 22/100/9/16/1190 | 200.91/110/150/170/120 | −31.36/+65.8/+20.0/+10.0/+63.24 | −105.0/−0.20/−40.0/−48.75/−4.17 | 175/179/180/180/168 | 82.3/66.0/60.0/58.8/67.4 | ~7.5–7.9 | — |
| 2026-12-22 11:21:35–11:25:44 | Labor Phase C capacitor-only reference, zero PV | 249 | **+77.67** (V×I +80.35) | **−59.64** | **+0.56** | 161.08 | 0 | 7.50/7.55/7.29 | +18.03 |

The four ARI zero-PV Self-use runs (two long plus two short restored
fragments) all discharge the battery with the inverter outputting, while
showing near-zero reported PCC; Passive positive charging appears only after
the historical `Blo=320` trigger and always imports increasing raw PCC power.
Near-zero PCC with positive charging appears in ARI Dec21 only because
reported PV1 is ~190 W and is excluded from the zero-PV model. Labor Phase C
lies outside the ARI zero-PV Passive branch and has opposite battery/inverter
signs; independent physical metering is absent.

## Supported sensitivity matrix and rank

Inputs Gdes/Blo/Bup (W) and Q raw; outputs reported battery P, inverter AC P,
raw PCC P. Zero-PV Passive matched sweeps:

| Input | Battery P | Inverter AC P | Raw PCC P | Assessment |
|---|---|---|---|---|
| Gdes | +0.00173 `[−0.0499,+0.0533]` | −0.00165 `[−0.0066,+0.0033]` | +0.00294 `[−0.0528,+0.0587]` | Zero-PV pre-trigger Blo=30, Gdes −53..400 W; all 95% CIs include 0. PV-supported Blo=200 Gdes −100..+100 W: battery slope 0, inverter −0.0045, PCC +0.0125 (CIs include 0). |
| Blo | +0.99612 `[+0.9836,+1.0086]` | −0.98645 `[−1.0353,−0.9376]` | −0.98874 `[−1.0420,−0.9355]` | Six triggered zero-PV windows Blo 50–330 W; R² 0.9985–0.9999; state-conditional, not memoryless (pre-trigger Blo=50/100 gave ~8–13 W vs +50 W after trigger). |
| Bup | not identified | not identified | not identified | PV-supported pairs at Bup 200–400 W nonbinding; ±5.8 W pair contrasts smaller than 17.5 W same-setting repeat drift; no zero-PV isolated Bup test. |
| Q raw | unsupported as zero-PV active Jacobian | unsupported | unsupported | PV-supported full-scale ±1000 raw vs Q=0: Δbat −119.5/−154.7 W, Δinv +43.9/−27.8 W, Δraw PCC +7.1/+8.4 W (within ~10 W quant); strong reactive/current authority below. |

Gdes+Blo 3×2 point-estimate singular values are **1.71550 and 0.0037768**
(condition number **454.2**, point rank 2); all Gdes 95% CIs include zero and
magnitudes are ~0.1–0.3% of Blo. Uncertainty-aware **robust active rank = 1**;
with Bup and Q unsupported the full four-input active matrix is
rank-deficient. The single robust direction couples battery charging,
inverter AC and raw PCC, so independent charge-vs-grid authority is absent.

## Reused Q/PF evidence (no new Q/PF experiments)

Dec19 fixed flags=3 Q windows (PV1 ~190–200 W):

| Q raw | Bat W | Inv AC W | Raw PCC W | Inv reactive var | Inv currents L1/L2/L3 A | PCC currents L1/L2/L3 A | PF reported |
|---:|---:|---:|---:|---:|---|---|---:|
| 0 | +86.84 | +82.63 | −11.05 | 0.0 | 1.11/1.33/1.34 | 7.46/7.75/7.79 | −1.000 |
| −1000 | −32.61 | +126.52 | −3.91 | +8996.5 | 12.08/11.96/12.03 | 20.47/20.90/21.00 | −0.014 |
| +1000 | −67.83 | +54.78 | −2.61 | −9000.0 | 14.46/14.66/14.70 | 6.17/5.94/6.01 | +0.0097 |

* Q command reads back exactly (flags=3) and maps to reported inverter reactive
  with **sign inversion and ~10 var per raw unit, clipping at ±9000 var**
  (25 snapshot/time-series pairs; median ratio −9.99, range −10.0..−8.997).
* Q strongly redistributes phase currents (PCC L1 7.46→20.47→6.17 A; inverter
  L1 1.11→12.08→14.46 A), consistent with physical reactive current adding to/
  cancelling the delta-capacitor current vector. It does not provide a clean
  active command: reported inverter AC stays positive output and raw PCC stays
  near zero within 10 W quantization, while reported battery shifts negative
  at both Q signs and residual degrades to −106/−203 W. Dec18/20 snapshot Q
  sequences (e.g. `aaf4cc04`, `ab61efd9`) show inconsistent active responses
  confounded by time/PV/load/mode state. Without independent DC/AC metering,
  physical active change vs internal estimate coupling vs meter phase-angle/CT
  error at high reactive current is unresolved; prior non-contemporaneous
  ~90–109 W/degree scale shows meter phase error is material but cannot be
  fitted here. Q is not claimed to be meter-only or physical-active-only.
* PF mode is not equivalent to Q mode: PF snapshots (flags6/7, PF raw
  98/−5/−50/−100) show inverter reactive only −80..+140 var; Dec19 PF=−5
  reports total PF −0.70 with reactive mean −107 var and is confounded by
  concurrent feed-in limit. Semantics/scale remain unresolved.
* Active export/import limits (flag bit0) were tested only at 50–100% while
  observed |inverter active| stayed ≤170 W in limit states (far from binding;
  no clipping authority). Feed-in limits were exercised only with reported
  PV>0 (concurrent PV/load/state changes); no zero-PV test. Remote on/off raw
  0 at Dec19 08:26 verified battery 0 W/inverter 0 W/PV 0 W (operational stop
  only, not charging/grid control). Internal runtime active/reactive limit
  states are unobserved; ±9000 var clipping is only an observable reactive
  ceiling.

## Reachable-region model and plots

Model is a union of observed branches, not a memoryless controller:

* Triggered zero-PV Passive (Blo 50–330 W): battery `≈1.23+0.9961·Blo`;
  raw PCC `≈−57.51−0.9928·P_bat`; inverter AC `≈16.16−0.9904·P_bat`; residual
  ~+14..+25 W. Supported band ±max(10 W LSB, 1.96·residual scatter) is
  reported-telemetry uncertainty, not physical-meter uncertainty.
* Pre-trigger zero-PV Passive cluster (15 windows, Blo 15–136 W, Gdes
  −53..+400 W): battery 1.82–20.0 W (mean 8.98), raw PCC −58.71..−50.61 W
  (mean −54.07); history-gated.
* Zero-PV Self-use (4 runs): battery −63.7..−35.9 W, inverter +63.7..+76.5 W,
  raw PCC −11.3..−0.15 W with 7.5–7.9 A PCC phase currents; near-zero PCC
  only with discharging battery.
* Labor Phase C reference: battery +77.67 W, inverter −59.64 W, raw PCC
  +0.56 W, PCC currents 7.50/7.55/7.29 A, residual +18.03 W, PV 0.
* Unsupported/extrapolated: zero-PV battery>0 with |raw PCC|≤10 W (0 ARI
  observations), Blo/battery>330 W, positive-battery Self-use, zero-PV
  Q/PF/Gdes active decoupling, Bup below operating charge, and any independent
  physical energy-balance claim without calibrated meters.

Plots:
[reachable region](assets/ari-control-authority-20261222/01_battery_vs_reported_pcc_reachable_region.svg),
[sensitivity matrix/rank](assets/ari-control-authority-20261222/02_control_authority_sensitivity_matrix.svg),
[Q-step active power/currents](assets/ari-control-authority-20261222/03_q_step_active_power_and_currents.svg).

## Exact limitation and next evidence

No supported command gives independent two-axis authority over charging and
grid exchange at zero PV. Passive `Blo` is scalar and coupled (and
state-gated); `Gdes` is ineffective in tested local states; `Bup` is
nonbinding/unidentified; `Q`/`PF` are reactive/current controls with no
verified active DS-law consumer and nonmonotonic/confounded active telemetry;
active limits/feed-in are nonbinding or PV-confounded; no signed per-phase
active setpoint exists in the supported commands. V120→V112 firmware is a
fixed control-law/measurement-boundary difference, not a command authority or
physical energy-balance fix. No bounded external controller is proposed.

The missing piece for any physical claim is a synchronized independent
calibrated 3-phase AC/PCC (+ native CHINT) and DC battery shunt measurement
during an already-occurring zero-PV charging window. A zero-PV Q/PF step would
only test the untraced reactive/measurement interaction and is not a
substitute for a missing active/grid command axis.

## Reproduction

```bash
python3 research/measurement/analyze_control_authority.py \
  --evidence-root .private-evidence --output-dir /tmp/control-authority
python3 research/measurement/test_control_authority.py
bash research/verify_research.sh --all
```
