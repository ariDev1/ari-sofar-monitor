# History and trend display semantics

Authority: `web/frontend/js/history.js`, `history-config.js`, `trend.js`, `workspace.js`, browser tests. Persisted measurements are authoritative; all graphics are derived views.

## Display layers

| Layer | Meaning |
|---|---|
| Samples | Exact stored measurements (one marker per observation); never altered by layers. |
| Step trace | Optional connection of consecutive samples holding last value until next; breaks at gaps/failures; never linear interpolation. |
| Trend | Optional derived trailing rolling mean/median, labeled derived, never a measurement. |

- Context kinds (`measurementKind()`): `instantaneous`, `diagnostic`, `counter`, `state`. Counter, state and diagnostic contexts expose only applicable controls.
- Trend window 5/15/30/60 s requires at least 3 contiguous samples; any gap above tolerance clears/restarts the window. Electrical tolerance `max(2 s, 2 × poll interval)`; diagnostic `max(10 s, 2.5 × plan interval)`.
- Trend curve is display-only shape-preserving monotone cubic (Fritsch–Carlson) segmented at gaps/failures; two-point runs straight. Enabling trend disables step trace once; operator can re-enable it.
- Gaps and failed requests render explicit markers; missing data is never filled.
- Counters: cumulative staircase or derived increments; non-monotonic changes marked `reset_or_rollover`; backend `counter_interpretation` is authoritative; no trend smoothing; counters are device-reported, not sample-integrated energy.
- State channels: discrete, no trend; gap tolerance/state freshness rules in acquisition scheduling.
- Energy summary is shown only for eligible active-power channels; counter summary only for counter kind; backend `/energy` calculation is authoritative.
- Sample inspector pins exact device/cycle/block/measurement identity; historical catalogue mismatch is explicit; no later state substituted backwards. Live chart refresh cadence is independent of acquisition cadence.
- History series/calculated-series pagination and incremental catch-up are chronological by `(response_received_at, measurement_id/block_id)`, while API cursor parameters remain opaque row IDs. `after` returns the earliest bounded tail page and the Viewer loops bounded catch-up pages (merging and reporting `partial` if the client page bound is reached) so new samples are never silently skipped when `has_more` is true; `before`/initial return the newest bounded historical page.
