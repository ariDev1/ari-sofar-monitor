# External Emonio measurements in the SOFAR Viewer

Status: **implemented, focused-tested, deployed Viewer-only and operationally
verified on the Workstation Viewer at revision `976dbb5` (deployment
`20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac`); read-only Viewer
visualization only.** The previous `b1cb789` Viewer deployment
(`20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98`) is preserved as the
rollback target. The autonomous EMS controller remains the sole Emonio P3
acquisition owner. No device communication originates in the Viewer, no
measurements are stored in a new database/history, and no
battery/external-power regulation is introduced.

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

## Deployment and live operational acceptance (2027-01-01 UTC)

- **Viewer-only deployment:** `./update-sofar-monitor.sh --branch
  feature/external-emonio-viewer --no-fetch` at `22:11:00` UTC updated only the
  Workstation Viewer to immutable deployment
  `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` (revision
  `976dbb5e0d8921ee825cf6f25885a826a5d7fc96`, clean, pushed). Dependencies were
  unchanged and only `ari-sofar-monitor.service` restarted (PID `9095→50480`).
  Pre-update pointer/unit backup:
  `.ari-sofar-runtime/backups/external-emonio-viewer-20270101T221054Z/`
  (owner-only). Previous `b1cb789` deployment is preserved as rollback target;
  the older `5e4c7f1` deployment/backups remain preserved historically.
- **Application identity:** `/api/v1/application` reported `running_revision`
  `976dbb5e0d8921ee825cf6f25885a826a5d7fc96`, matching `deployment_id`,
  version `0.11.0`, `running_dirty=false`, schema `9`, and matching database
  identity `edd1edfc...`.
- **Live data match:** authenticated Viewer proxy returned contract
  `ari_sofar_emonio_measurement_v1`, assigned device `emonio-d07770`,
  measurement point `heat_pump_feeder_branch_b` rendered as
  `Heat pump · Branch B`, state `ONLINE`/fresh/not stale, quality `VALID`,
  warnings `[]`, sample age `< 1 s`; cycle `611`
  (`2027-01-01T22:14:07.824352+00:00`) displayed totals
  `P=+1631 W`, `Q=-178 var`, `S=1642.4 VA`, `PF=+0.993` and phase P/Q
  A/B/C `+429/+595/+606 W`, `-44/-36/-98 var` matched the API values and
  meter-native signs exactly.
- **Details/raw evidence:** operator-declared provenance, phase mapping
  (`A=L1,B=L2,C=L3`, unvalidated), meter-native sign convention, register map
  `P3-3.0.79-verified`/word order `CDAB`, calculated Σ/Δ residuals marked
  separately `*`, cycle/block timestamps, and 16 raw words per A/B/C/TOTAL block
  (hex matched API words) were verified live.
- **Device isolation:** switching the Viewer to `inverter_lab` (Labor, old
  controller without the endpoint) removed the external panel and left zero
  `emonio-d07770` text; switching back to `inverter_home` restored the panel
  with fresh `ONLINE`/`VALID` values.
- **Performance/visibility:** elapsed request cadence was `2.0 s` with maximum
  one in-flight request; collapsed panel made `0` requests over a 2.8 s sample
  with persisted collapsed state and a populated summary; hidden tab made `0`
  requests and reconciled once on return.
- **Themes/responsive:** Dark→Light background changed and the panel remained
  visible; at `1665×895`, `1024×900`, `768×1024` and `390×844` the panel stayed
  within the viewport with no document overflow, internal table scrolling and
  no page/console errors.
- **Existing Viewer unaffected:** 3 AC matrices, 9 battery rows, History plot
  (476 circles/4 paths) and History series (`exact_raw_reconstructed` /
  `omarchy_raw_reconstruction`, 20 samples) remained healthy. A pre-existing
  History sample-inspector `.sample-value` long source text can widen the
  document on initial selection; this predates the panel and was left unchanged
  to preserve History code/scope. The new panel itself caused no overflow.
- **Autonomous EMS unchanged:** with no Viewer page open, the controller's
  Emonio cycle advanced independently (`548→570→591→611→625`) while
  `/v1/status` remained `overall_status=matches`, `state=active_regulation`,
  `active_regulation=true`, `restoration_required=true` /
  `restoration_verified=false` preserved, `write_count_boot=17` unchanged.
  No controller/EMS, gateway, local acquisition owner, Emonio Viewer,
  Toshi/Labor service, database or physical-write change was performed.

### Viewer rollback procedure (documented, not executed)

Only the Workstation Viewer is rolled back; the controller, Emonio Viewer,
gateways, acquisition owners and Toshi/Labor are unaffected. Either run
`./update-sofar-monitor.sh --rollback` to return to the preserved previous
`b1cb789` deployment
(`20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98`), or restore
`.ari-sofar-runtime/backups/external-emonio-viewer-20270101T221054Z/active.json`
and the unit copy if the pointer/unit itself must be restored, then restart
only `ari-sofar-monitor.service`. The External measurements panel is hidden
automatically on controllers without the endpoint; rolling the Viewer back to
`b1cb789` returns to the previous UI without touching the Stage 1 controller
measurement.
