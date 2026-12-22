# Offline DS Passive / active-power-feedback model

`simulate_ds_passive.py` is a standalone Python 3 standard-library model of
the audited V120005/V112351 DS Passive regulator, CHINT-to-`p45A` reporting
chain and DM→DS mode-0 feedback quantisation. It is an offline research model,
not a control implementation and not a device simulator.

## Verified equations modelled

- **Handler/targets:** Passive schedule Gdes/Blo/Bup clamped ±88,000 W;
  variant-specific flag-0/1 merge behavior; ramp state `0.7/pass`.
- **Regulation:** V120 `87BA5` and V112 `88507` feedback filters
  (`0.05/pass`), 500-pass hysteresis, 600-pass target dwell, 5/50-pass update
  divider, ±445/pass slew, scale/clamp rules, `0.340168`/`0.329598`
  integrator terms, helper bound `0.7/pass`, factor `±0.002/pass` and
  post-allocation flags. See
  `docs/research/ari-labor-internal-power-regulation-dc-bus.md` §9.14.
- **Channel helpers:** `3BD@16` = sum of positive `0xEF46` for states 1/2 or
  5/sub1; `3BD@18` = unfiltered sum for states 3/4 or 5/sub2.
- **Reporting chain:** CHINT decode/ratio scales, two slots summed, clamped
  `0x1069` bias ±300.224121 W split `/3` per phase, 500-sample average,
  mode-2 10 W packet truncation, `p45A` reporting separated from regulation.
- **V112 residual/limits:** `3B7@26 = 3BD@16 − H`, negative ×1.065, `F15A`
  clamp −200, post-force −1.0 branch, `0x5303` sentinel/word `0x14` and DM
  `p1C@26` conversion.
- **Mode-0 feedback (2026-12-22):** V120/V112 `p17`-field selection,
  `i16(0.1*value)` truncation to 10 W steps, V112 hardcoded zero `0x0E`.
- **Preserved A/B/C targets:** ARI S1 +10.82 W, ARI L12 +50.00 W, Labor
  2026-12-21 +44.33 W at Passive `0/50/400` (reported registers only, not
  independent energy-balance validation).

## Commands

```bash
python3 research/models/simulate_ds_passive.py --extended
python3 research/models/simulate_ds_passive.py --active-feedback
```

Deterministic expected outputs are checked into `expected/` and compared by
`research/verify_research.sh`.

## Assumptions and limits

- Feedback values, flags, `3B7/3BD/3C4` inputs and sweeps are synthetic
  sensitivity scenarios unless explicitly marked as preserved targets.
- No arbitrary fitted physical constants are claimed; reported A/B/C targets
  are not independent meters.
- DS pass rate in seconds, runtime internal state and physical identities of
  `3B7@06/@08`, `p17@2E/30` and channel labels remain unproven.
- Do not use this model as a production controller; writes/settings changes
  require separate authorization and physical safety review.
