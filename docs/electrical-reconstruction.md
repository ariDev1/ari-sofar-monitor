# Experimental electrical quantity reconstruction

> **Amended in v0.8.3.1:** the same-cycle operating-state gate described below
> was corrected to accept the most recent valid grid-connected state observation
> at or before each measurement cycle within an explicit 60 s freshness bound.
> Formula values, symbols, direct-voltage precedence, direction rules, energy
> eligibility, retention and schema are unchanged. See
> [v0.8.3.1 PCC reconstruction availability correction](pcc-reconstruction-availability.md).

Built on stable v0.8.2 (`1fc9e53742c4f0e14efb47baab3c88b8912bf296`). This
milestone adds explicitly **estimated** electrical magnitudes and provenance; it
does not invent measured registers, signed reactive direction, or a validated
PCC voltage. Acquisition, function-code-03 plans, workers/sockets/timers,
catalogues, schema v8, retention, energy integration and existing calculation
formulas/results/eligibility/sign conventions are unchanged.

## Quantities and symbols

Strict layers remain separate:

1. **Directly reported** decoded registers (no added symbol).
2. **Calculated** quantities from co-located reported evidence (`*`).
3. **Experimental estimates** relying on explicit assumptions (`≈`, or `*≈`
   when also calculated; inherited qualification adds `†`, e.g. `*†≈`).
4. **Diagnostic/unvalidated** evidence (`†`) and **unavailable** (`—`).

### Inverter phase estimated reactive magnitude

`inverter_estimated_reactive_power_l1/l2/l3` (`|Q|_est ≈ √(S² − P²)`, unit
`var`, symbol `*≈`) reuses same-block, co-located inverter RMS voltage, RMS
current and active power only when all inputs are supported, finite, same
device/cycle/block/timestamp and RMS is strictly positive. It states the
sinusoidal approximation explicitly: under nonsinusoidal conditions the
non-active magnitude includes distortion and is not universally fundamental
reactive power. It is an unsigned magnitude; `sign_status` is unresolved,
`signed_q_available` is `false`, and no signed Q is derived from P sign,
battery/grid direction, PF or any other proxy. N remains the non-active
magnitude in `VA` (same numerical radicand, different unit/interpretation).
If `|P| > U·I`, N and `|Q|_est` retain their formula/provenance with a null
value and `p_exceeds_s: true`, never clamped. Mask-unsupported phase active
power (the existing diagnostic policy) produces the separate diagnostic
`inverter_diagnostic_estimated_reactive_power_*` (`*†≈`,
`diagnostic_only`, `not_calculation_eligible`), not a production estimate.

### Experimental PCC phase voltage and derived phase quantities

`pcc_voltage_estimated_l1/l2/l3` (`U_PCC_est ≈ U_INV`, unit `V`, symbol `≈`
only — it is an estimate, not a calculated measurement) is emitted only when:

* same-block AC phase voltage, PCC phase current and PCC phase active power
  are all present, supported/usable, finite, same device/cycle/block/timestamp
  and RMS voltage/current are strictly positive;
* the same cycle and device contain a stored `inverter_operating_state` with
  the documented grid-connected code `2` (not unsupported/diagnostic-only).

Missing, unknown or non-2 operating state (including EPS/off-grid codes),
device/cycle mismatch, missing/invalid RMS, phase mismatch or timestamp/block
mismatch withholds the estimate. The operating state is a separate timestamped
block in the same recorded cycle, not an atomic sample with AC; its separate
identity/timestamp is preserved in provenance. The assumption explicitly lists
the grid-connected/phase-identity/negligible-impedance-drop limitations and
marks the estimate unvalidated for EPS/off-grid operation.

Using only that phase's reported PCC current and PCC active power (never
inverter current/P), the same evidence yields:

* `pcc_apparent_power_l1/l2/l3` (`S_PCC_est = U_PCC_est × I_PCC`, `VA`, `*≈`)
* `pcc_calculated_pf_l1/l2/l3` (`PF_PCC_est = P_PCC / S_PCC_est`, `1`, `*≈`;
  signed by P arithmetic and `|PF| > 1` preserved with `outside_expected_range`)
* `pcc_non_active_power_l1/l2/l3` (`N_PCC_est = √(S_PCC_est² − P_PCC²)`,
  `VA`, `*≈`; withheld when `|P| > S`)
* `pcc_estimated_reactive_power_l1/l2/l3` (`|Q_PCC|_est ≈ N_PCC_est`, `var`,
  `*≈`, unsigned magnitude, direction unresolved)

**Direct reported PCC voltage precedence.** If a future catalogue assigns a
directly reported PCC phase voltage (`pcc_voltage_{phase}` and documented
aliases), it strictly takes precedence: `pcc_voltage_estimated_*` is not
emitted and PCC S/PF/N use the direct voltage with direct formulas
(`S_PCC = U_PCC × I_PCC`, etc.) and `estimated: false` for S/PF/N. If a direct
register is present but unsupported/zero/mismatched, the estimate is withheld
rather than silently substituted.

No estimated total power, total estimated S/PF/N or unsigned reactive total is
created. Reported totals and existing arithmetic phase sums/differences remain
separate and unchanged. Each phase is resolved independently; imbalance never
causes phase mixing.

## Provenance fields

Every new quantity carries additive authoritative metadata:

* `origin` (`calculated`, `calculated_estimate`, or `estimated`),
  `calculation_origin`, `calculated`, `estimated`, `estimated_quantity`,
  `estimate_status`
* `quantity`, `formula`, `location`, `source_location`, `assumption`
* `sources`: per source `measurement_id`, channel/name, `block_id`, `cycle_id`,
  `raw_address`/`register_address`, value, unit, `response_received_at`,
  capability/semantic/validation/sign status and qualification
* `source_qualifications`, `source_qualified` (inherited `†` when any source is
  diagnostic, capability-unknown or unvalidated; diagnostic phase P yields the
  separate `*†≈` result flagged diagnostic/not eligible)
* `calculation_eligibility` (`experimental_not_validated`,
  `experimental_calculation_not_validated`, `not_calculation_eligible` for the
  diagnostic variant)
* `sign_status: unresolved`, `signed_q_available: false` for magnitudes
* `calculation_version: ari-sofar-calculations/0.8.3.1`
* `topology_applicability` (reason, operating state code, measurement/block IDs
  and block timestamp) on PCC estimates.

## Surfaces

* **Live AC/PCC tables**: new phase rows for Inverter `Estimated |Q|` and PCC
  `Voltage (est.)`, `Estimated |Q|`, `Calculated PF`, `Apparent S (est.)`,
  `Nonactive N (est.)`. Existing reported rows remain separate. Symbols,
  quantity colors, animated bars and diagnostic styling are unchanged.
* **Measurement History**: new `Q_EST` field (`|Q|est(t)`) and PCC calculated
  U/S/N/PF series. Calculated history reconstructs each exact successful
  recorded block from that cycle's own stored measurements plus its own
  same-cycle state block; it never reads the latest cycle or interpolates
  across gaps. Failed AC blocks appear only as explicit failure markers.
* **Sample inspector / tooltips / presentation helper**: show origin,
  qualification, quantity, formula, calculation/source location, source
  measurements/addresses/timestamps, assumptions, inherited source
  qualification, eligibility, estimate status, topology applicability and
  calculation version, while retaining full-precision stored/derived values.
* **Four-Quadrant**: signed P/Q vectors and quadrants remain governed only by
  qualified reported Q. Experimental unsigned magnitudes are exposed as
  separate numeric readouts (and PCC estimated voltage); they never draw a
  signed vector or quadrant. When signed Q is unavailable the P axis only
  presentation explicitly notes the numeric magnitude is not a direction.
* **Export**: opt-in `layer=calculated` (CSV and JSONL; CLI `--calculated`,
  browser export option) exports authoritative calculated/estimated quantities
  with full precision, derivation JSON, source provenance, qualifications and
  assumptions. Existing `raw` and `decoded` exports are unchanged.

## Mandatory numerical behavior

For `U = 230 V`, `I = 2 A`, `S = 460 VA`:

| P | PF = P/S | N (VA) | `|Q|_est` (var) | signed Q |
|---:|---:|---:|---:|---|
| 460 | 1 | 0 | 0 | unresolved/unavailable |
| 0 | 0 | 460 | 460 | unresolved/unavailable |
| 300 | 0.6521739130434783 | 348.7119154832539 | 348.7119154832539 | unresolved/unavailable |
| -300 | -0.6521739130434783 | 348.7119154832539 | 348.7119154832539 | unresolved/unavailable |

For `U = 230 V`, `I = 1 A`, `P = 300 W`, `S = 230 VA`: PF is preserved as
`300/230 > 1` with `outside_expected_range: true`; N and `|Q|_est` are withheld
(`value: null`, `p_exceeds_s: true`), never clamped. Zero RMS preserves existing
`S = 0`/`N = 0` (with PF undefined) while the new experimental estimates are
withheld; missing, negative, non-finite or invalid RMS never produces a
calculation or exception.

## Verification

`tests/test_calculations.py` and the new
`tests/test_electrical_reconstruction.py` cover the deterministic cases,
source qualification/diagnostic separation, timestamp/phase/device/cycle/block
mismatch, topology grid-vs-EPS withholding, direct PCC precedence, imbalance,
unknown Q direction, historical same-cycle/gap reconstruction and export full
precision/backward compatibility. `tests/test_electrical_reconstruction_browser.py`
and the updated existing suites verify live table symbols/tooltips, history
series/inspector/Focus Mode, Four-Quadrant non-vector magnitude presentation,
diagnostic `*†≈`, export UI and existing geometry/color/performance behavior.

No schema migration is required (remains v8). No new acquisition request,
worker, socket, timer, chart instance or operational database/config change is
introduced.


## Synthetic acceptance screenshots

Generated by the isolated browser suite outside the repository (`/tmp/opencode`,
1920 × 1080):

* `v083-01-live-inverter-estimated-q.png`
* `v083-02-live-pcc-experimental-estimates.png`
* `v083-03-history-pcc-estimated-series-inspector.png`
* `v083-04-quadrant-unsigned-magnitude-no-vector.png`
