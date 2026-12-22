# Consolidated research conclusions (as of 2026-12-22)

This is a concise index of current conclusions; authoritative derivations,
addresses and evidence classifications remain in `docs/research/`.

## Verified measured / arithmetic conclusions

- **Labor sustained zero-PV charging reproduced:** Passive `0/50/400` gave
  +44.55 W and +44.33 W battery means in two preserved Labor windows, PV = 0,
  raw PCC near the 10 W floor, LOAD/EPS ~197–200 W and system load `0x04AF` =
  0 W. Historical Labor zero-PV charging was ~30–50 W. No independent
  calibrated AC/DC energy balance exists yet; `E_battery + E_inverter` does
  not close independently.
- **Labor 2026-12-22 R/C/capacitor experiment (preserved production window):**
  with capacitors disconnected/no loads (Phase A) battery drew −38.3 W
  (V×I −40.4 W) and inverter AC read +56.8 W; adding nominal 120 W bulbs
  (Phase B, capacitors off) changed battery by −120.1 W and inverter by
  +120.3 W while LOAD/EPS reported 90 W; reconnecting capacitors with bulbs
  removed (Phase C) shifted battery to +77.7 W (V×I +80.4 W; 249/249 cycles
  charging) and inverter to −59.6 W, with PCC active near zero and PCC
  current 7.45 A. `0x04AF` behaved as unsigned/clamped
  `max(0, inverter−PCC)` (176.7 W in Phase B, 0 W in Phase C), not external
  resistive load. The P-register residual `P_bat+P_inv−P_pv` stayed
  ~17.5–19.9 W in all phases including capacitors off (Phase C−A ≈−0.5 W,
  unresolvable); DC bus stayed ~689–692 V. Phase C qualitatively reproduces
  prior Labor capacitive-charging behavior, but magnitudes and the
  reconnected vs pre-experiment baseline differ. Raw evidence is preserved
  privately with SHA-256; report:
  `docs/research/labor-selfuse-rc-load-experiment-20261222.md`.
- **Labor Self-use phase/control and ARI comparison (2026-12-22):** LABOR
  Self-use Phase C per-phase inverter registers were +25.06/−74.98/−9.52 W
  (mask-unsupported AC phase active bits; total −59.64 W) with battery
  +77.67 W; Phase B LOAD/EPS 3×30 W = 90 W is a P2-derived 10 W-truncated
  reporting value, not a direct load meter or control input. P1/P2 are
  internal CLA product sets: V120 signed P2 vs V112 per-phase
  `abs(window sum)`; headroom uses V120 filtered signed `ΣP1` vs V112
  `|ΣP1|` (39.63 W difference under Phase C, non-binding for ceiling
  `L ≥ 240.68/359.56 W`; runtime L unobserved); no traced aggregate uses
  `Σ|P1|`. Self-use mode 0 bypasses the ARM Passive handler but shares the
  DS regulation/allocator; V112 uses symmetric ±Pmax, V120 adds a
  conditional raw-count bound. ARI production snapshot contains two
  verified zero-PV Self-use connected-capacitor windows (08:47–08:52,
  09:25–10:04 UTC) with similar PCC current/LOAD/EPS but opposite battery
  (−51.7 to −63.9 W) and inverter (+73.9 to +75.8 W) signs to Labor Phase C;
  Passive ARI zero-PV windows are not substituted. Viewer cannot reproduce
  Labor Phase C at ARI via supported commands (no capacitor/load control,
  no Self-use schedule write, no firmware change, no per-phase setpoint);
  report: `docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md`.
- **ARI setpoint non-repeatability / Blo=50 discrepancy:** identical Passive
  `0/50/400` produced +10.82 W in one preserved ARI window (settled 0/10/20 W
  quantised state, 444.7 s) and +50.00 W after a `Blo=320` trigger in another;
  ARI at verified `0/100/400` still produced only +10.97 W, proving the ~11 W
  state is independent of Blo 50/100 and that Blo is not a guaranteed physical
  minimum. Labor at `0/50/400` produced +44.33 W. Static tracing found verified
  helper override paths (`bit9`, `bit7/F15E` per-channel `F146/F14E` array,
  `F26`), corrected reset U/L ±22,000 W and factor boundaries, and downstream
  allocator/channel-state limits (V120 `876AA`/V112 `87BEB` →
  `3CF/3CE@26/@28` → per-channel 3/4-state control); runtime flags/channel
  strengths remain unobserved, so no unique cause is claimed.
- **94.77 W PCC difference reconstructed:** the rounded difference
  (`−106.81 − −12.04 W`) becomes **94.831 W** in the defined raw windows.
  Battery differs only 5.69 W, inverter AC total 0.38 W, and LOAD/EPS differs
  in the opposite direction (−25.1 W). In ARI L12, `pcc_raw ≈ inverter_raw −
  0x04AF` within 10 W quantisation in 94.9% of cycles, with `0x04AF` =
  **71.88 W** (correcting an earlier 0–2 W table entry). On Labor, the
  unclamped equivalent is −22.55 W while `0x04AF` reads 0. The gap is therefore
  concentrated in the PCC/system-load reporting partition and a ~1° phase/
  current boundary in a large reactive-current regime, not battery or inverter
  AC total.
- **Timing:** preserved Modbus cadence is ~0.77 s median. Command-to-reported
  battery changes take ~2.8–4.9 s including polling/plant response. DS
  regulation is called from one free-running background loop per variant with
  no located software delay; 500/600 counters are passes, not proven seconds.

- **ARI supported-command control authority (2026-12-22):** complete
  Dec18–21 ARI control history (80 sessions, 335 command rows, 333 applied
  writes all immediate-readback verified, 0 state-replay mismatches) plus
  zero-PV Dec19 and PV-supported Dec21 time series and Dec22 Labor Phase C
  reference show **result C — demonstrably insufficient** independent active
  guidance. Zero-PV triggered Passive `Blo` 50–330 W gives reported battery
  slope +0.996 W/W, inverter −0.986 W/W and raw PCC −0.989 W/W (state-gated;
  pre-trigger Blo 15–136 W leaves battery 1.8–20 W; identical Blo=50/100 gave
  ~10 W before the Blo=320 trigger and +50 W after). `Gdes` local slopes are
  within zero uncertainty (95 % CIs include 0 at zero PV and PV-supported);
  `Bup` 200–400 W is nonbinding/unidentified (same-setting repeat drift
  17.5 W > pair contrast); numeric Gdes+Blo matrix SVD `[1.7155, 0.00378]`,
  condition ~454, uncertainty-aware robust active rank **1**. Q steps strongly
  redistribute reactive current/phase currents (PCC L1 7.46→20.47→6.17 A;
  reported reactive ±9 kvar with sign inversion, 25 pairs median −9.99
  var/raw) but are PV-supported only with nonmonotonic/confounded active
  changes; no zero-PV Q/PF test and no independent calibrated AC/DC meter
  exists for Dec18–22. No zero-PV ARI command point has positive battery
  charging with |raw PCC|≤10 W; no bounded external control is proposed and
  V120→V112 is not a physical energy-balance fix. Report:
  `docs/research/ari-supported-command-control-authority-20261222.md`, §9.21.

## Verified static firmware conclusions

- **Passive schedule path:** `0x1110=3` + `0x1187/6` (Gdes/Blo/Bup) is sent
  ARM→DS as a `B2/00` frame; it directly drives the DS battery-side controller,
  not the DM `P2` headroom path alone.
- **V120/V112 DS law divergence:** different state maps, filter structures,
  hysteresis branches, target/dwell logic, helper bounds and allocator paths.
  V112 computes `3B7@26 = 3BD@16 − H` (negative ×1.065, `F15A` clamp,
  post-force −1.0), sends a `0x5303` word-`0x14` sentinel (`0xFFFF` for
  −10 < residual < 0) to DM `p1C@26` = −10 W, and that field only lowers a DM
  min/max bound; V120 emits word `0x14 = 0` and uses a different local
  `p1C@26` product.
- **Active-power feedback:** DS mode-0 `3B7@00/02/06/08` comes from DM `p17`
  fields through `i16(0.1*value)` → `×10 W` truncation (up to 9.9 W loss).
  V112 hardcodes packet word `0x0E = 0`, so `3B7@08 = 0`. `3B7@06` and
  `3B7@08` physical identities remain unproven. `3BD@16/@18` are hidden
  per-channel `0xEF46`/state/filter sums. `3C4/3C5/3C6/3DF/3DE/3E8/3E9`
  remain unobserved runtime inputs.
- **Reported PCC/CHINT chain:** DM is the CHINT DTSU666 Modbus master; decoded
  phase powers mix with clamped `0x1069` bias (`pf@06/0C`, ±300.224 W) in
  `p17`, average over 500 samples, pack into `0x4D03` mode-2 words and DS
  `p45A@34/36/38`, then reach ARM Modbus PCC registers in 10 W steps.
  `p45A` is a reporting/limit path, **not** an input to DS `87BA5`/`88507`.
- **No documented selector** was found that switches V112 DS regulation to
  V120 law. `0x1060` is an unpopulated V112 response word, not proof of a
  disabled meter; `0x1038`/reactive/feed-in settings have no verified active
  DS-law consumer in these routines.
- **External-control feasibility:** only the documented Passive schedule has
  direct verified authority over the charge envelope (and requires explicit
  write authorization). Read-only external AC-side control is indirect/
  unproven; bias/purchase controls affect reporting and DM limits, not the DS
  battery law directly.

## Open questions / next decisive evidence

1. `0x04AF` internal firmware source: confirm whether it is derived/clamped
   from inverter/PCC powers or an independent boundary measurement.
2. Runtime internal `3B7/3BD/3C4/3C5/3C6/3DF/3DE/3E8/3E9` states and channel
   labels are not in Modbus telemetry; runtime capture or manufacturer
   definition is required for causal uniqueness.
3. Exact physical boundary/sign/phase of CHINT-decoded power vs internal `P2`
   and capacitor current; need synchronized native CHINT + independent
   calibrated AC/PCC + DC battery metering under matched zero-PV conditions.
4. DS pass rate in seconds and internal mailbox cadence; need instrumentation
   or an authorized controlled step with fast synchronized logging.
5. Independent calibrated energy balance remains the decisive physical
   constraint; no setting, firmware or capacitor change is justified by
   current evidence alone.
6. Do not repeat Q/PF/passive setting sweeps without independent metering:
   supported active authority is rank-1 coupled (Blo only, state-gated) and
   no zero-PV positive-charge/near-zero-PCC point is demonstrated; a
   synchronized calibrated AC/PCC (+ native CHINT) and DC battery capture is
   required to resolve physical active vs meter phase-angle/CT effects.
