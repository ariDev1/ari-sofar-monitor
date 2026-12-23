# Labor Self-use phase-active-power, P1/P2/headroom, LOAD/EPS and ARI comparison — 2026-12-22

**Device / evidence:** `inverter_lab` (Labor, V112351 / protocol 01.08) preserved
2026-12-22 Self-use R/C/capacitor bundle, compared with preserved ARI
(`inverter_home`, V120005 / protocol 01.36) windows.
**Mode:** Self-use (`0x1110 = 0`) at Labor, constant throughout the preserved
experiment; ARI comparison includes verified Self-use zero-PV windows and
separately labelled Passive zero-PV windows.
**Scope:** read-only analysis of preserved private evidence and already
extracted official firmware binaries. No device, gateway, production service,
configuration, firmware, electrical wiring, capacitor or load change was made.
No new experiment was performed.

> **Evidence boundary.** Raw rows, raw register words, firmware binaries and
> disassembly listings remain outside Git under `.private-evidence/`. The
> Labor bundle SHA-256 manifest was verified before analysis. Sanitized plots
> generated from that bundle are in
> [`assets/labor-selfuse-rc-load-20261222/`](assets/labor-selfuse-rc-load-20261222/).
> This report and its reusable tools contain no serial numbers, credentials,
> network addresses, private configuration or raw capture files. All times
> are UTC unless marked Vienna local (CET = UTC+1 on 2026-12-22/19).

The main internal-regulation report is
[`ari-labor-internal-power-regulation-dc-bus.md`](ari-labor-internal-power-regulation-dc-bus.md),
with the new summary addendum in its §9.20. The earlier experiment report is
[`labor-selfuse-rc-load-experiment-20261222.md`](labor-selfuse-rc-load-experiment-20261222.md).

## 1. Executive findings

1. **The four Labor conditions are clearly separated in synchronized
   per-phase telemetry.** With phase active power treated as a
   mask-unsupported diagnostic field (AC capability mask
   `0x0000C318630C613F`; bits for `0x048F/049A/04A5` clear):
   * baseline capacitor-connected: inverter phase means **−14.83 / −5.34 /
     +10.17 W** (spread 25.0 W), battery +28.4 W, PCC current 6.86 A;
   * Phase A capacitors off/no loads: **+15.11 / +13.62 / +15.96 W**
     (spread 4.0 W), battery −38.3 W, PCC current 0.33 A;
   * Phase B three nominal 40 W bulbs, capacitors off: **+53.83 / +54.10 /
     +59.34 W** (spread 7.8 W), battery −158.4 W, PCC current 0.31 A, but
     LOAD/EPS reports **3 × 30 W = 90 W**;
   * Phase C capacitors reconnected/no bulbs: **+25.06 / −74.98 / −9.52 W**
     (spread **100.0 W**), battery **+77.7 W**, inverter total **−59.6 W**,
     PCC current **7.45 A**, LOAD/EPS reports **110/10/40–50 = 160–170 W**.
2. **Reconnect transition order:** PCC current jumps first (detected
   11:21:26.005–11:21:27.826 UTC; 12:21:26.005–12:21:27.826 Vienna);
   battery first becomes positive at 11:21:28.402 (12:21:28.402); LOAD/EPS
   first nonzero at 11:21:28.402 and ≥160 W at 11:21:29.330; mixed inverter
   phase signs (`L1>0, L2<0`) appear at 11:21:29.330; battery exceeds +20 W
   and overshoots +200 W at 11:21:31.343; full `L1>0,L2<0,L3<0` pattern is
   present from 11:21:34.346 and is stable in the guarded Phase C window from
   11:21:35.826.
3. **LOAD/EPS `3 × 30 W` is not a direct load meter.** V112 DM builds the
   three LOAD/EPS phase fields from 500-sample-averaged, per-phase-absolute
   P2 values (`p3B7@12/14/16` × `max(p35F@1c,1)`, `f32toi32`), the ARM parser
   divides each 32-bit field by 10 with truncation and sums the truncated
   phase words for `0x0504`. Each raw word 3 therefore represents a true
   P2-derived phase average in `[30, 40) W`; the 90 W reported total is the
   sum of the three already-truncated words. Three values near 40 W can thus
   accompany the observed ~120 W inverter/battery step. LOAD/EPS is a
   reporting/display path, not a direct resistive load measurement and not a
   Self-use control input.
4. **Correct P1/P2 and headroom distinction:**
   * `P1_i` is the signed CLA phase product `V1_i × I1_i` (window-averaged);
     it maps to inverter telemetry `0x0485/048F/049A/04A5`.
   * `P2_i` is a second internal ADC product set `V2_i × I2_i`, not CHINT and
     not proven to be LOAD/EPS or net grid power. V120 retains signed
     `P2_i = (1/N)Σ p2_i(k)`; **V112 applies `absf32` to the window sum of
     each phase before scaling**, so `P2_i(V112) = |(1/N)Σ p2_i(k)|`.
   * Main corrected phases are `P1_i − P2_i + CAN corrections` (V120) and
     `P1_i − |P2_i|` (V112). V112 therefore uses **sum of per-phase absolute
     P2** in its corrected total, whereas V120 uses **signed sum P2**.
   * Headroom `H` uses **P1 totals**, not P2: V120 `0x89952` uses the
     0.059-filtered signed `ΣP1_i`; V112 `0x8AAC5` uses raw
     `|ΣP1_i|`. Neither traced aggregate computes `Σ|P1_i|`.
   * For measured Phase C means `(+25.06, −74.98, −9.52) W`, `ΣP1 = −59.44 W`,
     so V120 and V112 headroom expressions differ by **39.63 W** whenever the
     10 W floor is inactive. With a synthetic ceiling `L = 400 W`, both are
     non-binding (`H120 = 153.15 W`, `H112 = 113.52 W` vs max residual 74.98 W
     and spread 100.04 W). The conditional non-binding thresholds are
     **L ≥ 240.68 W (V120)** and **L ≥ 359.56 W (V112)**; the runtime ceiling
     is not observed. The difference is real static arithmetic but not shown
     to cause the Phase C operating point.
5. **Self-use mode 0 and Passive share the DS battery law.** V112 mode-0
   ARM handler `0x159C` writes `Gdes=0, Bup=+Pmax, Blo=−Pmax`; V120 `0x1574`
   does the same by default, with a conditional branch in which a raw
   `inv_total − pcc_total + ext_gen` expression (minus an internal threshold)
   caps the negative bound. Both send the same ARM→DS `B2/00` schedule frame
   as Passive and reach the same DS regulation pair `0x88507` / `0x87BA5`.
   The ARM Passive mode-3 handler and Modbus `0x1187` schedule write path are
   bypassed in Self-use; the DS controller, helper/factor and allocator are
   shared.
6. **ARI zero-PV connected-capacitor Self-use windows exist and differ in
   sign.** From the preserved 2026-12-19 production snapshot:
   * ARI Self-use zero-PV **08:47:40.965–08:51:55.069 UTC** (255 cycles):
     battery **−63.88 W**, inverter **+75.80 W**, LOAD/EPS 171.77 W, PCC
     current 7.68 A, phase powers +41.33/−28.39/+60.55 W.
   * ARI Self-use zero-PV **09:25:02.794–10:03:45.484 UTC** (2298 cycles):
     battery **−51.67 W**, inverter **+73.93 W**, LOAD/EPS 171.05 W, system
     load 75.41 W, PCC current 7.69 A, phase powers
     +28.59/−23.90/+68.11 W, residual +22.26 W.
   * Labor Phase C has similar connected-capacitor PCC current (7.45 A) and
     LOAD/EPS magnitude (161 W), but **opposite battery (+77.67 W) and
     inverter (−59.64 W) signs**, a different phase mix, and system load 0 W.
   Thus zero-PV Self-use with connected capacitors is **not unique** to the
   Labor charging point; Passive-mode ARI windows are not substituted for
   this comparison. Hidden plant/converter state and V120/V112 differences
   remain unresolved.
7. **Viewer cannot reproduce Labor Self-use Phase C at ARI via supported
   commands.** The Viewer can read/display all channels and has restricted
   commands for mode 0/3/4, Passive schedule `0x1187/6`, remote power block,
   feed-in limitation and remote on/off. It cannot switch capacitors/loads,
   write a Self-use schedule, change V120 firmware to V112, or use a signed
   per-phase active setpoint; Unbalanced Support `0x1038` is not physically
   commissioned (one write rejected `0x04`). Passive mode 3 changes the
   operating mode and uses a user schedule, so it is not a reproduction of
   V112 Self-use. No speculative regulation or setting change is proposed.

## 2. Evidence provenance, preservation and capability masks

The Labor analysis consumed the preserved bundle
`experiment-20261222T112700Z-labor-selfuse-rc-load` (2,726 cycles, 146,785
measurement rows, 24,125 blocks, 265 auxiliary snapshots, 623 auxiliary
blocks, 613 auxiliary values, 12 system log events). `SHA256SUMS` verified.
All 2,726 cycles were communication successes; the stable condition sample
counts are baseline 298, Phase A 47, Phase B 183, Phase C 249. Raw words,
timestamps and missing samples were preserved; no values were imputed.

**Capability masks (raw words, all cycles identical within kind):**

| Block/mask | Raw words | 64-bit value | Supported / unsupported consequence |
|---|---|---|---|
| AC block `0x0480/4` | `[0, 49944, 25356, 24895]` | `0x0000C318630C613F` | `0x0485` inverter total, `0x0488` PCC total, `0x0493/049E/04A9` PCC phases, `0x04AE` external generation, `0x04AF` system load supported; **`0x048F/049A/04A5` inverter phase active power unsupported** |
| LOAD mask `0x0500/4` | `[0, 0, 7196, 7327]` | `0x000000001C1C1C9F` | `0x0504` LOAD total and `0x050C/0514/051C` LOAD phases supported |

The Viewer/API annotates mask-unsupported phase active power as
`diagnostic_display` with basis
`diagnostic_mask_unsupported_phase_active_power`
(`src/ari_sofar/capability.py`, `src/ari_sofar/derived.py`). In this report
those phase values are retained and compared because they are the exact
firmware-populated DM P1 phase fields, but they are **not** treated as
independently validated phase metering. The LOAD/EPS mask bits are set, but
the supported LOAD/EPS fields are still P2-derived reporting values, not an
independent load meter.

## 3. Synchronized per-phase conditions and transition reconstruction

### 3.1 Detected transitions (UTC and Vienna local)

| Event | Detected interval UTC | Detected interval Vienna local (CET) | Midpoint UTC / local |
|---|---|---|---|
| Capacitors disconnected | 11:16:26.989–11:16:28.986 | 12:16:26.989–12:16:28.986 | 11:16:27.988 / 12:16:27.988 |
| Bulbs connected | 11:17:59.264–11:18:00.255 | 12:17:59.264–12:18:00.255 | 11:17:59.759 / 12:17:59.759 |
| Bulbs removed | 11:21:11.051–11:21:12.041 | 12:21:11.051–12:21:12.041 | 11:21:11.546 / 12:21:11.546 |
| Capacitors reconnected | 11:21:26.005–11:21:27.826 | 12:21:26.005–12:21:27.826 | 11:21:26.915 / 12:21:26.915 |

Reconnect substeps (cycle completion timestamps; Modbus block offsets are
sub-second and sequential):

| Time UTC | Time local (CET) | Observation |
|---|---|---|
| 11:21:28.402 | 12:21:28.402 | First positive battery (+10 W); PCC current already ~7.0 A; LOAD/EPS first nonzero 60 W (raw `[4,0,2]`); inverter total still +50 W |
| 11:21:29.330 | 12:21:29.330 | Mixed inverter phase signs (+60, −50, 0 W); LOAD/EPS 160 W (raw `[11,1,4]`); system load `0x04AF` falls to 0 |
| 11:21:31.343 | 12:21:31.343 | Battery +200 W overshoot; inverter phase values (+50, −50, +10 W) |
| 11:21:32.333 | 12:21:32.333 | Inverter total −140 W; phases (0, −100, −30 W) |
| 11:21:34.346 | 12:21:34.346 | First full `L1>0, L2<0, L3<0` cycle (+10, −90, −20 W) |
| 11:21:35.826 | 12:21:35.826 | Start of guarded stable Phase C window |

### 3.2 Per-phase stable-condition statistics

Inverter phase values are decoded from 10 W registers and are mask-unsupported
as independent measurements; signs are preserved. Standard deviations are in
the companion JSON/CSV output.

| Metric | Baseline pre-5 min | Phase A | Phase B | Phase C |
|---|---:|---:|---:|---:|
| n cycles | 298 | 47 | 183 | 249 |
| Inverter P L1 mean (W) | −14.83 | +15.11 | +53.83 | +25.06 |
| Inverter P L2 mean (W) | −5.34 | +13.62 | +54.10 | −74.98 |
| Inverter P L3 mean (W) | +10.17 | +15.96 | +59.34 | −9.52 |
| Inverter total mean (W) | −10.81 | +56.81 | +177.16 | −59.64 |
| Phase spread `max−min` mean (W) | 25.00 | 4.04 | 7.81 | 100.04 |
| Signed phase sum mean (W) | −10.00 | +44.68 | +167.27 | −59.44 |
| Sum of absolute phase means (W) | 30.47 | 44.68 | 167.27 | 109.56 |
| Total − phase-sum mean (W) | −0.81 | +12.13 | +9.89 | −0.20 |
| Negative-phase counts L1/L2/L3 | 285/147/1 of 298 | 0/0/0 | 0/0/0 | 0/249/179 of 249 |
| LOAD/EPS reported L1/L2/L3 (W) | 52.48/70.60/70.00 | 0/0/0 | 30/30/30 | 110/10/41.08 |
| LOAD/EPS reported total (W) | 193.05 | 0 | 90 | 161.08 |
| LOAD raw word histogram L1/L2/L3 | 5–6 / 7–8 / 7 | 0/0/0 | 3/3/3 | 11 / 1 / 4–5 |
| LOAD total raw word | 19–20 | 0 | 9 | 16–17 |
| PCC current L1/L2/L3 mean (A) | 6.92/6.76/6.91 | 0.32/0.31/0.36 | 0.30/0.28/0.34 | 7.50/7.55/7.29 |
| PCC active total (W) | −0.64 | −0.21 | +0.44 | +0.56 |
| Battery P register / V×I (W) | +28.36 / +31.12 | −38.30 / −40.36 | −158.42 / −161.42 | +77.67 / +80.36 |
| System load `0x04AF` (W) | 0.67 | 57.23 | 176.72 | 0.00 |
| Residual `P_bat+P_inv−P_pv` (W) | +17.55 | +18.51 | +18.74 | +18.03 |

The `total − phase-sum` offset in Phase A/B (+12.1/+9.9 W) is consistent
with independent quantization: each positive phase field truncates downward
by up to 10 W (mean ~5 W each), while the separately built total field
truncates once; the sum of three truncated positive phases can therefore sit
several to ~15 W below the total. Conversely the signed Phase C phases and
total mostly cancel quantization errors (−0.20 W mean difference). The
columns `Σ|P_i|` and `|ΣP_i|` are distinct: Phase C has `Σ|P_i| ≈ 109.6 W`
but `|ΣP_i| ≈ 59.4 W`; baseline has `Σ|P_i| ≈ 30.5 W` but `|ΣP_i| ≈ 10.0 W`.
The firmware headroom equations do **not** consume `Σ|P1_i|`.

Plots: [inverter per-phase active power](assets/labor-selfuse-rc-load-20261222/05_inverter_phase_active_power.svg),
[LOAD/EPS reported phases/total](assets/labor-selfuse-rc-load-20261222/06_load_eps_phase_reporting.svg),
[Phase C reconnect transition](assets/labor-selfuse-rc-load-20261222/07_phase_c_reconnect_transition.svg),
[Labor vs ARI zero-PV Self-use comparison](assets/labor-selfuse-rc-load-20261222/08_labor_vs_ari_zero_pv_selfuse.svg).

## 4. P1/P2 measurement equations, aggregates and headroom

### 4.1 Physical measurement groups and equations

Both P1 and P2 are internal DM/CLA active-power products, not Modbus/CHINT
register values:

* `P1_i` is built from internal ADC voltage/current group 1 (`V1_i × I1_i`)
  and mapped to inverter telemetry total `0x0485` and phases
  `0x048F/049A/04A5`. It is signed in both firmware variants.
* `P2_i` is built from a **separate** internal ADC acquisition/calibration
  group (`V2_i × I2_i`). The stripped image gives no symbol or board-net
  proof whether that group is an internal grid current, LOAD/EPS-side current,
  or the dedicated CT input (System A); it is not the external CHINT digital
  meter (System B) path. Manual topology distinguishes dedicated CT input
  (System A), external CHINT meter + CTs (System B), and internal grid/load
  current sensors; static evidence does not justify assigning P2 to one of
  those physical nets. `P2_i`, like P1, can be mixed with other slot data in
  the p17 accumulators described below.
* **V120:** `P2_i = (1/N) Σ_k p2_i(k)` (signed). Main corrected path:
  `X_i = P1_i − P2_i + CAN31_i − CAN33_i`.
* **V112:** `P2_i = |(1/N) Σ_k p2_i(k)|` (verified `absf32` on each phase
  before scaling at `0x89C9A/0x89C9C/0x89C9E`). Main corrected path:
  `X_i = P1_i − |P2_i|`; CAN terms enter downstream nodes rather than this
  corrected-phase block (§9.13.5).
* In both variants the main path calls shared slot accumulator
  `0x90663` (V120) / `0x8FEFA` (V112), which adds the clamped PCC bias
  `K` (`pf@06/0C`, ±300.224 W) as `K/3` per phase and as `K` total, and sums
  the two meter slots. The same accumulators are also called by meter-parser
  paths with decoded phase powers (`p17@24/26/28/2A` V112,
  `p17@26/28/2A/2C` V120). Therefore runtime `p17` fields are a slot-summed
  combination of internal corrected values and any meter-slot contribution;
  slot selector state, call order and any nonzero runtime `K` are not captured
  by Modbus telemetry. The preserved `0x1069` raw reads are zero/unsupported,
  which does not prove runtime `K=0`.

### 4.2 Aggregate naming correction

Earlier exploratory text sometimes called a configured ceiling “P1” and
called P2 a single DM-local total. This report reserves **P1_i/P2_i** for the
CLA per-phase products and uses `L`/`m`/`d` for limits. The exact aggregate
distinctions are:

| Aggregate | Where used | V120 | V112 |
|---|---|---|---|
| `Σ P1_i` (signed) | P1 total/reporting, headroom input | yes (then 0.059 low-pass for headroom) | yes (raw; then absolute value for headroom) |
| `|Σ P1_i|` | Headroom input | no | yes |
| `Σ |P1_i|` | Traced aggregates | not found | not found |
| `Σ P2_i` (signed) | Corrected total and grid-side limit helper | yes | no |
| `Σ |P2_i|` | Corrected total, LOAD reporting, grid-side limit helper | signed P2 (can cancel); LOAD applies per-phase max(0) in builder | yes (per-phase abs before sum) |

A second downstream grid-limit helper (`0x934D7` V120 / `0x92C51` V112) uses
P2 phase sums in `L = min(1.100110054·d, max(m−S,0))`: V120 `S` is signed
sum P2; V112 `S` is `Σ|P2_i|`. This is separate from the phase-residual
headroom `H` in `0x89952/0x8AAC5`, which uses P1 totals.

### 4.3 Headroom under Phase C and V112/V120 difference

The two verified headroom expressions are:

```
V120 0x89952:
  L120 = min(p1B@0e, p1C@10)
  Pterm120 = LPF_0.059(signed ΣP1_i)   [steady-state = ΣP1_i]
  H120 = max((L120 − Pterm120)/3, 10 W)

V112 0x8AAC5:
  L112 = min(p1B@0c, p1C@12)
  Pterm112 = |ΣP1_i| (raw signed sum wrapped in absf32)
  H112 = max((L112 − Pterm112)/3, 10 W)
```

The phase residual inputs are floored to magnitude ≥10 W preserving sign
(zero becomes −10 W) before max-abs/spread scaling; both variants compare
residual max-abs and spread against `H`. V120 also contains a separate
negative-direction ratio branch not reduced to a simple scalar here.

Using the measured Phase C P1 register means `(+25.06, −74.98, −9.52) W`
(`ΣP1 = −59.44 W`, floor max-abs 74.98 W, floor spread 100.04 W):

| Synthetic ceiling L (W) | H120 (W) | H112 (W) | H120−H112 (W) | H120 binds? | H112 binds? |
|---:|---:|---:|---:|---|---|
| 0 | 19.81 | 10.00 | 9.81 | yes | yes |
| 100 | 53.15 | 13.52 | 39.63 | yes | yes |
| 200 | 86.48 | 46.85 | 39.63 | spread yes | yes |
| 400 | 153.15 | 113.52 | 39.63 | **no** | **no** |
| 2,000 | 686.48 | 646.85 | 39.63 | no | no |
| 16,000 | 5,353.15 | 5,313.52 | 39.63 | no | no |
| 40,000 | 13,353.15 | 13,313.52 | 39.63 | no | no |

The ceiling `L` is not observed in Modbus telemetry. Both residual tests are
non-binding for `L ≥ 240.68 W` (V120) and `L ≥ 359.56 W` (V112). For likely
kW-class mode ceilings (e.g. branch `m = 16,000` or `40,000` in the common
descriptor table), the 39.63 W V112/V120 arithmetic difference is **not
binding** at the measured Phase C residual spread. Only if runtime `L` were
below ~0.24–0.36 kW would the difference alter scaling; that cannot be
resolved from preserved telemetry. This headroom path is also a phase
residual/current scaling path, not a direct DS battery-charge setpoint.

## 5. LOAD/EPS provenance and control participation

### 5.1 Firmware path

* **V120 DM** builder `0x88174`/`0x882FC..0x8834E` reads 500-sample-averaged
  P2 phase accumulators (`p3B7@18/1A/1C`) plus correction fields
  `p3B7@1E/20/22`, applies `max(0, …)`, scales by 0.1 and truncates with
  `f32toi16`. ARM type-2 parser `0x25CC8` stores the frame phase words at
  `0x04001760+0x18/0x28/0x38` (response structure base `0x04001768`).
* **V112 DM** builder `0x87804`/later (`0x87999..0x87A41`) reads the
  500-sample-averaged P2-derived phase fields `p3B7@12/14/16`, multiplies by
  `max(p35F@1c,1)` (helper `0x93953`), converts with `f32toi32`, and ARM
  type-2 parser `0x24824` (`0x24952..0x249C4`) divides each 32-bit field by
  10 and stores to `0x04002E68+0x18/0x28/0x38` (response structure base
  `0x04002E70`).
* **Total:** both ARM parsers compute `0x0504` as the 16-bit sum of the three
  raw phase words (V120 `0x25F56..0x25F5A`; V112 `0x24B54..0x24B5A`), not an
  independent load sensor.
* **Response/display only:** ARM response builders `0x201A0` (V120) /
  `0x1ED9C` (V112) copy the LOAD/EPS structure into `0x0500` block responses;
  formatting/display routines (`0x9466/0x94B6/0x9506` V120 and relocated V112
  equivalents) read the phase fields for presentation. No call from ARM mode
  0 Self-use (`0x1574/0x159C`) or from the DS regulation pair
  (`0x87BA5/0x88507`) reads these LOAD/EPS fields. V120 mode 0 reads only the
  telemetry struct totals at offsets `+0x0a` (`0x0485`), `+0x10` (`0x0488`)
  and `+0x5c` (`0x04AE`).

### 5.2 Reconciling the observed words

| Phase B | raw L1/L2/L3 | raw total | Reported total | Interpretation |
|---|---:|---:|---:|---|
| observed (183/183 cycles) | 3 / 3 / 3 | 9 | 90 W | Each P2-derived phase average lies in `[30,40) W`; total is 90 W after truncating each phase first. True values near 40 W produce the observed ~120 W inverter/battery step; exact hidden P2 values are not recoverable. |

| Phase C | raw L1/L2/L3 | raw total | Reported total | Interpretation |
|---|---:|---:|---:|---|
| observed (249 cycles) | 11 / 1 / 4 or 5 | 16 or 17 | 160 or 170 W (mean 161.08) | L1 `[110,120)`, L2 `[10,20)`, L3 `[40,50)` or `[50,60)` W. These are unsigned, clamped/averaged P2-derived words, not signed phase powers and not the physical load. |

During transitions and a few refresh cycles, `0x0504` can differ from the sum
of the separately read phase blocks: **20 of 2,725 cycles** in the bundle
(mostly pre-window/refresh transitions; two in stable Phase C:
11:24:13.328 `[11,1,4]` total raw 17; 11:25:36.328 `[11,1,5]` total raw 16).
The block read order is `load_mask`, `load_total`, `load_l1`, `load_l2`,
`load_l3`; if the DM frame refreshes between reads, the total and phase words
come from adjacent frames. This is a transport/refresh artifact, not a
different firmware total formula. A synthetic mixed-sign P2 vector also shows
the V112/V120 reporting difference: negative P2 is clamped to zero in the
V120 builder but rectified by V112 `absf32` before reporting (`+30 W` for
synthetic −35 W). This sign loss can therefore produce nonzero LOAD/EPS
reporting under capacitive/mixed-sign conditions without corresponding real
resistive load.

## 6. Self-use mode 0, shared DS law and per-phase control paths

### 6.1 ARM mode-0 schedule construction

* **V112 `0x159C`:** writes record `+0 = +Pmax`, `+4 = −Pmax`,
  `+8 = 0` (Gdes), clears dirty flags and sets the schedule-dirty byte. The
  dispatcher (`0x3580C`) calls frame builder `0x37A90`/sender `0x2E248`,
  emitting the same `B2/00` payload shape as Passive mode 3.
* **V120 `0x1574`:** defaults to the same symmetric record using Pmax helper
  `0x4875C` (V112 analog `0x46534`). If
  `((byte[0x20014228+0x6a] >> 3) & 0xf) == 3` and
  `halfword[0x2001429c+6] == 0`, it computes:
  ```
  t = raw_inverter_total(0x0485) − raw_pcc_total(0x0488)
      + raw_external_generation(0x04AE)
  [if 32-bit t+0x13 wraps, t := 0]
  avail = max(0, t − dword[0x20014228+0x4e])
  Blo   = −min(Pmax, avail)     # avail==0 gives Blo=0, not −Pmax
  ```
  Bup remains `+Pmax`, Gdes remains 0. The addresses/field physical identities
  and unit scaling of the config/status/threshold fields and Pmax helper are
  not symbol-proven; this branch is a conditional V120-only static path, not
  evidence that it was active in Labor (a V112 device) or in any historical
  ARI window. **Follow-up 2026-12-23:** exact gates (`0x20014292` nibble==3
  and `0x200142A2`/`0x4051`==0 default disabled), threshold source/units,
  discharge-cap effect and historical/current activation are resolved in
  [`selfuse-conditional-branch-0x15a2-20261223.md`](selfuse-conditional-branch-0x15a2-20261223.md).
* In both variants the ARM Passive mode-3 handler (`0x2730C` V120 /
  `0x26968` V112) and the `0x1187` Modbus schedule-write path are **bypassed**
  in Self-use. The dispatcher emits a schedule frame directly from the
  mode-0-generated record.

### 6.2 What is shared with Passive, and what Self-use changes

| Path | Self-use mode 0 | Passive mode 3 | Evidence |
|---|---|---|---|
| ARM schedule source | `±Pmax`, Gdes=0; V120 optional conditional charge cap | User `Gdes/Blo/Bup` from `0x1187/6` | ARM static handlers |
| ARM→DS frame | Same `B2/00` 20-byte schedule frame | Same frame | Dispatchers/builders/parsers |
| DS schedule handler | `0x8C5E8` / `0x8DC73` | same | DS parser `0x8DAE5`/`0x8D716` |
| DS regulation law | `0x87BA5` / `0x88507` | same | shared functions; no separate Self-use DS law found |
| DS helper/factor/allocator | `0x8AF8C`/`0x8C6FE`/`0x876AA` (V120); `0x8AF50`/`0x8C3DC`/`0x87BEB` (V112) | same | shared |
| Mode-specific effect | symmetric bounds unless V120 conditional cap | positive `Blo` (e.g. +50 W) can force a charge floor regardless of negative feedback; exact response remains stateful | static handler + offline model |

In the offline model with synthetic identical feedback:
* symmetric mode-0 schedule `(Gdes=0, Blo=−400, Bup=+400)` gives `final_arg=0`
  for zero feedback, whereas Passive `(0,50,400)` gives −50 W (charge-side
  lower bound) in both variants;
* with synthetic `(x=−60, y=−220)`, mode-0 `final_arg` is +380 W (V120) vs
  +320 W (V112), while Passive clamps both to −50 W. These are model-output
  comparisons under explicit synthetic inputs, not physical battery-power
  predictions; signs of `final_arg`/helper are model conventions verified
  against the Passive experiments.

### 6.3 Per-phase feedback, aggregate demand and converter requests

* **DM/CLA AC-side path (runs in all modes, independent of mode 0):** P1/P2
  products and corrected phases feed the headroom/residual block
  (`0x89952`/`0x8AAC5`) producing phase residual/current references
  `page3E3@00/04/08`; the grid-limit helper produces `page1C@14/16`, converted
  by `0x8E11D`/`0x8DAAD` to phase current bounds in `page7` references and
  then to the AC current-control/ePWM6–11 compare chain
  (`0x98E79..0x989C5` V120 with relocated V112 equivalents). This is the
  verified static route for per-phase AC current references and aggregate
  grid-side limits.
* **PCC/inter-aggregate reporting:** CHINT meter decode and internal corrected
  values share the p17 slot accumulators; p45A/0x0493/0x049E/0x04A9 remain a
  mixed, 10 W-quantized reporting path, not a direct DS 3B7 regulation input.
* **Battery/DC-DC side:** DS regulation produces `final_arg`; allocator
  `0x876AA`/`0x87BEB` writes `3CF@26/28` (V120) / `3CE@26/28` (V112) and
  per-channel state-3/4 records; downstream DS current references and ePWM1–5/7
  converter stages implement the battery converter request. The exact mapping
  from channel records to individual physical converter legs/PWM compares is
  not symbolically proven.
* **Import/export and charge/discharge direction:** DS feedback `3B7@00` (`x`,
  total P1+CAN correction) and `3B7@02` (`y`, corrected total) plus hidden
  `3BD@16/@18`, packet flags and targets determine the bounded command;
  `final_arg` sign selects charge-side vs discharge-side allocator limits.
  Self-use symmetric `±Pmax` permits both directions; V120's conditional
  branch can only reduce the negative-side bound. The observed Labor Phase C
  charging point is therefore not produced by a distinct Self-use DS law; it
  arises under the shared DS law with hidden feedback/slot/flag state,
  converter/plant dynamics and measurement quantization. The P1/P2 sign-loss
  arithmetic alone does not determine it.
* **Unbalanced Support / per-phase control:** the DM per-phase current loop
  exists (above), but no direct consumer of ARM `0x1038` was found in the
  audited DS `0x87BA5/0x88507` or DM limit routines; both sites store
  `0x1038=1`, one ARI write attempt failed with exception `0x04`, and effective
  per-phase support remains unverified. LOAD/EPS signed fields are not an
  actuation input; no writable per-phase active-power setpoint exists in the
  reviewed protocol/Viewer inventory.
* **LOAD/EPS:** reporting/display only; the `3 × 30 W` value is explained by
  P2-derived 10 W truncation and phase-sum construction, and does not
  participate in the Self-use or DS control law.

## 7. Offline simulation extension

`research/models/simulate_ds_passive.py --self-use` now adds deterministic
models of:

* `p1_p2_phase_model` (V120 signed P2 vs V112 per-phase abs P2; separate
  `ΣP`, `|ΣP|`, `Σ|P|` aggregates);
* `headroom_model` (V120 filtered signed `ΣP1` vs V112 `|ΣP1|`, 10 W floor,
  max-abs/spread non-binding tests, Phase C conditional ceilings);
* `load_eps_phase_word`/`load_eps_registers` (V120 max(0)/f16 truncation,
  V112 abs/f32toi32/÷10 truncation, ARM phase-sum total);
* `selfuse_mode0_schedule` (V112 symmetric record; V120 conditional bound);
* shared DS-law comparison of mode-0 symmetric bounds vs Passive
  `0/50/400` under identical synthetic feedback tuples.

The model uses only verified equations and explicit synthetic scenarios; the
only measured inputs are explicitly labelled reported Labor Phase C phase
means and do not substitute for hidden P2/flags. Deterministic expected output
is `research/models/expected/selfuse_output.txt`; focused invariant tests are
in `research/models/test_selfuse_invariants.py`. No fitted constants or
physical validation are claimed.

## 8. ARI comparison search (zero-PV, connected capacitors, Self-use)

All preserved ARI datasets under `.private-evidence/` were searched for
verified mode + zero-PV windows using the same synchronized CSV/auxiliary
scanner (`analyze_selfuse_phase_asymmetry.py`). Mode observations were grouped
only across same-mode gaps ≤90 s; zero-PV segments required every included
cycle to have `pv1_power + pv2_power ≤ 0.1 W`; 5 s edges were guarded and no
values were interpolated.

| Preserved ARI dataset | Verified zero-PV windows | Mode | Use in comparison |
|---|---|---|---|
| `experiment-20261219T102453Z-production-snapshot` | 08:47:40.965–08:51:55.069 (255 cycles) | Self-use (0) | **Matched comparison** |
| same | 09:25:02.794–10:03:45.484 (2298 cycles) | Self-use (0) | **Matched comparison** |
| same | 08:52:18.860–09:24:35.709 (2463 cycles) | Passive (3) | Separate limitation; never substituted for Self-use |
| same | 10:04:11.784–10:25:02.264 (1555 cycles) | Passive (3) | Separate limitation |
| `experiment-20261219T085229Z-090729Z` | 08:52:41.282–09:07:17.552 (1122 cycles) | Passive (3), schedule changes inside | Confirms ARI zero-PV Passive experiments exist; not Self-use |
| `experiment-20261219T144857Z-state-dependent-passive` | Passive windows 09:09–09:24, 10:04–10:57, 10:59–11:03 (wider export) | Passive (3) | Its 14:49 and 15:08 Self-use phases have PV ≈179–191 W (not zero-PV) and were rejected by the zero-PV filter |

### 8.1 Matched zero-PV Self-use window statistics

| Metric (mean unless noted) | ARI Self-use early (255) | ARI Self-use long (2298) | Labor Phase C (249) |
|---|---:|---:|---:|
| UTC window | 08:47:40.965–08:51:55.069 | 09:25:02.794–10:03:45.484 | 11:21:35.826–11:25:44.333 (Dec 22) |
| Vienna local | 09:47:40.965–09:51:55.069 | 10:25:02.794–11:03:45.484 | 12:21:35.826–12:25:44.333 |
| PV total | 0 | 0 | 0 |
| Battery P (W) | **−63.88** (negative 182/255) | **−51.67** (negative 1552/2298) | **+77.67** (positive 249/249) |
| Battery V×I residual P (W) | +10.46 | +20.74 | +20.72 |
| Inverter total (W) | **+75.80** | **+73.93** | **−59.64** |
| Inverter L1 / L2 / L3 (W) | +41.33 / −28.39 / +60.55 | +28.59 / −23.90 / +68.11 | +25.06 / −74.98 / −9.52 |
| LOAD/EPS total (W) | 171.77 | 171.05 | 161.08 |
| System load `0x04AF` (W) | 79.69 | 75.41 | 0.00 |
| PCC current mean (A) | 7.683 | 7.690 | 7.446 |
| PCC active total (W) | −0.39 | −0.27 | +0.56 |
| Residual `P_bat+P_inv−P_pv` (W) | +11.92 | **+22.26** | +18.03 |
| DC-bus voltage mean (V) | 673.25 | 671.04 | 692.21 |

**Interpretation and limits.** ARI has verified zero-PV Self-use
connected-capacitor windows with high PCC current and LOAD/EPS reporting
similar to Labor, but its battery is predominantly discharging and inverter
total is positive, while Labor Phase C is charging with negative inverter
total. The ARI long window's battery-minus-Labor-C difference is −129.3 W and
inverter difference +133.6 W. LOAD/EPS magnitude is not the discriminator
(171 W ARI vs 161 W Labor); system-load/PCC reporting differs (ARI `0x04AF`
~75 W vs Labor 0 W, consistent with the earlier PCC/system-load partition),
and V120 vs V112 firmware differs in P2 sign, headroom and DS law. Neither
firmware variant's simple capacitor-presence state alone explains the sign
difference; hidden plant/converter/feedback states and measurement boundaries
remain unresolved. The Passive ARI windows (including the 08:52–09:07
schedule experiment) are preserved as separate evidence but are **not**
substituted for Self-use.

## 9. Viewer feasibility and recommendation

| Capability | Viewer / supported command status | Can reproduce Labor Phase C at ARI? |
|---|---|---|
| Read/display per-phase and aggregate telemetry | Supported; phase active power is mask-unsupported diagnostic display | Observation only |
| Self-use mode 0 | Mode selection supported; internal `±Pmax` schedule not user-writable; no schedule register path for Self-use | No: cannot set a custom Self-use operating point |
| Passive mode 3 + `0x1187/6` schedule | Restricted supported command path (requires explicit owner write authorization); mode 3 changes control semantics; behavior is stateful and historically non-repeatable | No: different mode/law; not a Self-use reproduction |
| Capacitors/loads/electrical wiring | Not a Modbus/Viewer command; physical electrical intervention | No |
| Firmware V120 ↔ V112 | No supported command; production firmware migration out of scope | No |
| Signed per-phase active-power setpoint / Unbalanced Support | No verified per-phase actuation register; `0x1038` write rejected once `0x04` and not physically commissioned | No |
| Remote power block / feed-in limitation / remote on/off | Restricted supported scopes | No authority over capacitor state or Self-use P1/P2 sign-loss behavior; do not propose speculative setting sweeps |

**Recommendation:** keep ARI/Labor production operation read-only. Viewer can
record/compare ARI Self-use zero-PV windows if they occur naturally and can
display the diagnostic phase/LOAD/PCC channels with their mask/provenance
warnings. Do not attempt to reproduce Labor Phase C at ARI via Passive or
power-limit writes; that would change the mode and is not equivalent. If a
future controlled comparison is separately authorized, use matched read-only
monitoring with independent calibrated 3-phase AC and DC battery meters and
explicit capacitor/load-state logging, not speculative firmware/register
changes.

## 10. Evidence classification and remaining unknowns

* **Verified static:** P1/P2 CLA equations and V112 `absf32` on per-phase P2
  window sums; V120/V112 corrected-phase and headroom equations; separate
  `ΣP`, `|ΣP|`, `Σ|P|` usage; P2->LOAD/EPS builder/parser/ARM-sum path; LOAD
  reporting-only references; ARM mode-0 schedule records and V120 conditional
  branch; ARM→DS `B2/00` frame; shared DS regulation/helper/allocator; no
  direct `0x1038` DS consumer; capability mask bits.
* **Verified measured arithmetic:** Labor per-phase means/spreads/raw words;
  LOAD `3×30` and Phase C raw bins; total/phase-sum offsets and the 20
  sequential-read exceptions; transition timestamps and onset order; ARI
  zero-PV Self-use/Passive window search and statistics; ARI-vs-Labor
  opposite-sign comparison.
* **Unproven / unavailable:** exact physical board net of P2 (System A
  direct CT vs internal grid/load current vs another AC sensing point);
  runtime P2_i, p17 slot occupancy/order and `K` bias; V120 config/status/
  threshold identities and Pmax scaling; runtime `3B7/3BD/3C4/3C5/3C6/3DF/
  3DE/3E8/3E9` states; physical channel/PWM mapping; causal uniqueness of
  Labor Phase C charging vs ARI discharging; independent calibrated energy
  balance at either site; exact runtime headroom ceiling `L`.

## 11. Reproduction

```bash
# Deterministic offline model and tests
python3 research/models/simulate_ds_passive.py --self-use
python3 research/models/test_selfuse_invariants.py

# Full focused research validation (includes private-evidence analyzers if present)
bash research/verify_research.sh --all

# Optional direct analyzer invocation over preserved private evidence:
python3 research/measurement/analyze_selfuse_phase_asymmetry.py \
  --evidence-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load \
  --output-dir /tmp/selfuse-analysis \
  --ari-snapshot .private-evidence/experiment-20261219T102453Z-production-snapshot
```
