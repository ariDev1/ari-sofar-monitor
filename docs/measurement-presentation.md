# Measurement origin and presentation semantics

> **Color/direction amendment (v0.9.2.3 presentation, carried forward in v0.9.2.4):** the origin,
> qualification and calculation-transparency contracts in this document remain
> authoritative. Electrical quantity colors, phase/channel identities and
> boundary-specific active-power direction colors now follow the published ARI
> Electrical Visualization Standard and the SOFAR implementation in
> [electrical-visualization](electrical-visualization.md). Older color-value
> examples below are historical release notes where they differ from that
> standard; numerical values, signs, calculations and provenance are
> unchanged.

Targeted presentation and transparency refinement on stable v0.8.1
(`245338fe5d493e2377771f9fab863edfebb6edea`). Acquisition, electrical
calculations, measurement semantics, sign conventions, history integration,
trend mathematics, register catalogues, rolling retention, database schema v8
and device Pause/Resume are unchanged.

## Independent authorities

1. **Electrical quantity**: existing quantity/sign/phase colors and animated
   bars from `color-semantics.js` and the accepted ARI palette.
2. **Measurement origin**: directly reported by the device versus calculated
   by ARI SOFAR Monitor.
3. **Measurement quality/qualification**: diagnostic or unvalidated source,
   explicit-assumption estimate, unavailable, or operational warning.

Diagnostic qualification no longer overrides ordinary measurement colors and no
longer creates permanent rectangular DIAG badges in ordinary measurement tables.

## Symbol semantics

| Symbol | Meaning |
|---|---|
| no symbol | Directly reported measurement without additional qualification |
| `*` | Calculated by ARI SOFAR Monitor |
| `†` | Diagnostic or unvalidated measurement source or direction |
| `≈` | Estimated quantity relying on an explicit assumption |
| `—` | Unavailable measurement |

Examples implemented by the central presenter:

- `228.6 V` — directly reported voltage (no symbol).
- `−10 W†` — directly reported mask-unsupported phase active power with the
  diagnostic/unvalidated source qualification (not marked calculated);
  nonzero unvalidated-direction PCC/AC LOAD/EPS active power also uses `†`
  while exact zero does not.
- `150.9 VA*` — calculated apparent power from co-located stored U/I.
- `150.5 VA*†` — calculated nonactive magnitude using the diagnostically
  qualified phase active power input.
- `−0.066*†` — calculated power factor using the diagnostically qualified
  active power input.
- Nominal battery capacity inferred from the documented module profile is an
  existing calculated candidate estimate: `*≈` when present, with explicit
  “not usable energy” limitation in the tooltip.
- Unavailable/unsupported values remain `—`; no `*`/`†` is appended to an
  unavailable value.

Symbols are small, muted-foreground, superscript-like spans immediately beside
the value/unit, with reserved inline space so live updates do not shift numeric
alignment. Indicator elements are `tabindex="0"`, `role="note"` with
`aria-label`, `title`, and a shared visible tooltip popup; Empty indicators are
hidden from assistive technology. Hover/focus shows the shared
`#measurement-origin-tooltip`; Escape dismisses it before higher-level actions.

## Central presentation mechanism

`frontend/js/measurement-presentation.js` is the single implementation:

- `isCalculatedMeasurement()` uses authoritative metadata: explicit
  `calculated: true`, `semantic_status === "calculated"`, calculation/derivation
  metadata, or backend derived objects with `sources` and no stored measurement
  identity. It never parses visible labels or numeric values.
- `qualificationKind()` uses `diagnostic_display`/`diagnostic_only`, diagnostic
  `source`, `not_calculation_eligible`, mask basis identifiers,
  `capability_status === "unknown"`, and documented candidate/unvalidated
  semantic or validation statuses.
- `isEstimatedMeasurement()` recognizes explicit estimate metadata; existing
  battery inferred nominal capacity supplies this only when the existing
  documented candidate exists.
- `isUnavailableMeasurement()` recognizes missing/non-finite values and
  non-diagnostic mask-unsupported measurements.
- `measurementIndicator()` returns the symbols, origin, qualification, formula,
  source details, assumption, eligibility, accessible text and tooltip.
- `applyMeasurementIndicator()` creates/reuses one indicator span per host and
  updates only when the symbol/origin/qualification or its visible tooltip
  changes (empty indicators ignore per-cycle timestamp changes).
- `setupMeasurementPresentation()` renders the single legend and installs the
  shared tooltip delegation once, guarded against duplicate binding.

## Calculation transparency metadata

The existing backend calculation layer remains authoritative. `calculations.py`
exports formula labels and `queries.derived()` additively includes:

- `formula`: `S = U_RMS × I_RMS`, `PF = P / S`, `N = √(S² − P²)`, plus actual
  phase-sum/difference/PV-sum/P/Q-vector-compare formulas already implemented;
- `source_location` from the implemented same-block co-located calculation;
- `calculation_eligibility` (`calculation_eligible`,
  `not_calculation_eligible`, `comparison_only_not_apparent_power`);
- enriched `sources` entries retaining original measurement IDs/block IDs and
  adding source channel name, raw register address, value/unit and original
  response timestamp.

No calculation result, source eligibility rule, withheld-triangle behavior,
clamping policy or formula implementation changed. Proposed/diagnostic values
remain diagnostic and not calculation-eligible.

## Presentation surfaces

- **Live AC/PV/battery tables**: indicators appear once per value after its unit
  in the existing cell without adding rows. Active positive = red, negative =
  green (including diagnostic active power); calculated apparent power keeps
  its apparent quantity bar; calculated PF keeps PF quantity bar; diagnostic
  nonactive keeps ordinary readable value color; no orange warning override,
  orange box-shadow, DIAG badge or candidate diamond remains.
- **AC keys / phase sums / derived rows**: same helper; calculated phase sums
  carry `*` on values; row labels no longer duplicate asterisks.
- **History**: legends identify calculated/diagnostic series with the same
  symbols; circles carry `data-origin`/`data-qualification`/`data-indicator` and
  accessible labels but no visual symbol flood on each point. The derived trend
  remains a distinct visualization layer, never labelled as a calculated
  electrical measurement. Diagnostic series from stored diagnostic snapshots
  carry `†`.
- **Sample inspector**: the selected value has the origin/qualification symbol;
  expandable `Raw sample data` adds Measurement origin, Qualification,
  Calculation formula, Source location, Calculation assumptions, Calculation
  eligibility, readable Source measurements and retained Source measurement
  evidence while preserving all original measurement/raw-word/timestamp fields.
- **Four-Quadrant**: calculated S/N/PF/vector-angle readouts carry `*` (and
  diagnostic input qualification where applicable) via the same helper; labels
  no longer duplicate stars; tooltips include actual formulas/sources/
  assumptions. Vector colors, proportional geometry, eligibility and sign
  conventions are unchanged; unsigned N is never used as signed Q.
- **Device details / data export**: detailed technical qualifications,
  capability masks, raw evidence and machine-readable CSV/JSON export fields
  are preserved unchanged.
- **Warnings**: stale, communication failure, unsupported/missing and
  unexpected-PF warning styling remains independent of measurement colors.

## Acceptance and synthetic screenshots

Full offline regression suite: **512 passed, 6 skipped** (`python -m pytest -q`).
The skips are existing conditional/environment skips plus the non-gapped
parameters of the gapped-only history geometry tests.

New acceptance suite: `tests/test_measurement_origins_browser.py` plus updated
existing diagnostic/colour/browser suites. It verifies:

- reported unqualified no symbol; calculated `*`; diagnostic reported `†`;
  calculated diagnostic input `*†`; estimate `*≈`; unavailable `—` with no
  added symbol;
- no `.diagnostic-badge`, no orange override on diagnostic active power/PF/
  nonactive; ordinary sign and quantity bar colors; warning color independent;
- formula/source/origin/assumption/eligibility tooltips and keyboard/focus
  accessible tooltip popup; Escape dismissal;
- numerical equivalence to authoritative backend derived values and unchanged
  eligibility/withheld behavior on identical synthetic evidence;
- history legends, calculated/diagnostic sample inspector provenance, Focus
  Mode compatibility, quadrant readout symbols/geometry, indicator caching and
  no duplicate indicator rebuilds;
- existing device switching, pause/resume, collapse, responsive and Focus Mode
  regression suites.

Synthetic screenshots (1920 × 1080, outside repository in `/tmp/opencode`):

- `v082-01-live-inverter-diagnostic-phase-power.png`
- `v082-02-calculated-apparent-power.png`
- `v082-03-calculated-nonactive-power.png`
- `v082-04-calculated-power-factor.png`
- `v082-05-origin-tooltip-focus-diagnostic.png`
- `v082-05-origin-tooltip-apparent.png`
- `v082-06-history-calculated-series.png`
- `v082-06-history-qualified-series.png`
- `v082-07-history-focus-mode.png`
- `v082-08-quadrant-focus-mode.png`
- `v082-09-sample-inspector.png`
- `v082-10-operational-warning.png`

Before-release comparison screenshots from a temporary isolated v0.8.1
worktree (synthetic data, outside repository):

- `v081-before-01-live-inverter-diagnostic-phase-power.png`
- `v081-before-02-03-04-inverter-calculated-table.png`
- `v081-before-06-history-calculated-series.png`
- `v081-before-06-history-qualified-series.png`
- `v081-before-07-history-focus-mode.png`
- `v081-before-08-quadrant-focus-mode.png`
- `v081-before-09-sample-inspector.png`
- `v081-before-10-operational-warning.png`

No schema change (remains v8), no new sequence acquisition requests, no new
refresh timers and no operational service restart were performed.
