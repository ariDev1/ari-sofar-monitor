# V120005 vs V112351 DS regulation sign regions, internal variables and external control options

Status: 2026-12-23, read-only offline firmware, model and preserved-evidence
investigation on branch `research/external-energy-management`, following
commit `16c60b8`. No Modbus write, inverter/gateway configuration change,
firmware modification/deployment, service restart, electrical change or
DC-supply removal was performed.

> **Current-baseline note (operator confirmation, 2026-12-23):** the temporary
> 200 W external DC supply was **physically disconnected** for the
> capacitor-only experiments, including the 20:31 UTC observation. The current
> ARI baseline is external DC supply physically disconnected, zero PV input,
> delta capacitors connected to AC LOAD, normal grid-connected operation. The
> DC-supported windows in this report are preserved historical evidence only;
> do not assume the former supply is connected in future investigations.

This report follows the completed P1/P2/headroom/0x15A2 work and does not
repeat it. It extends:

- [V120005 Self-use conditional branch 0x15A2](selfuse-conditional-branch-0x15a2-20261223.md)
- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md) §9.12–§9.20
- [Labor Self-use phase control and matched ARI zero-PV comparison](labor-selfuse-phase-control-and-ari-comparison-20261222.md)

Reusable offline analyzer: `research/measurement/analyze_ds_regulation_regions.py`;
synthetic test: `research/measurement/test_ds_regulation_regions.py`.

**Evidence classes used below.** *Firmware-proven static:* instruction-level
model equations, field addresses, packet mappings, helper/factor branches and
clamps already verified in the cited dossier and re-checked against
`research/models/simulate_ds_passive.py`. *Synthetic model:* closed-form and
grid results below use explicitly synthetic internal feedback; they are not
measured ARI/Labor internal states and are not physical power predictions.
*Physically measured/reported:* preserved ARI/Labor telemetry windows are
reported-register values unless marked independent metering; historical
zero-PV and historical DC-supported windows are kept separate. *Unproven:*
runtime `3B7/3BD/3C4/3C5/3C6` values, hidden flags/channel states, DS pass rate
and physical mapping from `final_arg` to delivered battery watts.

## 1. Executive findings

1. **The 70/441 points split into 40 strict sign reversals and 30 boundary
   zero-vs-nonzero cases.** Under the baseline synthetic conditions used by
   the earlier scan (identical feedback, zero `3BD`/packet offsets, default
   flags, scale state zero, Self-use symmetric bounds), the DS laws reduce
   exactly to
   `V120 = clamp(x - 2y, -Pmax, +Pmax)` and
   `V112 = clamp(2(x - y), -Pmax, +Pmax)`,
   where `x=3B7@00`, `y=3B7@02`. Strict opposite directions occur exactly when
   `x` is strictly between `y` and `2y`, equivalently `1 < x/y < 2` for
   `y != 0`; that is **40/441 (9.07%)** points (20 each direction). The other
   **30/441 (6.80%)** are boundary points `x=y` (20 points: V112 zero, V120
   nonzero) or `x=2y` (10 points: V120 zero, V112 nonzero). All 70 have
   `x != 0`; with the same `x,y` the raw output difference is exactly `-x`.
2. **The sign divergence is caused by a coefficient/offset-recurrence
   asymmetry in the DS feedback path, not by absolute-power processing,
   per-phase logic, filtering or hysteresis in these 70 steady-state points.**
   Under the baseline, the V120 offset/base path includes `x` once while V112
   uses `x` twice; both use `-2y`. Absolute `P2` processing is in DM upstream
   and changes the `y` input in real operation; filtering/hysteresis/clamps
   change transients and branch latches, not this baseline sign condition.
3. **Internal variables are DS-local RAM state, only partly reconstructible
   from Modbus telemetry.** `3B7@00` (`x`) has a direct reported counterpart
   class in `0x0485` inverter total (same P1+CAN source class and 10 W
   quantisation, subject to frame timing and DS internal overwrites). `3B7@02`
   (`y`) depends on unexposed internal `P2_i`, CAN correction and `K` (`0x1069`);
   `3B7@06/@08` and `3BD@16/@18` are unexposed; `3B7@08` is identically zero
   in V112. `3C4`, `3C5`, `3C6` packet/flag/ramp/control state is not in
   Modbus telemetry; only the scheduled `Gdes/Blo/Bup` inputs are known from
   readback, and even those are ARM configuration rather than DS RAM proof.
4. **Historical ARI and Labor lie on opposite signs of the `x` proxy, so
   opposite battery directions do not by themselves prove the 70-point law
   divergence.** Preserved historical ARI zero-PV Self-use has inverter total
   `x` proxy mean `+73.9 W` (battery `-51.7 W`, discharge), while Labor
   zero-PV Self-use Phase C has inverter total mean `-59.6 W` (battery
   `+77.7 W`, charge). Under either law, at `y=0` the output sign simply
   follows the sign of `x`; the two units' measured `x` signs are already
   opposite. The strict-divergence region at ARI's positive `x` would make
   V120 charge while V112 discharges — the opposite of observed ARI discharge
   direction — whereas at Labor's negative `x` it would make V120 discharge
   and V112 charge. The missing `y` (and hidden states) prevents assigning
   either historical window uniquely to a strict-divergence point.
5. **Passive mode 3 with a positive `Blo` is the verified supported way to
   force the charge-side region on V120.** In the synthetic 441-point sweep,
   `Gdes=0, Blo=100, Bup=400` returned negative/charge-side `final_arg` in
   `[-400,-100] W` for **all** grid points in both variants (likewise
   `Blo=50/200`), independent of the Self-use sign-divergence boundary when
   the default helper branch applies. Physical preserved evidence already
   shows Passive `0/200/400` gives exactly `+200.00 W` battery on current
   DC-supported ARI and `0/50/400` gives `+44.33 W` on Labor. Hidden
   pre-trigger/history/channel state can still defeat `Blo` (ARI historical
   zero-PV S1/S2), so closed-loop verification and independent metering remain
   necessary.
6. **External EMS can reproduce the observable V112 charging behaviour on
   V120 functionally, not the V112 internal law.** Mode 3 Passive plus
   reviewed `Blo/Bup` (and optionally positive `Gdes` above the lower-bound
   threshold) is a supported external control surface; the controller cannot
   set `3B7/3BD/3C4/3C5/3C6`, select the V112 DS law, or reproduce V112
   `3B7@26` residual/DM-limit behaviour without firmware change. Do not write
   `0x4051`/`0x4052`, `0x1069` or unsupported reactive/Q/UBS paths to chase
   this. V112351 migration remains NO-GO.

## 2. Exact mathematics of the 70 operating points

### 2.1 Closed form under the synthetic baseline

The baseline scan in
`research/measurement/analyze_selfuse_conditional_branch.py` fixes:
Self-use symmetric bounds `Blo=-Pmax`, `Bup=+Pmax` (`Pmax=10000 W`),
`Gdes=P4=P5=0`, zero feedback `z=w=b=c=0`, zero packet offsets `3C4@28=0`
(V120) / `3C4@20=0` (V112), default flags, and `scale_3e=0`. With steady
input `x=3B7@00`, `y=3B7@02` and the helper/factor nonbinding, the equations
collapse to:

```text
V120: f30 = y, Q = (y - x), R24 = Q, base = R24 + x = y,
      R1e = base = y, arg = R24 + R1e = 2y - x,
      final_arg = -arg = clamp(x - 2y, -Pmax, +Pmax)

V112: f2c = y, Q = (y - x), R20 = Q, base = F14 = R20 = y - x,
      arg = R20 + F14 = 2(y - x),
      final_arg = -arg = clamp(2(x - y), -Pmax, +Pmax)
```

The synthetic grid is `x,y in {-200,-180,...,+200}` (21×21 = 441 points).
The model matches these closed forms in **441/441** points (0 mismatches),
and the sign difference count is exactly **70/441 = 15.873%**.

### 2.2 Exact sign and region conditions

Write `raw120 = x - 2y` and `raw112 = 2(x - y)`. For `Pmax > 0` the symmetric
clamp preserves the sign of any nonzero raw value. Therefore:

- `sign(raw120)` differs from `sign(raw112)` iff
  `(x - 2y)(2(x - y)) < 0` or exactly one expression is zero.
- **Strict opposite regulation directions:** `(x - 2y)(x - y) < 0`,
  equivalently `x` is strictly between `y` and `2y`, or **`1 < x/y < 2`
  with `y != 0`**.
  - For `y > 0`: `y < x < 2y` → V120 raw negative (charge side), V112 raw
    positive (discharge side). Example `(x,y)=(60,40)`: V120 `-20`,
    V112 `+40`.
  - For `y < 0`: `2y < x < y` → V120 raw positive (discharge side), V112 raw
    negative (charge side). Example `(x,y)=(-60,-40)`: V120 `+20`,
    V112 `-40`.
- **Boundary cases (one zero):**
  - `x = y != 0` → V112 zero; V120 `-y` nonzero (20 grid points: 10 with
    `y>0` V120 charge, 10 with `y<0` V120 discharge).
  - `x = 2y != 0` → V120 zero; V112 `2y` nonzero (10 grid points: 5 with
    `y>0` V112 discharge, 5 with `y<0` V112 charge).
  - `x=y=0` → both zero (not in the 70).
- Table of the 70 grid points by sign pair `(sign V120, sign V112)`:

| Sign pair | Grid points | Region / direction |
|---|---:|---|
| `(+1,-1)` | 20 | strict, `y<0`, `2y<x<y`: V120 discharge, V112 charge |
| `(-1,+1)` | 20 | strict, `y>0`, `y<x<2y`: V120 charge, V112 discharge |
| `(+1,0)` | 10 | boundary `x=y<0`: V120 discharge, V112 zero |
| `(-1,0)` | 10 | boundary `x=y>0`: V120 charge, V112 zero |
| `(0,-1)` | 5 | boundary `x=2y<0`: V120 zero, V112 charge |
| `(0,+1)` | 5 | boundary `x=2y>0`: V120 zero, V112 discharge |

Thus **40/441 (9.07%) are strict opposite-direction points and 30/441
(6.80%) are zero-vs-nonzero points**. The earlier "70/441 opposite" wording
must be read as sign-status difference; only 40 are strict opposite signs.

### 2.3 General baseline with nonzero offset terms

Keeping zero scale but restoring `b=3BD@16`, `e=3C4@28` (V120) /
`E=3C4@20` (V112), and base target `Z=Gdes+Hbase` (`Hbase=3C2@14` V120 /
`3C2@30` V112; not the helper-output bound), the same steady algebra gives:

```text
V120 final_arg = clamp(x - 2y - b - e - 2Z, -Pmax, +Pmax)
V112 final_arg = clamp(2x - 2y - b - 2E - 2Z, -Pmax, +Pmax)
raw difference  = -x - e + 2E
```

This is verified in the zero-scale model for `b` (`final_arg` shifts by
`-b` in both variants). With nonzero scale `3E6/3E5@08`, the `R1e/F14`
recursions accumulate `0.01057*A3C` per pass until their `base±scale`
clamps, so hidden `scale`, helper flags, factor and counters shift the
boundaries further; no static Modbus readback exposes them. The exact
70-point condition above therefore describes the **synthetic baseline**;
runtime boundaries can be displaced substantially by unobserved state.

### 2.4 Why the difference is not absolute/per-phase/filtering/hysteresis

- **Absolute power (`absf32`):** V112 DM applies `absf32` to each
  window-accumulated `P2_i` phase sum before scaling; V120 retains signed
  `P2_i`. This changes the **input** `y` in real operation (and headroom/DM
  limits/reporting), but the 70-point comparison supplies identical `x,y`
  to both laws with zero `b,c,z,w`; the sign divergence is already present
  from the DS offset recurrence. No `absf32` instruction is in the DS
  regulation functions.
- **Per-phase regulation:** the DS laws consume scalar totals `x,y,z,w` and
  scalar helper sums `b,c`; per-phase processing lives in DM upstream (P1/P2
  phases, headroom, LOAD/EPS) and in downstream allocator/channel records.
  Per-phase differences can move the plant into/out of regions by changing
  `x,y,3BD`, but do not cause these scalar 70-point signs.
- **Filtering:** V120 `f30/f32` and V112 `f2c` are linear 0.05 one-pole
  filters. With constant synthetic feedback they reach the same input-driven
  steady states; with zero feedback all are zero. They change transient
  response and branch timing, not the closed-form steady sign condition.
- **Hysteresis/dwell/counters/factor:** the 500/600-pass branches, `F26`,
  `Z` selection, factor `±0.002` and helper bounds can latch state or clamp
  output in real operation, and ARI historical state dependence proves they
  matter dynamically. In the 441-point baseline `P4=P5=0`, default helper
  source, factor bypass and nonbinding bounds make them inactive at steady
  state; they do not create the `x-2y` versus `2x-2y` coefficient difference.

## 3. Origin, physical meaning, units and update mechanisms of `3B7`, `3BD`, `3C4`, `3C5`, `3C6`

All are **DS-local C28x RAM pages/word offsets**, not documented HYD Modbus
registers. They are volatile (no user NVM), reset/initialised by DS startup
`0x89CB3` V120 / `0x89BC8` V112, and updated by DM→DS `0x4D03` mailbox
packets and DS internal state/feedback functions. Physical labels beyond the
verified arithmetic are inferences (marked **inferred**).

### 3.1 `3B7` — DS power/feedback page

| Field | Verified source/formula | Units / quantisation | Update mechanism / physical meaning |
|---|---|---|---|
| `3B7@00` `x` | V120 `10*i16(0.1*(p17@22+p25A@18))`; V112 `10*i16(0.1*(p17@20+p35F@34))` (`0x4D03` mode-0 word `0x11`; parser `0x88B02`/`0x88B0B`) | W, signed, 10 W truncation | DM mode-0 builder each cycle; **inferred** total internal inverter AC active power (CLA signed P1 phases) + CAN correction. DS internal `888F9`/`88731` can also write feedback fields. |
| `3B7@02` `y` | V120 `10*i16(0.1*p17@2C)`; V112 `10*i16(0.1*p17@2A)` (word `0x12`) | W, signed, 10 W truncation | **Inferred** net corrected inverter/grid-side power: `P1 - P2 + CAN31 - CAN33 + K` (V112 `P2_i=|...|`; `K`=clamped `0x1069` PCC bias ±300.224 W). Updated DM mode-0; `K`/CAN/P2 not exposed. |
| `3B7@06` `z` | V120 `10*i16(0.1*p17@2E)`; V112 `10*i16(0.1*p17@2C)` (word `0x13`); source `0x92A8E`/`0x92945` three-entry table `0x3F4..0x3F8` accumulating `abs(r0+r1+r2)` | W, signed, 10 W truncation | DM mode-0. **Physical identity unproven**; auxiliary internal three-channel power feedback. Enters V120 `f32` only (through `max(0,z+x-y)`). |
| `3B7@08` `w` | V120 `10*i16(0.1*p17@30)`, `p17@30=pF@38` only if `p19@0B bit2` else 0 (word `0x0E`); **V112 word `0x0E` hardcoded 0** | W, 10 W truncation | DM mode-0; V112 always zero. **Physical identity/gate unproven**; enters V120 `f32` only. |
| Other relevant fields | `@04` V120 mode-3 word `0x1B` used in `Z` alternate branch; `@0A/@0C/@0E` 0.1-scaled, `@10` int16, `@12` uint16; mode-2 writes `@14/@16/@18` V120 or `@10/@12/@14` V112; V120 `@1E` allocator special gate; V112 `@16` special gate, `@24` allocator compare, `@26` residual; V120 `@2C` allocator compare; `@2E/@2F` and V112 `@28/@29` output flags | mixed; residual/limits mainly W-like 10 W | Written by `0x4D03` modes 0/2/3 or DS internal loops; `3B7@26` V112 residual = `b-H` ×1.065 if negative, `F15A` clamp −200, post-code −1.0; V120 `@26` is not this residual (reset/written 25.0 elsewhere). |

### 3.2 `3BD` — DS channel/helper page

`8A502` V120 / `8A40F` V112 combine `p3C1@10/12/14` with
`p3E9/3E8@2C/2E/30`, normalised by `1/count`, into `3BD@10/@12/@14`;
`@0E=0` if `@14==0` else sum; then write `@16` and `@18` from four-channel
helpers. The channel structs are at `0xF440` V120 / `0xF400` V112, value
`0xEF46[i]`, state at `+0x3F`, substate at `+0x3E`.

| Field | Verified helper | Units / sign | Regulation use / update |
|---|---|---|---|
| `3BD@16` `b` | `8EBF7`/`8E8BA`: sum `0xEF46[i]` only for state `1/2` or state `5`+substate `1`, **and value > 0** | inferred W-like, **non-negative** | `Q`, factor replacement/gate (`b` comparisons), post-allocation flags; V112 residual `3B7@26=b-H` and factor/gates. Updated when DS channel/factor processing runs; runtime values unexposed. |
| `3BD@18` `c` | `8F9F0`/`8F704`: sum `0xEF46[i]` for state `3/4` or state `5`+substate `2`, **no sign filter** | inferred W-like, **signed** | V120 `f30=0.05(y-d-c)`; V112 `f2c=0.05(y-c)`. Updated from channel states; physical labels unproven. |
| `3BD@0E/@10/@12/@14` | normalised channel product sums | inferred power-like | intermediate builders feeding `@16/@18`; no direct scalar user input. |

### 3.3 `3C4` — DM→DS packet/feedback and regulation state

V120/V112 addresses are relocated (`@20/@21/@22` vs `@18/@19/@1A` for
mode/enable/count; `@26/@28/@2A` vs `@1E/@20/@22` for packet fields).

| Field | Verified origin/meaning | Units / reset | Update / consumer |
|---|---|---|---|
| `3C4@20/@21/@22` (V112 `@18/@19/@1A`) | mode-0 packet `8F7AB`/`8F152`: enable=`word0x1C & 1`, flag=`(word0x1C>>1)&1`, count=`word0x1D` with 0→1 | flags/count; reset enable=1, count=1 | DM mode-0 packet. Enable switches handler merge/Gdes zeroing, scale branch, helper-arg selection; flag drives hysteresis block; count>1 selects count-scaled branch / `3C4@26` helper alt. |
| `3C4@24` V120 | `LPF 0.059` state updated each DS pass from `R24+R1e` | W-like float, reset 0 | DS regulation; no packet writer; not directly reported. |
| `3C4@26` V120 | mode-0 packet word `0x1E` scaled ×10 into `3C4@26` | W-like, reset 0 | helper argument alternative when `count>1` or `enable=0`; physical source/scale unproven. |
| `3C4@28` V120 / `@20` V112 (`e`/`E`) | mode-0 packet word `0x21` scaled ×10 | W-like, reset 0 | Enters sum target `Q=Z+(y-x)+b+e` in both; V120 also `base=R24+x-b-e`; physical source unproven. |
| `3C4@2A` V120 / `@22` V112 (`d`/V112 storage) | shared getter `p=10*i16(packet word 0x23)`; parser writes both locations | W-like 10 W quant, reset 0 | V120 `f30=0.05(y-d-c)`; V112 `@22` written/stored, no verified direct `88507` use; getter physical meaning unproven. |
| `3C4@1E` V112 / `@1C` V112 | `@1E` packet word `0x1E`; `@1C` accounting written from `R20+F14` (`/count` if enable1 count>1 else ...) | reset 0 | packet/accounting/fallback fields; not reported. |
| `3C4` enable/flag/count and packet fields | not in Modbus telemetry | RAM, overwritten per DM mailbox cycle | Controller can affect branch selection/scale/fallback without any Modbus schedule/readback change. |

### 3.4 `3C5` — flags, per-channel arrays and mode/state

| Field | Verified origin/meaning | Units / reset | Update / consumer |
|---|---|---|---|
| `3C5@22` bits | bit6 set from mode-0 caller `(packet word 0x19 != 0)`; bit7 from command-`0x20` flag word bit8 (and packet paths); bit9 from DS feedback `8B5D2` per-channel state-4/EF00 thresholds; bits13/14 from command flag bits9/10; bit12 in status gate | bit flags; reset zeros key bytes | DS mode/state/packet writers. bit6 sets update divider 50 vs 5; bit7/bit9 switch helper per-channel array path, scale branch and factor force=1. |
| `3C5@1A/@1B` (`F15A`) | command `0x20` flag bits13/14 (and mode/packet paths) | bytes; reset 0 | V120 handler flag-0 target merge; V112 target fallback + residual clamp `min(err,-200)`; physical source unproven. |
| `3C5@1E/@1F` (`F15E`) | command `0x20` flag bits11/12; no inspected periodic ARM builder sets bits 11/12, so likely zero unless another writer changes them | bytes; reset 0 | Nonzero selects helper per-channel `F146/F14E` path (`F146[i]=max(3C5@04*EF00[i],0.001)`), which can ignore/override `Blo`; unproven runtime. |
| `3C5@04`, `@06..@15`, `@17` | per-channel feedback/reference values/count | inferred power-like/arrays; reset defaults | Populate `F146`, channel factor/allocator/grid loops; not Modbus telemetry. |
| `3C5@22@bits` / arrays physical labels | not documented user settings | — | Runtime state cannot be reconstructed from existing Modbus telemetry. |

### 3.5 `3C6` — schedule, ramps and control state

| Field | Verified origin/meaning | Units / reset | Update / consumer |
|---|---|---|---|
| `3C6@00` Gdes | handler `8C5E8`/`8DC73`: V120 enable1 writes Gdes, enable0 writes 0, >1 unchanged; V112 always writes Gdes before branch | signed W, reset 0, no handler clamp | Passive `0x1187/6` Gdes or mode-0 default 0; enters then-current `Z`; readback is ARM config not DS RAM proof. |
| `3C6@02/@04` U/L ramps | V120/V112 targets from handler `Tup/Tlo`; regulation `U,L += 0.7(target-U/L)` each pass | signed W; reset **±22000** (`0x46ABE000/0xC6ABE000`, §9.18 correction; handler clamps ±88000) | Helper default bound source `U/L`; transient reaches input target only over many passes; not directly telemetry. |
| `3C6@06/@08` P4/P5 | handler payload fields 4/5; P4 clamped `[0,88000]`, P5 unclamped; Passive B2/00 sends 0/0 | signed W, reset 0 | Hysteresis/deadband and `Z` branches; populated by other ARM handlers such as Peak Shaving `0x1130` (restricted); no documented user register directly sets them. |
| `3C6@26` F26 | hysteresis latch after >500 consecutive passes in A/B branch; reset 0 | boolean | Helper source `0/0` when nonzero; Passive P4=P5=0 does not set A (V112 A unreachable; V120 effectively unreachable at steady), so typically 0 from reset. |
| `3C6@24/@25`, `3C6@0C` | direction/mode/status bytes and global state updated by `884AF/87390`, `888F9/88731`, mode/state functions | flags/state | Downstream allocator/channel mode logic; not Modbus telemetry. |

## 4. Reconstruction/bounds from existing Modbus telemetry

| Internal quantity | Existing telemetry relation | Reconstructible/bounded? |
|---|---|---|
| `3B7@00` `x` | Reported `0x0485` inverter active total is built from the same total-P1 + CAN correction source class and 10 W word scaling; per-phase P1 is mask-unsupported diagnostic. | **Approximately/best-case exactly reconstructible** at packet boundary from `0x0485` (signed 10 W word), subject to frame timing, CAN/internal `888F9` overwrite and rounding/truncation. Treat as ±one 10 W LSB plus timing uncertainty. |
| `3B7@02` `y` | `P1 - P2_eff + CAN31 - CAN33 + K`; reported PCC is CHINT+p45A chain, reported LOAD/EPS is a rectified/clamped/averaged P2-derived reporting path, neither is internal `P2_i`; `K` (`0x1069`) is 0/unsupported in preserved reads but unverified at runtime. | **Not reconstructible** from existing Modbus telemetry. Only conditional bounds under assumptions (`K≈0`, CAN peers absent, P2 bounded by plant); no point estimate. |
| `3B7@06` `z`, `3B7@08` `w` | `z` from internal three-entry table not exposed; V120 `w` gated internal `pF@38`, V112 `w=0` exact. | `z` unobservable; V112 `w=0` exact; V120 `w` unobservable (likely 0 only if gate clear). |
| `3BD@16` `b` | Positive-filtered sum of four hidden channel `0xEF46` state-1/2/5-1 values; no Modbus register maps to channel struct/state. | **Unobservable**; only exact sign bound `b >= 0`. Magnitude unbounded by telemetry. |
| `3BD@18` `c` | Signed sum over states 3/4/5-2; no telemetry mapping. | **Unobservable**, signed; no useful bound. |
| `3C4@20/@21/@22`, `@26/@28/@2A` etc | DM→DS internal mailbox; reset defaults enable=1/count=1 known, runtime packet overwrites each cycle; not telemetry. | **Unobservable** at runtime. Passive tracking implies enable=1 on tested windows, but not proof for all times/fields. |
| `3C5@22` bits, `F15A`, `F15E`, channel arrays | DS internal flags/arrays from mode/state/feedback; not telemetry. | **Unobservable**; some defaults known (zeros) but packet/feedback can overwrite; hidden branches can mimic or defeat schedule. |
| `3C6@00/@02/@04` | Scheduled Gdes/Blo/Bup readback (`0x1187/6`) gives ARM inputs; DS internal values can differ under enable=0/fallback/transient. | Inputs known for Passive; internal targets/ramps only approximated after settled enable=1 tracking; not directly read back. |
| `3C6@06/@08/@26/@24/@25` | Passive frame sends P4=P5=0; reset F26=0; mode status not exposed. | P4/P5=0 known for Passive `B2/00`; F26 typically 0 from reset/Passive; `@24/@25` unobservable. |

Consequence: only `x` can be approximated from Modbus telemetry; no combination
of existing telemetry reconstructs `y`, `3BD`, `3C4`, `3C5` or the `3C6`
internal state uniquely. Directional bounds from observed battery sign are
conditional on baseline law and hidden flags (Section 5), not hardware
measurements of `y`.

## 5. Supported settings and external conditions influencing the variables

### 5.1 Manufacturer-supported/documented control settings

| Setting | Verified path/effect | Effect on these variables |
|---|---|---|
| Mode `0x1110` (0 Self-use, 3 Passive, 4 Peak Shaving restricted, 1/2 TOU/timed uncommissioned) | ARM dispatcher selects handler/schedule builder | Mode 0 generates symmetric `Blo=-Pmax, Bup=+Pmax` (V112 unconditionally, V120 unless 0x15A2); mode 3 uses explicit `0x1187/6` schedule; mode 4 uses separate P4/P5/threshold logic. Mode 3 bypasses 0x15A2. |
| Passive schedule `0x1187/6` (`Gdes/Blo/Bup`) | ARM→DS B2/00 frame → handler sets `3C6@00` and `3C2` targets; ramps → helper bounds | Directly controls `3C6@00/@02/@04` targets and helper `B_lo/B_up`; positive `Blo` forces charge-side output under default helper; also changes physical plant and hence `3B7/3BD`. No selector of V120/V112 law. |
| `0x1184/2` timeout/action | ARM timeout/watchdog | Mode/restoration behavior only; not a DS regulation selector; runtime semantics not a charge axis. |
| `0x1069` PCC power bias | ARM→DM proto-2 command 0x20 → clamp ±300.224 W → `pf@06/0C`; enters DM `p17` phase/total and reported `p45A`/DM limits; p17@2C feeds `y` via mode-0 if active | Distorts reporting/limits and potentially `y`; not a DS branch selector; preserved reads zero/unsupported; do not write as charge control. |
| `0x106A/2` PCC purchase controls, `0x1038` UBS, `0x1060` PCC meter control, Q/PF `0x1108/9`, active/feed-in limits | No verified DS `87BA5`/`88507` active-law consumer/selector; Q/PF changes reactive/phase current and nonmonotonic reported active; `0x1038`/`0x1060` no traced consumer | No verified deterministic route to move V120 into the V112 sign region; do not use as active charge controller. |
| `0x1105` remote power block / flags | Forwarded to DM; only flag bits 0–2 consumed in audited path; bits3+ not consumed; `0x110C` unsupported | No verified DS active-law selector; SVG bits must not be written. |
| Mode 4 `0x1130/4` thresholds/P4/P5 | Separate ARM handler populates B2 P4/P5; restricted/uncommissioned; not equivalent to V112 Self-use | Could theoretically alter DS branches via P4/P5 but unverified charging benefit, threshold readback/writing gated, not a supported solution. |
| Firmware version (V120005 vs V112351) | Fixed DS law/state map and DM abs/P2 differences; no documented config selector | Only firmware change (currently NO-GO) changes the law directly. |

### 5.2 External operating conditions

- **Electrical plant:** PV/DC input, battery SOC/voltage/current/BMS limits,
  AC load/capacitor topology, grid voltage/frequency/phase angle, reactive/
  capacitive current, DC-bus voltage, temperature and converter/channel
  availability all change P1/P2 ADC products, CAN/peripheral corrections,
  channel states/`0xEF46` and hence `x,y,z,w,b,c` and actual delivered power.
  Labor Phase C's mixed-sign inverter phases and ~7.5 A capacitive current
  demonstrate a plant/phase state that can move the system outside unchanged
  historical ARI conditions.
- **CAN-A parallel peers/corrections:** absent/nominal in standalone ARI/Labor
  (`0x1035=0`), but internal/peripheral correction terms are part of `x,y`;
  not an independent user control.
- **CHINT DTSU666 ratios/wiring/slot readings:** enter DM `p17`/`p45A`
  reporting and DM limits; not a direct `3B7` regulation input except via
  traceable `y` path if active; observed `0x1069=0/unsupported`. Meter ratio
  changes would be a configuration change, not authorized.
- **DS pass rate/processor load/timing:** counters, ramps, filters and
  hysteresis are per DS control pass, not seconds; wall-clock response depends
  on execution cadence and plant/current loop. Not user-configurable.

## 6. Mapping historical ARI/Labor measurements onto model regions

Only `x` has a close reported proxy: reported `inverter_active_power_total`
(`0x0485`) is the same total-P1+CAN source class and signed 10 W word as
`3B7@00`. `y=3B7@02` is not reported. The map below is therefore **conditional**:
it uses measured `x` proxy and observed reported battery direction; it does not
claim measured `y`, `b,c`, flags or physical energy balance.

| Window (classification) | n | Reported battery mean W | `x` proxy mean / min..max W | Observed direction | Conditional baseline mapping |
|---|---:|---:|---|---|---|
| ARI Self-use 08:47, zero-PV historical (V120 mode0) | 256 | **-64.45** | **+75.55** / -90..430 | discharge | V120 discharge needs `y < 37.77 W`; strict divergence interval `(37.77,75.55)` would instead make V120 charge/V112 discharge (opposite observed). At `y=0` projection V120 `+75.5`/V112 `+151.1` both discharge. |
| ARI Self-use 09:25–10:03, zero-PV historical (V120 mode0) | 2299 | **-51.69** | **+73.95** / -70..340 | discharge | V120 discharge needs `y < 36.97 W`; strict divergence `(36.97,73.95)` would make V120 charge/V112 discharge. `x` positive in 2126/2299 cycles. |
| Labor Self-use Phase C 2026-12-22, zero-PV documented means (V112 mode0) | 249 | **+77.67** | **-59.64** | charge | V112 charge needs `y > -59.64 W`; strict divergence interval `(-59.64,-29.82)` would make V120 discharge/V112 charge (matches Labor V112 direction); if `y > -29.82` both charge. At `y=0` projection V120 `-59.64`/V112 `-119.28` both charge. |
| ARI Passive L12 0/50/400, zero-PV historical triggered | 841 | **+50.02** | -34.96 / -60..-20 | charge | Passive bound region: default `final_arg=-Blo=-50` predicts charge-side; matches nominal 50 W magnitude. Not a Self-use divergence test. |
| ARI Passive S1 0/50/400, zero-PV historical pre-trigger | ~577 (documented) | **+10.82** | +7.45 (reconstructed window) | charge | Default Passive `-50` is contradicted by +10.8 W; hidden helper-array/channel/plant state dominates (see §9.18), so default model mapping not justified. |
| Labor Passive 0/50/400, zero-PV 2026-12-21 | 271 | **+44.33** | -34.58 / -50..-20 | charge | Passive bound region; default `-50` nominal, reported 44.33 W with 10 W quantization/derating/plant. Not a Self-use law test. |
| ARI historical DC-supported Passive 0/200/400 | 785 | **+200.00** | -17.01 / -30..0 | charge | Passive explicit bound `final=-200`; actual mode3, branch not executed. PV1 187.82 W is separate DC input; PCC raw -91.73 W. |
| ARI historical DC-supported post-restore Self-use (stored 0/0/0, mode0) | 460 | **+90.59** | **+75.59** / -150..260 | charge (with PV1 193 W) | V120 charge needs `y > 37.79 W`; strict divergence `(37.79,75.59)` would make V120 charge/V112 discharge (consistent with observed V120 charge), whereas `y>75.59` both charge. `y=0` projection `+75.6/+151.3` would discharge, so observed DC-supported charge is not a zero-feedback y=0 state; PV/DC and hidden state affect it. |

Key conclusions from the map:

- **Historical opposite ARI/Labor battery directions already track opposite
  signs of the measured `x` proxy** (+74 W vs -60 W). At `y` near zero, both
  firmware laws output the sign of `x`, so the pair's opposite directions do
  **not** require the 70-point divergence.
- For ARI's historical positive `x`, the strict-divergence region would make
  V120 *charge* while V112 discharges, which contradicts ARI's observed
  discharge; therefore ARI's observed direction, if governed by the baseline
  law without hidden state, implies `y < x/2` (common discharge region), not
  the 70-point region.
- For Labor's negative `x`, the strict-divergence region would make V120
  discharge and V112 charge, which does match Labor's observed direction, but
  the observation only requires `y > x`; it cannot distinguish the divergence
  region `x<y<x/2` from the common charge region `y>x/2`.
- Current DC-supported Self-use is **not historical zero-PV**: PV1 ~193 W is
  present; its charging direction is consistent with either `y>37.8` in the
  V120 divergence region or `y>75.6` common charge region plus hidden/PV plant
  effects. It cannot be used as a zero-PV causality proof.
- Passive positive-`Blo` windows are **bound-dominated** and match charge-side
  behavior without needing Self-use sign regions; ARI pre-trigger S1 is the
  counterexample showing hidden state can still suppress physical delivery.

## 7. Supported control combinations and external EMS reproduction

### 7.1 Passive schedule forcing the charge-side region

In the synthetic 441-point sweep (default flags, zero feedback, nonbinding
helper bounds except schedule):

| Schedule | V120 final_arg range | V112 final_arg range | Charge-side guarantee |
|---|---:|---:|---|
| Self-use symmetric ±10000 | -600..+600 | -800..+800 | none; sign varies |
| Passive `Blo=50/Bup=400` | -400..-50 | -400..-50 | all negative (charge side) |
| Passive `Blo=100/Bup=400` | -400..-100 | -400..-100 | all negative (charge side) |
| Passive `Blo=200/Bup=400` | -400..-200 | -400..-200 | all negative (charge side) |

Mixed synthetic feedback checks (`x,y=±200`, `b=±50..100`) at
`Blo=100/Bup=400` also returned `final_arg` in `[-400,-100]`, charge side, in
both variants under default flags. Physically this lower-bound mechanism is
supported by current ARI Passive `0/200/400` → battery `+200.00 W` (785/785)
and Labor Passive `0/50/400` → `+44.33 W`; it is **conditional on the default
helper branch** (hidden `3C5@22 bit7/bit9`, `F15E/F146` per-channel array,
`F26`, channel states, allocator/plant can override or attenuate).

### 7.2 What the supported settings can and cannot do

- **Can do:** select mode 3 Passive and set a reviewed `Gdes/Blo/Bup` schedule.
  A positive `Blo` sets the helper lower bound and moves V120 into the
  charge-side command region even when Self-use symmetric law would pick the
  opposite sign. `Bup` is an upper cap; `Blo` is the effective lower-bound
  target in tested triggered/tracking states. `Gdes` is pinned/null when
  `Blo` binds; positive `Gdes` above the hidden threshold can lift the request
  toward `Bup` (PV-supported Dec20 `Blo=350/Bup=400/Gdes+300` → 400 W battery),
  and post-trigger zero-PV matched sweeps show ~zero battery slope. Keep
  `Gdes=0` for a direct `Blo` target unless a separate test justifies it.
- **Cannot/newly unverified:** active/reactive Q/PF does not enter the traced
  DS active law; Q changes phase current/reactive power strongly but reported
  active changes are nonmonotonic/confounded and no zero-PV independent-meter
  evidence exists. `0x1069` bias and DM purchase limits affect reporting/DM
  limits (and `y` via p17 if active), not a DS law selector; observed zero.
  `0x1038` UBS and `0x1060` have no verified DS active consumer. Feed-in/active
  limits/remote on-off did not demonstrate an independent battery/grid
  charging setpoint. Peak Shaving mode 4 is restricted/uncommissioned and its
  P4/P5 logic is not a verified replacement for Passive charging.
- **External EMS functional reproduction:** yes, at the observable-behavior
  level. A controller can use mode 3 + `Blo` (and reviewed `Bup`) with a
  closed-loop trim based on measured battery/PCC and independent metering to
  maintain ~100 W charging and minimize grid import. It cannot change the
  V120 DS equations, V112 `abs(P2)`/`3B7@26` residual, hidden `3BD/3C4/3C5/
  3C6` state, or DM limits without firmware change. Pre-trigger hidden low
  branch means a setpoint alone is not a hard physical guarantee; an EMS
  observer must detect lack of response and use bounded state/trigger
  procedures only if separately authorized.

### 7.3 Practical recommendation from the historical DC-supported ARI condition (superseded baseline)

1. Preserve the DC-supported window as separate historical evidence; do not
   combine that energy with zero-PV data. **Operator confirmation (2026-12-23):
   the temporary ~200 W external DC supply is physically disconnected and must
   not be assumed connected; current baseline is zero PV, delta capacitors on
   AC LOAD, normal grid-connected operation.**
2. Prefer **Passive mode 3** with an explicit reviewed target:
   `Gdes=0, Blo=100 W, Bup=400 W`, timeout `0/0`, existing allowed feed-in/
   import `0/0`, under separate owner authorization and exact readback.
   Current Passive `0/200/400` tracks the lower bound exactly, so `Blo=100`
   is the most direct supported test for 100 W charging; it also removes the
   Self-use 70-region ambiguity.
3. Add independent synchronized metering (3-phase AC/PCC and DC input/battery)
   before making energy-balance or no-DC claims. Do not use reported `0x04AF`
   or `0x04AF`-derived load as physical energy truth; do not write
   `0x1069`/`0x4051`/`0x4052`; do not change capacitors/loads/config/firmware.
4. V112 migration remains NO-GO; no reviewed setting switches the V120 DS law
   to V112. Functional charging can be achieved on V120 with Passive schedule,
   not by reproducing V112 internals.

## 8. One decisive next experiment (historical proposal only; not executed; current baseline in top note)

**Single supervised authorized ARI Passive `Blo=100` test with independent
boundary metering. This proposal was written during the historical DC-supported
period; under the current operator-confirmed baseline the external DC supply is
physically disconnected (zero PV, delta capacitors on AC LOAD, normal
grid-connected operation). Do not reconnect the former supply; execute any
future test only under separate authorization and with the current zero-PV
physical-state verification.**

- Preconditions: current ARI configuration verified, external DC supply
  physically disconnected (do not assume connected), zero PV, capacitors on AC
  LOAD;
  preserve current mode/schedule baseline and confirm no faults/alarms; fast
  read-only SOFAR telemetry plus synchronized calibrated 3-phase AC/PCC meter
  and independent DC input/battery clamp/shunt; maintain 20 ms RS485 gap and
  sole owner of the bus.
- Sequence: baseline read-only window → mode 3 Passive with exact FC16/FC03
  readback `Gdes=0, Blo=100 W, Bup=400 W` (timeout/feed-in/import unchanged) →
  hold settled ≥5 min → restore `0/0/0` schedule and previous mode with exact
  readback, preserving evidence.
- Required outcome: sustained reported battery ≈+100 W, **and** independent
  AC/PCC grid import and calibrated DC battery power measured so the 100 W
  charging energy is accounted (DC input term = 0 under the confirmed
  disconnected-supply baseline); compare with the historical DC-supported
  Passive `0/200/400` (reported PCC import 91.73 W) and historical
  post-restore Self-use only as separate evidence. If battery tracks 100 W
  while grid active import is lower than at 200 W and the independent balance
  closes to measurement uncertainty, V120 has a supported functional route to
  the target. If `Blo=100` is attenuated by the hidden pre-trigger branch, the
  result identifies that the blocker is hidden DS/channel state (not the
  70-point law or `0x15A2`) and only then would a separately authorized
  trigger/state procedure or manufacturer confirmation be justified. The
  current baseline is already zero-PV/disconnected-DC; do not reconnect the
  former supply.

## 9. Evidence classification and open items

- **Firmware-proven static:** DS `87BA5/88507` equations and state maps;
  3B7 DM mode-0/2/3 field formulas and 10 W truncation; 3BD helper sums/state
  filters; 3C4 packet enable/count/fields; 3C5 flag/array sources/writers;
  3C6 handler/ramp/P4/P5/F26/reset values; no documented Modbus selector for
  the DS law; Passive bound/helper behavior; absence of `p45A` as DS input;
  DM V112 `abs(P2)` and V112 `3B7@26` residual path.
- **Synthetic model:** exact closed forms in §2, 441/441 match, 40 strict +
  30 boundary = 70 sign differences, Passive `Blo=50/100/200` charge-side
  range across the 441-point grid and mixed-feedback scenarios; not measured
  internal states or physical power.
- **Verified measured/reported arithmetic:** preserved historical ARI/Labor
  window means/ranges, `x` proxy sign distributions and conditional `y`
  thresholds; historical DC-supported Passive +200 W and post-restore Self-use
  +90.59 W with PV1 193 W; documented Labor Phase C means; S1 pre-trigger
  counterexample. All are reported telemetry unless marked otherwise; no
  raw Labor Phase C bundle is present in this checkout (documented means used).
- **Unproven/unavailable:** runtime `3B7@02/06/08`, `3BD`, `3C4`, `3C5`,
  `3C6` values/flags/channel states, `K` bias, P2/CAN internals, DS pass rate,
  physical converter/PWM mapping and independent AC/DC energy balance;
  causal uniqueness of historical ARI/Labor battery signs; hidden-state
  behavior under historical DC-supported Self-use.
- **Safety/scope:** no physical command, configuration/NVM/firmware change,
  service restart or DC removal performed. Any physical test requires separate
  owner authorization, exact readbacks, restoration and independent metering.


## 10. Matched-feedback follow-up (reviewed external research)

The independently contributed `research/measurement/sofar_matched_feedback.py`
and `docs/research/sofar_feedback_findings.md` were reviewed against the
simulator and corrected/clarified. Under an explicitly restricted baseline
(Self-use mode 0, `Gdes=P4=P5=0`, default flags, zero scale and offsets,
shared phase products with V120 signed `S=ΣP2_i` and V112
`A=Σ|P2_i|`, common additive correction `k` in `y` only, common nonnegative
`b`, and no firmware-specific correction added to `x`), the laws reduce to:

```text
x = q(X),  y120 = q(X - S + k),  y112 = q(X - A + k)
F120 = clamp(x - 2*y120 - b, ±10000)
F112 = clamp(2*(x - y112) - b, ±10000)
```

with monotone 10 W truncation `q`. Consequences (synthetic model, not a new
physical calibration):

- With `k=b=0`, `A>=0` implies `y112 <= x`, so **F112 >= 0** off-grid too;
  this restricted Self-use baseline cannot generate a negative V112 argument.
  This does **not** claim V112 cannot charge: Mode 3 Passive bounds, offsets,
  scale, helper/factor state, `Z`, `b>0`, residual paths and plant lie outside
  the baseline.
- More generally `A>=S` implies `y120>=y112`, so `F120 - F112 <= -x` (before
  symmetric clipping); for `x>=0`, even common nonzero `k,b` cannot produce
  `F120>0>F112`. Variant-specific corrections/offsets/scale/feedback lie
  outside this theorem, so it does not replace the full firmware law.
- Exhaustive 27,951 zero-correction signed-phase combinations: zero yielded
  `F120>0>F112`; `F120<0<F112` occurred 13,520 times and same-positive
  13,520 times, with the remainder zero/boundary cases. 136,041 truncation
  comparisons and 72,500 varied common-correction nonnegative-X cases passed.
- 120 phase→packet→regulator dynamic cases match the repository simulator;
  history replay from direct 50 W and 350→150→50 converges by pass 50 to
  −50 W (default) or −10 W synthetic array flag; zero-offset allocator limits
  for `F=-50/+50` are `[-50,+440]`/`[-440,+50]`. These are model consistency
  results, not hardware validation.
- Reported-residual means are +22.26 W (ARI zero-PV Self-use 09:25), +18.03 W
  (Labor Phase C), −4.83 W (ARI DC Passive), −26.82 W (ARI DC Self-use);
  ARI 08:47 zero-PV Self-use separately has +11.92 W. A constant correction
  cannot zero all; Labor +18.03 W over 248.507 s = 4.48 kJ would require
  ~18.7 mF equivalent bus capacitance for full collapse from 692.21 V to zero
  at mean voltage—a scale check, not measured bus-storage attribution.
- Historical ARI and Labor `x` proxy signs differ (+74 W vs −60 W); they are
  not a matched pair. The earlier 70-point synthetic sign divergence remains a
  model capability result, not proof of historical causality.

Focused regression test: `research/measurement/test_sofar_matched_feedback.py`.
See also the channel-state follow-up
[`battery-converter-channel-state-machine-20261223.md`](battery-converter-channel-state-machine-20261223.md).
