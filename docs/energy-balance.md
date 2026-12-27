# Battery Energy Balance (read-only Viewer panel)

Authoritative measurement/energy contracts: [measurement integrity contract](reliability/measurement-integrity-contract.md)
and [energy accounting contract](reliability/energy-accounting-contract.md).
Phase 8.2B offline/synthetic validation is recorded in the
[Phase 8.2B validation record](reliability/phase8-2b-validation.md); deployment
and live acceptance remain pending.

The right column beneath the existing **Battery** panel contains a compact
**Battery Energy Balance** panel. Authoritative computation lives in
`src/ari_sofar/web/energy_balance.py`; the read-only route is
`GET /api/v1/devices/{device_id}/battery-energy-balance?window_s=...` (60 s to
24 h, default 1 h). The Viewer offers 15 min, 1 h, 6 h and 24 h common windows
and refreshes at a bounded cadence. No additional Modbus requests, writes or
continuous measurement logging are introduced; it reuses the existing latest
snapshot and RAM-first summaries.

## Displayed quantities

Power comparison: inverter reported battery power, inverter calculated battery
V×I, PCU 1 low-side power and calculated V×I, PCU 2 low-side power and
calculated V×I, combined PCU low-side power, combined calculated low-side V×I
and apparent power residual. Energy/SOC comparison: integrated inverter
battery net energy, integrated PCU 1 and PCU 2 energy, combined PCU energy,
apparent energy residual and SOC change over the selected common window.

## Qualification rules

* Unavailable values are displayed as `—` with the explicit reason in the
  tooltip/title.
* Inverter battery power and V×I must be present, successful and fresh/current;
  PCU values are displayed from live or last-verified capture according to their
  source qualification.
* Automatic sequential `pcu_dual` captures are the preferred live source when
  valid; the historical one-shot investigation and any preserved automatic
  `pcu_dual_last_verified` capture remain qualified last-verified values and are
  never substituted as live or combined. Per-module RAM-first energy integration
  remains independent for PCU 1 and PCU 2.
* Combined PCU power/V×I and apparent power residual are withheld unless both
  modules are live/fresh, their module identity is verified, and the relevant
  capture/inverter timestamps align within the configured alignment window
  (currently 10 s; maximum observed skew is reported). Historical PCU 2
  one-shot values are never combined as live data. PCU live freshness follows
  its acquisition cadence (selected-module block `max_age_s` or automatic
  dual-module `2 × interval + poll`), not the generic 15-second inverter
  freshness bound; live serial identity conflicting with persisted historical
  identity is withheld explicitly. Cached 30-second selected PCU readings are
  not new observations: integration uses actual capture timestamps and
  deduplicates repeated snapshots. Invalid selector attribution breaks
  continuity rather than bridging the previous cached value.
* Integrated energy uses exact sample-bounded half-open `[start, end)`
  summary chunks fully inside the requested window. Boundary partial chunks and
  legacy rows without interval bounds are explicitly excluded/unavailable, not
  capped or proportionally reinterpreted as exact. Cumulative counters are
  never compared across different integration periods. Common aligned bucket
  ratio and coverage fraction must meet the documented thresholds; PCU 2
  history absence makes combined PCU energy and residual unavailable rather
  than partially summed. Summary rollups propagate missing/conflict/legacy
  children as gaps/partial rather than reporting false completeness.
* SOC change uses first/last usable values over the selected window only when
  coverage is sufficient.
* Residuals are apparent differences only (inverter reported power minus
  combined PCU low-side power; aligned inverter net energy minus aligned
  combined PCU net energy, evaluated at displayed precision). They are never
  labelled or interpreted as confirmed conversion losses, efficiency or excess
  energy. Automatic PCU power/energy is only live/combined when module
  identity and settled restoration qualification pass the same rules as
  `/latest`; persisted last-verified captures remain labelled
  `last_verified`.
* Labor has no Omarchy local integrated-energy summaries or PCU telemetry on
  its Viewer SQLite path; those rows are explicitly unavailable while inverter
  latest values and Viewer SQLite SOC change remain available where qualified.
