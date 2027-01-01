# External Emonio measurements in the SOFAR Viewer

Status: **implemented and focused-tested on branch
`feature/external-emonio-viewer`; read-only Viewer visualization only.** The
autonomous EMS controller remains the sole Emonio P3 acquisition owner. No
device communication originates in the Viewer, no measurements are stored in a
new database/history, and no battery/external-power regulation is introduced.

## Data source and boundary

The panel consumes only:

```text
GET /api/v1/ems-controller/measurements/emonio?device_id=<selected device>
```

through the existing authenticated Viewer proxy (`emsControllerEmonioMeasurement`
in `api.js`), reading the `ari_sofar_emonio_measurement_v1` contract from
controller revision `7ca3488` or later. It never calls an Emonio device,
`/api/v1/emonio/*`, or a second acquisition process. External values are shown
in a separate panel and are never substituted for inverter, battery or CHINT
measurements; no combined branch energy balance is calculated. The Emonio
Viewer is untouched.

## User interface

A compact collapsible **External measurements** panel is inserted after the
existing AC/battery workspace grid when the selected installation has an
assigned Emonio. It reuses the existing workspace panel infrastructure
(`workspace.js`): collapse/expand, Expand all, Collapse all, Reset layout and
persisted panel state. It is hidden in Focus Mode with the other measurement
panels and uses only shared theme tokens for Dark, Light and Instrument themes.

Header:
- Assigned Emonio device identity.
- Human-readable measurement point (`Heat pump · Branch B` for the configured
  `heat_pump_feeder_branch_b` source; generic title-casing otherwise).
- Connection state and measurement quality chip with explicit stale/offline/
  degraded states.
- Measurement age derived from the controller snapshot timestamp/age.

Prominent totals (meter-reported, meter-native signs preserved):
signed active power (W), signed reactive power (var), apparent power (VA) and
power factor.

Compact meter-reported per-phase table (columns A, B, C):
voltage (V), current (A), active power (W), reactive power (var), apparent
power (VA), power factor and frequency (Hz). Missing values are displayed as
`—`, never zero.

Expandable **Details**:
- device identity/firmware provenance (explicitly operator-declared, not
  device-probed), measurement point, phase mapping (explicitly operator-declared,
  unvalidated), sign convention, transport, acquisition owner and endpoint;
- acquisition interval/timeout/max age/backoff, state/freshness/quality/warnings;
- communication counters, last failure, connection/reconnect counts;
- cycle and per-block request/acquisition timestamps;
- register-map identity, word order, block bases and field offsets;
- calculated phase sums and TOTAL residuals explicitly marked `*` and separate
  from meter-reported values;
- raw unsigned 16-bit register words for A, B, C and TOTAL (16 each) with
  acquisition timestamps.

The panel note states that meter-reported values preserve meter-native signs,
phase mapping/boundary are operator-declared and unvalidated, and external
values are independent of SOFAR/CHINT with no combined energy balance.

## Device-specific behavior and safeguards

- The panel is created only from a successful configured/enabled measurement
  response (`configured=true`, `enabled=true`). For Labor/another installation
  without a configured Emonio it is omitted (no empty tables).
- Switching devices immediately aborts any in-flight request, clears the
  panel and uses a per-device/generation token guard plus `device_id` query so
  a late response from the previous selection can never render. The previous
  device's values are removed synchronously on the selection event.
- If a previously available source becomes unavailable (controller/network
  error, Emonio `OFFLINE`/`STALE`, or degraded quality), the panel is retained
  with explicit status and an alert; last-observed values remain visibly
  marked stale (`data-stale=true`, muted styling) and are never presented as
  current. Quality warnings produce explicit `DEGRADED` status.
- Only the existing authenticated Viewer proxy is used; no writes, controls or
  direct device sockets are added.

## Performance

- Uses the shared `createRefreshScheduler` at ~2 s cadence while the panel is
  expanded and visible; no overlapping HTTP requests; abort on device switch
  and hidden tab; visibility reconciliation on return.
- Collapsed, Focus-hidden or browser-hidden panels perform no polling or
  rendering and resume on reveal. The timer itself is a lightweight check.
- The panel DOM skeleton is created once per active configured device and
  refreshed in place (text/content updates only), without rebuilding the
  workspace or touching existing History code/performance.
- Only the latest response/snapshot is kept in memory; no persistent history
  or database is introduced.

## Limitations and deferred work

- Read-only visualization only; no external battery/active-power regulation,
  no new strategy, no controller/gateway/owner/Toshi changes.
- No external measurement history/chart integration or branch energy balance.
- Phase mapping and electrical sign interpretation remain operator-declared
  until independent physical validation; directional active-power colors are
  withheld/neutral for this external boundary.
- Existing external values are not used for SOFAR or CHINT qualification,
  aggregate calculations or exports.

## Focused verification

`tests/test_external_emonio_viewer.py` covers:
- Viewer proxy 404/not-supported conversion and successful measurement wrapper;
- static contract (proxy endpoint, scheduler reuse, no direct device routes);
- synthetic browser rendering with exact signed totals/phases, units, quality,
  timestamps, calculated residuals and 16-word raw evidence per block;
- theme switching (dark/light), responsive viewports, workspace panel
  placement/collapse/summary and in-place DOM updates across live refreshes;
- device switching to an unconfigured installation removing the panel and
  preventing previous-selection values, plus unavailable/degraded/stale
  retention and hidden-tab polling suspension.

Affected existing workspace/focus/theme/accessibility/performance/backend tests
were run focused; no production or physical-device test was performed during
implementation.
