# Historical dual-PCU trial energy recalculation (EN-07)

Status: **offline, read-only evidence analysis**, 2026-12-26. This note is a
sanitized summary; raw private records remain outside Git under
`.private-evidence/` and were not modified. No production code, device,
gateway, service, database or network was accessed.

## Method

`research/measurement/historical_energy_integrity.py` implements the corrected
EN-07 analyzer:

- Power samples are integrated over the explicit `[start, end)` window with
  trapezoidal piecewise-linear interpolation (samples bracketing the window
  bound interpolate to that bound; no extrapolation beyond the first/last
  sample).
- Every consecutive interval longer than the configured `max_gap` (default
  **5 s**, channel-configurable) is excluded from energy and covered time and
  reported explicitly with its timestamps and duration. Gaps are never bridged.
- Positive, signed negative (`<= 0`) and net energy use analytic zero-crossing
  splitting; `net = positive + negative`.
- Missing timestamps/values are counted and skipped. Identical duplicate
  timestamps collapse; conflicting duplicates follow a deterministic policy
  (`reject` by default, with `first`/`last`/`mean` available) and conflicting
  timestamps are reported.
- Arithmetic uses `Decimal` with exact microsecond durations, independent of the
  production float energy integrator. Catalogue/decoder are used only to decode
  preserved raw words.

Reproduction command (writes nothing into the evidence directory):

```bash
.venv/bin/python research/measurement/historical_energy_integrity.py \
  --trial-dir .private-evidence/dual-pcu-trial-0c0ff37-20261226T125637Z \
  --max-gap-s 5 --output /tmp/historical_dual_pcu_recalculation.json
```

## Trial window and original vs corrected results

Requested window: `2026-12-26T13:09:54.602773Z` to
`2026-12-26T13:24:28.333222Z` = **873.730449 s**. The original analyzer used
the same 830 selected rows and integrated from first to last sample
(≈873.704–873.708 s depending on the channel), bridging every interval and
only counting `dt > 5 s` as a gap. The corrected integration includes
bracketing samples within the max-gap margin before/after the requested
window, clips piecewise-linear segments exactly to `[start, end)`, and excludes
intervals `> 5 s`; with bracketing samples present at both window edges there
is no unobserved trailing interval in this trial, only the two explicit gaps.

| Channel (W) | Original reported Wh | Corrected positive Wh | Corrected negative Wh | Corrected net Wh | Corrected − original net Wh | Corrected covered s | Coverage | Gaps > 5 s | Excluded gap s | Unobserved trailing s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Battery reported power (`battery1_power`) | 24.269615 | 23.545832 | 0.000000 | **23.545832** | -0.723783 | 847.649956 | 0.970150 | 2 | 26.080493 | 0.000000 |
| Battery V×I (`battery1_voltage × battery1_current`) | 25.218345 | 24.475054 | 0.000000 | **24.475054** | -0.743291 | 847.649956 | 0.970150 | 2 | 26.080493 | 0.000000 |
| Inverter AC active power total | -18.254004 | 0.000000 | -17.676250 | **-17.676250** | +0.577754 | 847.708762 | 0.970218 | 2 | 26.021687 | 0.000000 |
| PCC active power total | -36.374278 | 0.000000 | -35.246648 | **-35.246648** | +1.127630 | 847.708762 | 0.970218 | 2 | 26.021687 | 0.000000 |
| LOAD active power total | 56.719773 | 55.008404 | 0.000000 | **55.008404** | -1.711369 | 847.617899 | 0.970114 | 2 | 26.112550 | 0.000000 |
| PV total | 0.000000 | 0.000000 | 0.000000 | **0.000000** | 0.000000 | 847.669608 | 0.970173 | 2 | 26.060841 | 0.000000 |

For the battery reported-power channel the two excluded acquisition gaps are
explicitly:

1. `2026-12-26T13:12:55.505669Z` → `13:13:15.607064Z`, **20.101395 s**
2. `2026-12-26T13:13:21.552865Z` → `13:13:27.531963Z`, **5.979098 s**

Other channels observe the same two outage windows at slightly different block
response timestamps (their excluded gaps total 26.021687–26.112550 s as shown).
The remaining shortfall between covered time and the requested 873.730449 s is
the two explicit acquisition gaps; bracketing samples within `max_gap` cover
the window edges via bounded linear interpolation.

### Constant-100 W reference check

Reported battery power is constant 100 W across all 830 samples. Over the full
requested window the theoretical value is `873.730449 s × 100 W / 3600 =
24.27029025 Wh`. The original analyzer's 24.269615 Wh (rounded to 24.270 Wh in
the report) happened to approximate that reference because the constant slope
multiplied by its bridged first-to-last span (873.706152 s) nearly equals the
requested duration. It did **not** demonstrate gap-free acquisition: the
corrected unbridged result is **23.545832 Wh** (difference from the theoretical
window value **-0.724458 Wh**), because 26.080493 s of gaps were bridged and
excluded from covered time. The gap bridge alone accounts for
`100 W × 26.080493 s / 3600 = 0.724458 Wh`, which matches the corrected
difference from the theoretical full-window value.

## Consequences for prior conclusions

- **Battery reported energy:** The trial's rounded **24.270 Wh** remains valid
  only as the theoretical constant-100 W value over the requested window, not
  as a fully observed measured integral. The corrected gap-excluding measured
  value is **23.546 Wh** at **97.02 % coverage** (847.65 s / 873.73 s) with two
  explicit gaps (26.08 s, maximum 20.10 s).
- **Cross-check energies:** V×I, AC, PCC and LOAD integrals were all overstated
  in magnitude by roughly 3–3.3 % because the analyzer bridged the same gaps.
  Corrected magnitudes are 24.475 Wh (battery V×I), 17.676 Wh (AC import,
  negative), 35.247 Wh (PCC import, negative), and 55.008 Wh (LOAD consumption,
  positive).
- **Directions and residuals:** Sign/direction conclusions are unchanged
  (battery/LOAD positive, AC/PCC negative, PV zero). The corrected battery V×I
  minus reported-power residual is **+0.929222 Wh** over 847.65 s (mean
  ≈3.95 W), still of the same order as the original ≈0.949 Wh over 873.7 s and
  still dominated by 0.1 V / 0.01 A / 10 W register quantization; it does not
  create an efficiency claim.
- **PCU capture-boundary cross-check:** The original PCU module integrals also
  used the bridging analyzer (PCU 1: 28 intervals > 5 s, max 36.066 s,
  original V×I 0.139515 Wh; PCU 2: 14 intervals > 5 s, max 68.074 s, original
  reported-power 0.335827 Wh / V×I 1.356193 Wh, combined reported 0.335827 Wh
  and V×I 1.495708 Wh). With a strict 5 s policy every capture interval is
  excluded (zero covered time), so those capture-boundary totals must be
  labelled bridged/unsupported unless a separately justified PCU-specific
  `max_gap` policy is chosen and reported.
- **Unaffected conclusions:** Trial event timing, selector-exposure statistics,
  protection/communication observations, and sign/quantization conclusions do
  not depend on the corrected gap area.

## Limitations

- The analyzer is offline evidence tooling only; it does not modify the legacy
  private script or production energy code.
- Linear interpolation is an assumption only inside observed intervals bounded
  by the configured maximum gap; no values are fabricated for gaps or edges.
- Corrected energies cover 97.01–97.02 % of the requested window depending on
  channel block timestamps; they are not directly comparable to a full-window
  theoretical integral without stating coverage and excluded intervals.
- V×I is computed from quantized register voltage/current, not an independent
  shunt; PCU modules are sampled alternately rather than simultaneously.
- This is one retained trial; synthetic tests cover the general integration
  behavior (`research/measurement/test_historical_energy_integrity.py`).
