# Offline electrical consistency analysis (v0.4.3a)

`scripts/analyze_electrical_consistency.py` reads the persisted SQLite evidence
in read-only mode and writes a reproducible JSON report. It never contacts a
device, never writes to the database and never promotes a diagnostic value into
production qualification or energy integration.

```sh
.venv/bin/python scripts/analyze_electrical_consistency.py \
    --database ari-sofar.sqlite --config config.toml \
    --start 2026-12-12T12:00:00Z --end 2026-12-12T17:00:00Z \
    --output /tmp/opencode/consistency.json
```

Devices are labelled `device_1`/`device_2`; no serials, addresses or private
identifiers are emitted. The report records the exact UTC interval, the
read-only provenance and the classification. Running the same interval twice
produces the same report (apart from the generation timestamp).

## Existing utilities reused, not duplicated

| Utility | What it already does | Why it was not extended |
|---|---|---|
| `calculations.integrate_signed_energy` | Signed integration with explicit failures and coverage | **Reused directly** |
| `auxiliary.mask_supports` / `web.capability` | Mask bit interpretation from the original block | **Reused directly** |
| `web/queries.energy` | Same integration behind the HTTP API | Requires a running service and a browser; the request is a read-only report, not a UI feature |
| `evidence_export.py` | Bounded raw/decoded export by request/response window | Exports rows, not cross-quantity consistency aggregates |
| `tools/auxiliary_acceptance.py`, `tools/state_transition_acceptance.py` | Physical, operator-authorized acquisition tools | They contact devices; this analysis must not |
| `tests/fixtures` | Sanitized persisted evidence | Test input only, not a reporting tool |

The new script is a thin reporting layer: it reads the database, reuses the
accepted calculation and mask functions, and emits JSON. It does not add a
second calculation implementation.

## Coverage policy

Energy integration and gap detection use the same coverage window as the
graphical service: adjacent observations no farther apart than two polling
intervals (`device.poll_interval × 2`). Gaps beyond that window are excluded
and counted, never interpolated. The threshold is printed in the report.

## Metrics

* **Phase sum vs reported total**, twice: once over every reported word and once
  restricted to mask-supported inputs. Labor's mask-unsupported phase active
  power stays visible in the "reported" analysis as a diagnostic observation.
* **Mask status** per phase register across the analysed AC blocks.
* **PCC phase sum vs reported PCC total**.
* **U × I** per phase with the P/(U×I) ratio, count and percentage of |P| > S,
  and a separate mixed-source PCC ratio (`PCC phase P / (inverter phase U ×
  PCC phase I)`), explicitly labelled diagnostic.
* **Nonactive eligibility**: unsupported per-phase Q/S rows are not eligible;
  eligible rows report the unsigned √(S²−P²) magnitude only.
* **Total inverter Q**: distribution, distinct values, changes and nonzero
  count.
* **Value grid**: distinct `P_total` values, observed steps and smallest
  nonzero step (raw units, no smoothing).
* **Reported total S** for inverter and PCC (zero on the tested devices).
* **Acquisition offsets**: AC/PV/battery request-time spread inside each cycle.
  Blocks are sequential, not simultaneous.
* **Missing/failed coverage**: cycles without a block, failed blocks, overruns
  and gaps beyond the coverage window.
* **Signed energy integration** over the interval: positive, negative, net,
  covered seconds/fraction, missing and excluded intervals.
* **Stored counter increments**: first/last stored value, delta and
  reset/rollover flag. A non-negative delta is only an observed increment; it
  is not a validated energy quantity.
* **Candidate residual** `P_ac − (P_pv − P_battery)` from sequentially acquired
  blocks. Diagnostic only; never labelled a conversion loss.

## Limitations

The AC, PV and battery blocks are acquired sequentially within a cycle, so the
residual is not an instantaneous power balance. SOC and counters have their own
resolution and update timing. Missing values are excluded, never replaced by
zero. The report does not decide that a residual is a loss, a meter error or an
installation fault; it preserves the observation for independent validation.

## Tests

`tests/test_consistency_analysis.py` builds a synthetic database, checks the
reported aggregates, asserts byte-level row counts are unchanged after analysis
and asserts that a read-only connection rejects writes.
