# PCC reconstruction availability

Built on v0.8.3 (`8521dec`). This correction changes only the topology
availability rule and withholding disclosure for the experimental PCC phase
reconstruction introduced in v0.8.3. Electrical formulas, qualification
symbols, unknown reactive-power direction, energy eligibility, retention,
acquisition plans, catalogue definitions and database schema v8 are unchanged.

## Confirmed cause

v0.8.3 required `inverter_operating_state` in the same recorded acquisition
cycle as the AC block. Operating state is scheduled separately (`adaptive`,
`fixed_interval` or `catalogue`) and is legitimately deferred when the
remaining deadline cannot accommodate its latency. A cycle without a state
request therefore had no state measurement even though a recent stored
`inverter_operating_state = 2` observation existed for the same device.

Stored operational evidence confirmed that the same-block inverter phase
voltage, PCC phase current, PCC phase active power, capability mask, phase
identity, device identity, timestamps and direct-voltage precedence conditions
were all satisfied. The only rejecting condition was the same-cycle state gate.
Both installations use the same generic reconstruction logic; no per-device
exception is introduced.

## Corrected eligibility

Experimental PCC phase reconstruction now evaluates the **most recent valid
stored operating-state observation at or before the relevant measurement cycle**
within an explicit freshness bound of **60 s**
(`PCC_OPERATING_STATE_MAX_AGE_SECONDS`, also recorded in provenance as
`max_state_age_seconds`). The bound is a documented research tolerance from the
operating-state acquisition investigation, not a manufacturer threshold.

* Same-cycle state remains valid; a separate state request is not required in
  every electrical cycle.
* Historical reconstruction uses each cycle's own completion boundary and only
  state evidence timestamped at or before it. A later/live operating state is
  never substituted backwards.
* A known incompatible state (any code other than documented grid-connected
  `2`, including EPS/off-grid codes), unsupported/diagnostic/invalid state,
  device mismatch, state after the measurement cycle, or state older than 60 s
  withholds all reconstructed PCC quantities.
* Electrical evidence gates remain unchanged: same-block AC phase voltage, PCC
  phase current and PCC phase active power are required; missing, unsupported,
  non-finite, zero/negative RMS or non-co-located evidence withholds. Direct
  reported PCC voltage still takes strict precedence and is never replaced by
  the proxy.
* No acquisition frequency, request plan, configuration or scheduler physical
  behavior is increased or modified.

## Provenance

`topology_applicability` on reconstructed PCC quantities now carries:

* `applicable` and `reason`
  (`inverter_operating_state_grid_connected_within_freshness`,
  `operating_state_stale`, `operating_state_not_present`,
  `not_documented_grid_connected_state`, etc.);
* `operating_state` and the exact state source `measurement_id`, `block_id`,
  `cycle_id`, `state_observed_at` and `response_received_at`;
* `state_relation` (`same_cycle` or `prior_observation`);
* `state_age_seconds` and `max_state_age_seconds` (60.0).

The state observation also remains a normal source entry with its own exact
measurement ID, cycle, block, register address, value, unit, catalogue and
timestamp. Calculation version is `ari-sofar-calculations/0.8.3.1`.

## Withheld disclosure

When a reconstructed PCC quantity is unavailable, the channel is still
addressed with `value: null`, `withheld: true`, `withheld_reason`,
`withheld_category`, `withheld_detail`, structured missing/unsupported/invalid
source lists where applicable and `topology_applicability`. Categories
distinguish:

* `missing_input` — required electrical input absent;
* `unsupported_source` — capability mask declares a source unsupported;
* `invalid_source` — non-finite, zero/negative RMS or unusable direct voltage;
* `source_mismatch` — sources do not share device/cycle/block/timestamp;
* `topology_restriction` — missing, invalid, incompatible or mistimed state;
* `stale_state` — valid grid-connected state older than the 60 s bound.

Live table tooltips, Four-Quadrant numeric disclosures and the sample inspector
show the exact reason, state timestamp, age, bound and relation. Withheld
reconstruction is shown as an ordinary unavailable `—` value; no dominant
warning text, orange diagnostic bar or new visual style is introduced.
Calculated history and calculated exports emit no synthetic numeric row for a
withheld cycle; existing failure markers remain explicit.

## Surfaces and compatibility

Live tables, Measurement History, Focus Mode, sample inspector, Four-Quadrant
numeric readouts, tooltips and calculated CSV/JSONL exports all use the same
backend rule. Historical series resolve one state observation per exact cycle
boundary and preserve that observation in derivation/source provenance. No
database migration is needed (schema remains v8); retention, energy eligibility
and export layers remain compatible.

## Verification

`tests/test_electrical_reconstruction.py` and
`tests/test_electrical_reconstruction_browser.py` cover prior-state continuity
between separately scheduled state observations, exact 60 s freshness boundary
and stale withholding, known incompatible state, future-state non-substitution,
both configured installation profiles, missing/unsupported/invalid/mismatch
withholding reasons, live tooltips, history series, Focus Mode and sample
inspector provenance. Existing regression and browser acceptance suites remain
required.
