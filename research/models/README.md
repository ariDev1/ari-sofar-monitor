# Offline DS Passive / active-power-feedback / adaptive EMS models

Three offline models live here:

* `simulate_ds_passive.py` is a standalone Python 3 standard-library model of
  the audited V120005/V112351 DS Passive regulator, CHINT-to-`p45A` reporting
  chain and DM→DS mode-0 feedback quantisation. It is an offline research model,
  not a control implementation and not a device simulator.
* `simulate_peak_shaving.py` is a standalone standard-library offline model of
  the static V120005/V112351 Peak Shaving 0x1130/4 handler and Mode-4 runtime
  builder, high-word-first encoding, manufacturer-safe vs firmware-internal
  range boundaries, immediate-vs-runtime P4/P5 sign/limit conflict, persistence/
  partial ACK behavior, DS >100/<-100 strict branches and 600-pass dwell,
  exact-vs-infeasible synthetic objectives, A/B/C restoration classes and the
  §9.29 LCD editor open/100 W seed/0.1 kW step/confirm persistence model.
  Evidence classes math/static/reported/physical are kept separate; it makes
  no physical safety/effectiveness claim. Tests:
  `test_peak_shaving_invariants.py`.
* `adaptive_ems_controller.py` is a standalone, deterministic **research-only**
  adaptive EMS supervisory controller, observer and replay simulator. It
  consumes only SOFAR-reported measurements and reviewed manual commands and
  emits proposals/safe fallback decisions without any transport or runtime
  integration. Plant profiles are explicitly labelled synthetic surrogates
  parameterised from SOFAR-reported observations (ARI triggered zero-PV
  tracking and the Labor Passive Blo=50 point); no Emonio or independent meter
  data is used. The model documents the coupled charge-vs-grid-import Pareto
  frontier, state-dependent Passive authority (pre-trigger low branch versus
  post-trigger Blo tracking), deadband/hysteresis/dwell/write-endurance
  controls, fault/BMS/manual-override precedence, communication-loss and
  explicit one-shot commissioning-probe gating. It is not integrated into the
  Viewer or production control path. The 2026-12-22
revision corrects the reset U/L values to ±22,000 W, replaces the synthetic
helper array-sum path with the verified `F146/F14E` loop/gating and
`3C6@08`/`3E5@08` sources, separates handler `3DF@38` from helper gate
`3C2@38/2A`, and adds allocator `876AA/87BEB` limit/channel counterfactuals.

## Verified equations modelled

- **Handler/targets:** Passive schedule Gdes/Blo/Bup clamped ±88,000 W;
  variant-specific flag-0/1 merge behavior; ramp state `0.7/pass`.
- **Regulation:** V120 `87BA5` and V112 `88507` feedback filters
  (`0.05/pass`), 500-pass hysteresis, 600-pass target dwell, 5/50-pass update
  divider, ±445/pass slew, scale/clamp rules, `0.340168`/`0.329598`
  integrator terms, helper bound `0.7/pass`, factor `±0.002/pass` and
  post-allocation flags. See
  `docs/research/ari-labor-internal-power-regulation-dc-bus.md` §9.14.
- **Channel helpers/arrays:** `3BD@16` = sum of positive `0xEF46` for states
  1/2 or 5/sub1; `3BD@18` = unfiltered sum for states 3/4 or 5/sub2.
  `F146[i]=max(3C5@04*EF00[i],0.001)`; helper array path exact `F14E` rewrite
  and `bit7/F15E[r]` summation/cap rules; helper default sources `U/L`,
  `±3E6/3E5@08`, `0`, or `+22000` by flag order. 2026-12-23 channel-state
  extension exposes individual F146/F15E/bit7 slot contributions,
  `F146`/EF00 scaling, reciprocal reference `F45A/F41A =
  F248*F2D6/max(EF00,1)` and a synthetic alternative-path→default transition
  scenario (`--channel-state`); all are synthetic scenarios, not runtime
  hidden-state measurements.
- **Allocator/downstream:** V120 `876AA` / V112 `87BEB` written limits
  `3CF/3CE@26/@28` from `final_arg` and offset `3C2@3A/22`, special ±22,000
  branch, per-channel state 3/4 processing and structural channel-share
  counterfactual (not a proven equal-sharing equation).
- **Reporting chain:** CHINT decode/ratio scales, two slots summed, clamped
  `0x1069` bias ±300.224121 W split `/3` per phase, 500-sample average,
  mode-2 10 W packet truncation, `p45A` reporting separated from regulation.
- **Self-use phase/P1/P2/headroom/LOAD model (2026-12-22):** ARM mode-0
  records (V112 symmetric ±Pmax; V120 conditional feedback-bound branch),
  signed V120 vs per-phase `absf32` V112 P2 corrected phases and distinct
  `ΣP`/`|ΣP|`/`Σ|P|` aggregates, V120 filtered-signed vs V112 absolute-total
  headroom, P2-derived LOAD/EPS 10 W truncation and ARM phase-sum total,
  and shared-DS comparison of Self-use symmetric bounds vs Passive schedule.
- **V112 residual/limits:** `3B7@26 = 3BD@16 − H`, negative ×1.065, `F15A`
  clamp −200, post-force −1.0 branch, `0x5303` sentinel/word `0x14` and DM
  `p1C@26` conversion.
- **Mode-0 feedback (2026-12-22):** V120/V112 `p17`-field selection,
  `i16(0.1*value)` truncation to 10 W steps, V112 hardcoded zero `0x0E`.
- **Preserved A/B/C targets:** ARI S1 +10.82 W, ARI S2 +10.97 W at
  `0/100/400`, ARI L12 +50.00 W, Labor 2026-12-21 +44.33 W at Passive
  `0/50/400` (reported registers only, not independent energy-balance
  validation). S1/S2 schedule-independence falsifies default `final=-Blo`
  as sole explanation at Blo=100.

## Commands

```bash
python3 research/models/simulate_ds_passive.py --extended
python3 research/models/simulate_ds_passive.py --active-feedback
python3 research/models/simulate_ds_passive.py --passive-minimum
python3 research/models/simulate_ds_passive.py --self-use
python3 research/models/simulate_ds_passive.py --channel-state
python3 research/models/test_ds_passive_invariants.py
python3 research/models/test_selfuse_invariants.py
python3 research/models/adaptive_ems_controller.py --scenarios
python3 research/models/adaptive_ems_controller.py --pareto
python3 research/models/adaptive_ems_controller.py --replay-evidence .private-evidence/latest-manual-experiments-20261222T20261222T175123Z .private-evidence/latest-manual-experiments-20261222T20261222T182332Z-post-edad858
python3 research/models/test_adaptive_ems_controller.py
python3 research/models/simulate_peak_shaving.py --json
python3 research/models/test_peak_shaving_invariants.py
```

Deterministic expected outputs are checked into `expected/` and compared by
`research/verify_research.sh` (default changed-file selection runs only affected
model outputs/tests; `--models`/`--public`/`--all` are explicit broader modes).

## Assumptions and limits

- Feedback values, flags, `3B7/3BD/3C4` inputs and sweeps are synthetic
  sensitivity scenarios unless explicitly marked as preserved targets.
- No arbitrary fitted physical constants are claimed; reported A/B/C targets
  are not independent meters.
- DS pass rate in seconds, runtime internal state and physical identities of
  `3B7@06/@08`, `p17@2E/30` and channel labels remain unproven.
- Do not use this model as a production controller; writes/settings changes
  require separate authorization and physical safety review.
- The adaptive EMS plant profiles are synthetic surrogates anchored only to
  SOFAR-reported data points; they do not close an independent physical energy
  balance, do not establish hidden DS state, and do not authorize automatic
  experiments or automatic Viewer control.
