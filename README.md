# ARI SOFAR Monitor

**Version 0.9.2 — Database Performance and Architectural Hardening** is the
published release. It adds five measured additive schema-v9 indexes, bounded
indexed query access and compact API projections, serialized evidence-preserving
migration with backup/check/restore tooling, lower-write-amplification
persistence while preserving raw-before-decode durability, backend-authoritative
counter interpretation, stored per-sample historical energy eligibility,
catalogue-aware historical calculation reconstruction with conservative
withholding, a display-only vector angle, centralized transport construction
(SOLARMAN v5 only; RTU/TCP remain unsupported) and structured redacted logging.
No electrical formula, sign convention, unit, phase identity, raw evidence,
export format/precision, theme, acquisition cadence or retention default
changed, and no new mandatory runtime dependencies were added. Final
verification: **617 passed, 6 skipped, 0 failed** (browser acceptance 178
passed, 6 skipped; 33 new targeted cases). See
[v0.9.2 performance and architecture](docs/v0.9.2-performance-architecture.md),
[database migration](docs/v0.9.2-database-migration.md),
[backup and recovery](docs/v0.9.2-backup-recovery.md),
[benchmark methodology](docs/v0.9.2-benchmark-methodology.md),
[implementation report](docs/v0.9.2-implementation-report.md) and
[final acceptance review](docs/v0.9.2-acceptance-review.md).

Important interpretation limits of this release: UTC counter date boundaries
are an explicit comparison basis and are **not confirmed physical
inverter-local reset boundaries** (the inverter reset timezone remains
unresolved); out-of-range calculated power factors (`|PF| > 1`) are preserved
unchanged with `outside_expected_range`, are **not silently clamped**, and are
not presented as validated conventional power factors; batching preserves the
raw-before-decode durability guarantee while the interval between receipt of an
individual response and its durable commit may span the essential response
collection batch; the million-cycle benchmark uses **reduced measurement
density and RAM-backed (tmpfs) storage** and only **three repeated
observations**; production migration duration and storage requirements depend
on the actual database, filesystem and workload and must be measured during the
separate operator-authorized deployment.

The previous **v0.9.1 — Verified Quality and Reliability Improvements** release
resolved config-relative paths and legacy database conflicts, validated device
configuration conservatively, centralized measurement qualification metadata,
bounded and offloaded HTTP exports, fixed Raw Internal and stale-drawer
behavior, clarified acquisition versus chart controls and status vocabulary,
and added offline/browser regressions. It changed no electrical formula, sign,
unit, phase identity, raw evidence, schema, theme, acquisition cadence or
retention rule and added no mandatory runtime dependency. See
[v0.9.1 quality and reliability](docs/v0.9.1-quality-reliability.md) and the
[v0.9.1 implementation report](docs/v0.9.1-implementation-report.md).

Version 0.9.0 adopts the complete **ARI Emonio Viewer v0.4.32 theme system**:
Dark (default), Light and Instrument themes selected by the compact
half-filled-circle control in the status header. The choice persists locally,
restores on reopen without theme flashing, and updates all SOFAR panels,
measurement bars, charts, diagnostics, drawers, raw tables, tooltips and
controls immediately without reload or any new device request. SOFAR keeps its
own electrical quantity, active-power sign and phase identity semantics in
every theme. See [theme system](docs/v0.9.0-theme-system.md).

Version 0.8.3.1 corrects the availability gate for the experimental PCC
reconstruction introduced in v0.8.3 without changing any electrical formula or
symbol. Inverter phase estimated reactive magnitude `|Q|_est ≈ √(S² − P²)`
remains in var with `*≈` (and `†` when source-qualified), while N stays
non-active VA and signed reactive direction remains unresolved. Experimental
PCC phase voltage `U_PCC,Lx_est ≈ U_INV,Lx` (`≈`) and PCC phase S/PF/N/`|Q|_est`
(`*≈`) now use the most recent valid stored `inverter_operating_state = 2`
observation at or before the measurement cycle within an explicit 60 s freshness
bound, so separately scheduled/deferred state acquisition no longer hides
reconstruction between valid state observations. Historical reconstruction
never substitutes a later/live state; known incompatible state, stale state
after 60 s, unsupported/invalid sources, missing inputs and non-co-located
blocks withhold with the exact reason exposed in tooltips and technical
disclosure. Direct reported PCC voltage still takes precedence. Calculation
version is `ari-sofar-calculations/0.8.3.1`; existing calculations, signs,
summaries, totals, energy rules, retention, acquisition cadence and schema v8
are unchanged. See
[PCC reconstruction availability correction](docs/v0.8.3.1-pcc-reconstruction-availability.md).

Version 0.8.2 separates electrical quantity identity from measurement origin and
qualification. Electrical quantity/sign colours are restored on live values and
animated bars, permanent DIAG badges and diagnostic colour overrides are
removed, and a restrained symbol language identifies origin and qualification:
no symbol for directly reported measurements, `*` for calculations by ARI SOFAR
Monitor, `†` for diagnostic or unvalidated sources, `≈` for estimated
quantities using an explicit assumption, and `—` for unavailable measurements.
Symbols are muted, accessible by mouse/keyboard/assistive technology, explained
by one legend near the measurement workspace and backed by detailed
calculation/formula/source/assumption tooltips and sample-inspector evidence.

Version 0.8.1 corrects dynamic **Measurement History Focus Mode geometry**.
Switching from a power measurement with an energy summary, such as Battery
P(t), to a measurement without one, such as Battery I(t) or U(t), now expands
the plot into the freed workspace instead of collapsing it to an ordinary-height
chart with empty space below. The focused history panel now uses a common flex
column layout driven by the actual visible controls and summary height; no
measurement-specific geometry rules or fixed plot heights are used. Acquisition,
electrical calculations, measurement evidence, schema, retention, Four-Quadrant
Focus Mode and the accepted visual language are unchanged.

Version 0.8.0 added **Measurement Focus Mode** for the Measurement history and
Four-quadrant power diagram panels. Each header has a maximize control directly
beside the fold arrow; one click expands the existing panel instance to the
available workspace, and one click on restore or Escape returns to the previous
layout. Focus Mode is temporary, presentation-only and never persisted across a
full browser reload. Version 0.7.8.1 remains a previous validated stable release,
including individual device Pause/Resume and its acquisition-state UI correction.
Version 0.7.8 adds
independent Pause and Resume controls for each configured
acquisition device. A paused device makes zero new communication requests,
keeps its last stored measurements and history, and does not block other
devices. The requested state is persisted across browser and service restarts.
Rolling measurement retention remains available, with a 24-hour
window by default
for new installations, selectable from 6 hours to 7 days, or unlimited. Expired
measurement evidence is removed automatically in bounded background batches
while the latest device knowledge and the full measurement resolution inside the
window are preserved. Existing installations without a retention setting remain
non-destructive until explicitly activated. It is the same local
ARI/Labor electrical workstation: read-only,
function-code-03 acquisition of SOFAR HYD inverters through their SOLARMAN
loggers, versioned SQLite evidence with rolling retention, and a browser that only reads persisted
data. Closing a tab does not stop independent inverter workers. No cloud
integration, external assets or Node build is required.

The **v0.8.3 release** reconstructs only experimental estimated magnitudes.
It adds inverter phase `|Q|_est ≈ √(S² − P²)` (var, `*≈`, `*†≈` when source
qualified) while retaining N in VA and keeping signed Q direction unresolved.
PCC phase `U_PCC_est ≈ U_INV` (`≈`) and estimated S/PF/N/`|Q|_est` (`*≈`) are
available with same-block PCC evidence and valid grid-connected state (v0.8.3.1
uses the latest state at or before the cycle within 60 s); direct reported PCC
voltage takes precedence, and unknown/EPS/stale/mismatched evidence intentionally
withholds with its reason disclosed. No estimated total or unsigned
reactive total is fabricated. All new quantities carry complete additive
provenance and are available through live tables, Measurement History, sample
inspector, tooltips, Four-Quadrant numeric readouts and an opt-in calculated
CSV/JSONL export layer with full precision. See
[experimental electrical reconstruction](docs/v0.8.3-experimental-electrical-reconstruction.md).

The **v0.8.2 release** refines measurement presentation and calculation
transparency. It adds one centralized origin/qualification presentation layer
and the symbol legend `*` calculated, `†` diagnostic/unvalidated source, `≈`
explicit-assumption estimate, `—` unavailable. Direct reported values have no
symbol; diagnostic mask-unsupported phase active power is `†`; diagnostic
derived nonactive/PF are `*†`; calculated apparent/nonactive/PF remain `*`;
battery nominal capacity candidate is `*≈` when present. Live tables, history
legends, sample inspector and quadrant readouts use the same semantics while
preserving accepted measurement colors, animated bar geometry, raw evidence and
machine-readable export fields. See
[measurement origin and quality indicators](docs/v0.8.2-measurement-origin-quality.md).

The **v0.8.1 release** fixes the reported Measurement History Focus Mode
geometry defect. The focused history panel previously used a fixed five-row CSS
grid; when the energy summary became hidden for non-power or diagnostic
measurements, the plot workspace occupied the fourth `auto` row and the final
`minmax(0, 1fr)` row stayed empty, shrinking the chart to its minimum height.
The focused panel is now a flex column where every visible header, meta row,
control row and applicable energy summary takes only its actual height and the
plot workspace always receives the remaining height. Plot dimensions, axes,
tick density, pointer mapping and sample-inspector placement recalculate from
the actual workspace across every measurement group/type, delayed responses,
empty/unavailable states, device switches, browser resizes and repeated
enter/exit cycles. See
[dynamic Focus Mode geometry](docs/v0.8.1-dynamic-focus-geometry.md).

The **v0.8.0 release** introduces analytical Focus Mode. Measurement History
recalculates its actual SVG plotting geometry (width, height, margins, grid and
tick density, pointer mapping) from the available workspace instead of scaling a
fixed chart. The Four-Quadrant Diagram uses equal pixel-per-unit P and Q scaling
with a larger proportional square plot and preserves every vector angle,
quadrant and magnitude. Focus mode keeps the application header, device
selection and acquisition controls visible, survives device switching, preserves
folded states and pinned samples, and suppresses hidden-panel rendering,
hidden-bar animation and hidden-history requests. See
[Focus Mode](docs/v0.8.0-focus-mode.md).

The **v0.7.8.1 release** corrects acquisition-state synchronization. A delayed
`/latest` response can no longer replace the authoritative Paused/Resuming state
with cached online information. Acquisition-state rendering now has device/timestamp
authority, pending-request gating and independent transition polling. See
[acquisition-state UI correction](docs/v0.7.8.1-acquisition-state-ui-correction.md).

The **v0.7.8 release** adds per-device local acquisition control. Pause closes
an atomic request gate, lets the outstanding transaction finish, releases the
socket and parks the worker on an event; Resume reconnects through the existing
transport and scheduler. State is persisted per stable device ID in an atomic
sidecar; a paused device is silent at startup and creates a genuine historical
gap. See
[device acquisition control](docs/v0.7.8-device-acquisition-control.md).

The **v0.7.7 release** is the performance and resource optimization milestone.
Its dominant fix is an additive schema-v8 index for failure-marker history,
which reduced a measured 195–298 ms query to about 1 ms. Browser cycle events
are coalesced, duplicate polling is removed, collapsed/hidden history is not
fetched, and animated bars use cached transformed segments at a bounded frame
rate. See
[performance optimization](docs/v0.7.7-performance-optimization.md).

The **v0.7.6 release** introduces rolling measurement retention in the
acquisition service. The Settings drawer shows database size, available disk
space, recorded history, cleanup status and a compact retention selector;
changing to a shorter period requires explicit confirmation. Cleanup uses
short SQLite transactions, indexed UTC cutoffs, a single non-overlapping job and
persistent device knowledge (latest cycles, blocks and auxiliary observations)
outside the rolling window. No schema migration, automatic VACUUM or automatic
backup was added. See
[rolling measurement retention](docs/v0.7.6-rolling-retention.md).

The **v0.7.5 release** applies the approved quantity palette
(`--quantity-voltage`, `--quantity-current`, `--quantity-reactive`,
`--quantity-apparent`, `--quantity-nonactive`, `--quantity-pf`,
`--quantity-frequency`, `--quantity-soc`, `--quantity-zero`), the active-power
sign colours (`--power-positive` red, `--power-negative` green) and the
phase/channel colours (`--phase-l1/l2/l3/total`, Total silver-white). Pink is
removed. Bars keep their accepted geometry, animation and signed behaviour; only
the semantic colour assignment changed. See
[measurement colour language](docs/v0.7.5-measurement-color-language.md).

The **v0.7.4 release** adopts the Emonio Instrument palette, typography and
table geometry: 13.12 px bold tabular measurement values, 9.28 px letter-spaced
labels, 20 px rows, 29 px panel headers, 3 px panel radii, deeper charcoal
surfaces with green-tinted borders and inset plots. The accepted animated bars,
phase colours and sign semantics are unchanged. See
[Emonio visual alignment](docs/v0.7.4-emonio-visual-alignment.md).

The **v0.7.3 release** refines the whole interface: a compact primary header
with technical status on demand, measurement-first panel headers with consistent
26 px rows and far-right chevrons, a redesigned internal panel with a
human-readable operating state and no permanent acquisition box, accessible ⓘ
explanations for sign conventions and calculated values, a focused sample
inspector, and energy sections only where energy is meaningful. Technical
evidence remains in the Technical disclosures, Device details and Raw evidence.
See
[professional interface refinement](docs/v0.7.3-interface-hierarchy.md).

The **v0.7.2 release** adds independently collapsible AC, PCC, DC input,
battery, internal, four-quadrant and measurement-history panels with live
collapsed summaries, global expand/collapse/reset controls, browser-local
preferences and deferred chart rendering. See
[collapsible workspace panels](docs/v0.7.2-workspace-panels.md).

The **v0.7.1 release** keeps the v0.7.0 history groups and trend computation,
and repairs how they are presented: instantaneous power always shows the
sample-integrated energy table (counter statistics appear only for device
counters), counter and smoothing controls are shown only in their own context,
and the derived trend is a thicker monotone display curve over smaller, faded
samples. See
[v0.7.1 history integrity](docs/v0.7.1-history-integrity.md).

The **v0.7.0 release** extends the measurement-history workspace with BMS,
internal-diagnostic, system-diagnostic and device-energy-counter history, splits
the display into authoritative samples, an optional step/hold signal trace and an
independent derived trend (rolling mean or median, 5–60 s window, broken at
missing coverage), and presents cumulative counters as staircases with a derived
increment view. See
[history and trend design](docs/v0.7.0-history-trends.md).

The **v0.6.5 release** keeps the v0.6.4 extended-diagnostics acquisition and
repairs how it is presented: an in-progress or failed snapshot never replaces
the last completed observation, fault coverage is reported per reviewed,
supported, read and unsupported word (never a fault-free conclusion from zero
coverage), freshness distinguishes the target interval from the observation age,
unresolved quantities such as the BMS capacity unit are shown as raw values with
their open hypotheses, and Device details has a measurement summary plus
collapsed technical register evidence. See
[diagnostic integrity](docs/v0.6.5-diagnostic-integrity.md).

The **v0.6.4 release** added opt-in extended diagnostics: inverter
fault words and the V1.22 fault map, twelve device-reported energy counters,
internal electrical diagnostics, independent BMS measurements, system
temperature/runtime/clock values, battery limits/protocol and PCC context. The
new acquisition remains separate from the essential 1-second plan, was
physically accepted in a bounded procedure and is activated with
`diagnostics_policy = "adaptive"`. Acceptance does not validate semantics, so
every new value stays `documented_unverified`. Stored Device
details evidence (Overview, Internal measurements, Battery/BMS, PCC & meter,
Firmware & identity, Raw evidence) is independent of the diagnostics policy; a
disabled policy only changes the new diagnostic sections. See
[diagnostics acquisition](docs/diagnostics-acquisition.md), the
[v0.6.5 integrity and semantic findings](docs/v0.6.5-diagnostic-integrity.md),
the [v0.7.0 history and trend design](docs/v0.7.0-history-trends.md), the
[v0.7.1 visualization and integrity findings](docs/v0.7.1-history-integrity.md),
the [v0.7.2 collapsible workspace panels](docs/v0.7.2-workspace-panels.md), the
[v0.7.3 interface hierarchy](docs/v0.7.3-interface-hierarchy.md), the
[v0.7.4 Emonio visual alignment](docs/v0.7.4-emonio-visual-alignment.md), the
[v0.7.5 measurement colour language](docs/v0.7.5-measurement-color-language.md),
the [v0.7.6 rolling measurement retention](docs/v0.7.6-rolling-retention.md),
the [v0.7.7 performance optimization](docs/v0.7.7-performance-optimization.md),
the [v0.7.8 device acquisition control](docs/v0.7.8-device-acquisition-control.md),
the [v0.7.8.1 acquisition-state UI correction](docs/v0.7.8.1-acquisition-state-ui-correction.md),
the [v0.8.0 Focus Mode](docs/v0.8.0-focus-mode.md),
the [v0.8.1 dynamic Focus Mode geometry](docs/v0.8.1-dynamic-focus-geometry.md),
the [v0.8.2 measurement origin and quality indicators](docs/v0.8.2-measurement-origin-quality.md),
the [v0.8.3.1 PCC reconstruction availability correction](docs/v0.8.3.1-pcc-reconstruction-availability.md),
the [v0.8.3 experimental electrical reconstruction](docs/v0.8.3-experimental-electrical-reconstruction.md),
the [v0.9.0 theme system](docs/v0.9.0-theme-system.md),
the [physical acceptance record](docs/v0.6.4-physical-acceptance-record.md) and
the [re-usable acceptance procedure](docs/v0.6.4-physical-acceptance.md).

v0.6.3 extends the existing animated measurement bars to DC input and battery rows and adds an optional chronological trend overlay to the historical charts. v0.6.2 added diagnostic-only presentation of Labor’s mask-unsupported phase active power, with bounded PF/N arithmetic and explicit exclusion from qualified aggregates and energy integration. v0.6.1 added a compact main-workspace Internal inverter panel, independent latest-success presentation for DC bus and operating state, tabbed Device details, filterable raw evidence and direct history navigation. v0.6.0 added an **independent passive CHINT DTSU666 measurement-source path**.
It parses existing inverter-to-meter Modbus RTU traffic without transmitting,
stores raw frames before decoding in a separate meter SQLite database, exposes
read-only status/history/raw-frame views and performs an explicitly asynchronous
comparison with inverter-reported PCC values. No physical CHINT capture has been
performed; all shipped CHINT observations are clearly labelled synthetic
fixtures. The operational inverter schema v8, existing device identities,
acquisition architecture and calculation-eligibility policy are unchanged. See
[CHINT integration](docs/chint-integration.md) and the
[physical integration procedure](docs/chint-physical-integration.md).

## Install

Requires Python 3.12+. From the repository root:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test,solarman]'
cp config.example.toml config.toml
# Edit config.toml with the locally reachable logger address and actual logger serials.
```

Set `ARI_SOFAR_CONFIG` or pass `--config PATH` to use another configuration. The database path is configurable in TOML.

## Workstation

```bash
./start-sofar-monitor.sh
# or after installation:
ari-sofar --config config.toml serve --host 127.0.0.1 --port 8788
```

Open `http://127.0.0.1:8788/`. The startup script does not overwrite your configuration or database. It installs the pinned runtime and transport dependencies in `.venv` if necessary. Stop with Ctrl+C. **One application service per configured logger per workstation** is enforced locally; do not run the CLI acquisition concurrently with the service. Local locks cannot coordinate another computer accessing the same inverter. Assign one authoritative acquisition workstation at a time.

For private-network access, set `ARI_SOFAR_WEB_TOKEN` to a strong local secret and pass `--host` with a private interface address. HTTP Basic authentication on plain HTTP does **not** encrypt credentials; use a trusted network or a secure tunnel. Never expose the server or logger ports to the public internet. Default loopback binding requires no token. No endpoint performs Modbus writes or scanning.

The interface provides the complete ARI Emonio Viewer v0.4.32 Dark, Light and Instrument theme system with independently implemented SOFAR-specific measurement panels and drawers. The reference has a **source-available license restricting company use**; no reference source code is copied. See [theme system](docs/v0.9.0-theme-system.md), [visual compatibility](docs/design-compatibility.md), [API](docs/web-api.md), and [architecture](docs/architecture.md).

The history workspace plots available L1/L2/L3 and independently reported TOTAL channels together. Choose AC, PV INTERFACE or BATTERY; AC offers P/Q/|Q|est/U/I/S/N/PF/f and INVERTER AC/PCC location controls, including experimental estimated channels whose stored applicability is resolved per recorded cycle. Unavailable combinations (such as total current or estimated totals) are disabled, not fabricated. Phase visibility, windows from 30 seconds to 60 minutes, manual Y bounds, keyboard sample navigation, **Pause chart / Resume chart** and a compact inspector with expandable complete provenance are independent of acquisition. Live-follow chart refresh is explicitly labelled as at most every 4 s (`Live · chart refreshes ≤4 s`) and uses incremental tails after the initial window; it does not change the acquisition cadence. **Return to live** is disabled when already live with no pinned selection, and resuming the chart preserves the selected/pinned sample. **Pause acquisition / Resume acquisition** in the device strip is the separate acquisition worker control. A clicked sample remains pinned until explicitly changed or the measurement/device context changes. Identity colors describe phases; green/yellow signed number colors describe **arithmetic signs only**. Displays round to engineering precision, while original values and exports remain unchanged. The energy panel reports signed E+/E−/net **per visible measured power series** and coverage against the complete requested time interval; it never extrapolates beyond observed samples.

### Focus Mode

Measurement History and the Four-Quadrant Diagram each have a subtle maximize
button immediately to the left of the folding arrow (`[title] … [Maximize]
[Fold]`). Maximize enters a temporary native workspace view that hides the other
workspace panels while keeping the application header, device selector,
communication/acquisition controls and footer accessible. The existing panel
instance and its chart instance are resized and re-rendered in place; no modal,
new window/tab, duplicated visualization, browser fullscreen API or new control
set is used. The maximize button tooltip reads `Enter focus mode`. The restore
button replaces it and reads `Exit focus mode (Esc)`.

- **Entering** preserves the ordinary workspace layout, all panel folding
  states, the previous scroll position, selected device, visualization
  settings and pinned samples. A previously collapsed panel is temporarily
  exposed without changing its saved folded preference or persistent layout.
- **Exiting** with the restore button or `Escape` restores the previous layout,
  folding states and previous scroll position where practical, recalculates the
  ordinary panel dimensions and returns keyboard focus to that panel's focus
  control. `Escape` first dismisses an open drawer, dialog or context popover;
  a second `Escape` leaves Focus Mode.
- **Device interaction** stays focused when switching configured devices and
  continues through the existing generation/device authority safeguards.
  Paused, offline, empty-history and expired-history devices keep their explicit
  state; Focus Mode never resumes acquisition or fabricates values.
- **Measurement History** recalculates the plot's viewBox, plot width/height,
  margins, grid spacing, tick-label density and pointer-to-sample mapping from
  the available width and height. The focused panel is a flex column, so
  hidden control rows or an inapplicable energy summary reserve no space and
  the plot expands into the freed height for every measurement type. All
  existing measurement, channel, time-range, layer, trend, rolling-window,
  counter, energy and sample-inspection controls remain authoritative. The
  sample inspector sits beside the plot at equal workspace height on wide
  displays (even when raw details expand) and below it on narrow layouts.
- **Four-Quadrant Diagram** preserves the existing electrical values, phase
  identification, sign conventions, quadrant interpretation and scale
  behaviour. P and Q use identical pixel-per-unit scaling, so a P = Q vector
  remains at 45° and quadrant geometry is never stretched. The proportional
  square plot expands into the available workspace; wide screens keep the
  numerical readout beside it.
- **Responsive geometry** recalculates on entering/leaving focus, browser resize,
  orientation change, device/layout change and short or narrow viewports through
  a coalesced `ResizeObserver`. Desktop viewports maximize the useful plot area;
  narrow or short viewports allow practical page scrolling rather than clipping
  controls or the restore button. There is no horizontal page overflow.
- **Performance** preserves v0.7.7 coalescing and scheduling. Hidden workspace
  panels are not redrawn, hidden measurement-bar animation is suspended without
  pausing acquisition, and while Four-Quadrant focus hides Measurement History
  its periodic history requests are suppressed and any in-flight history request
  is aborted. Backend acquisition and diagnostic scheduling are untouched.
- **Persistence** is intentionally temporary: Focus Mode is in memory only and
  is not restored after a full browser reload. Existing folded-panel preferences
  and scroll restoration remain intact.

See the [v0.8.0 Focus Mode design and acceptance](docs/v0.8.0-focus-mode.md)
the [v0.8.2 origin and quality indicators](docs/v0.8.2-measurement-origin-quality.md), the
[v0.8.3 experimental electrical reconstruction](docs/v0.8.3-experimental-electrical-reconstruction.md), and the
[v0.8.3.1 PCC reconstruction availability correction](docs/v0.8.3.1-pcc-reconstruction-availability.md).

The new SETTINGS and ENERGY utility drawers inspect **stored read-only auxiliary snapshots** and daily counters, with exact original words in expandable evidence. Browser “refresh stored evidence” requeries SQLite; it **does not acquire settings from an inverter**. Comparison marks raw-word differences separately from confirmed comparable differences; firmware applicability and physical semantics remain provisional. The DEVICE drawer labels locally configured reference separately from physically acquired inverter values.

For **opt-in** one-second operating-state capture, set each private `[[devices]].catalogue` to `sofar_hyd_g3_v03` in your ignored `config.toml` after backing up the database, then restart the service. This adds a documented FC03 `0x0404` read **after** the established AC/PV/battery requests per cycle; it does not change inverter settings. The old catalogue remains intact and retains the old three-request schedule. `/api/v1/devices/{device_id}/operating-transitions` reports exact adjacent completed cycles when a state code changes; it cannot know the actual physical instant of a transition.

Only with explicit operator confirmation of sole cross-workstation logger ownership and the service stopped, a separately bounded research run can be performed from the repository root:

```bash
python tools/auxiliary_acceptance.py --config config.toml --confirm-exclusive-ownership
python tools/state_transition_acceptance.py --config config.toml --confirm-exclusive-ownership --cycles 20
```

Both tools use local ownership locks, function code 03 only, raw-first evidence storage and two independent device threads; they are **not** unrestricted register scanners. The first uses a reviewed capability-gated allowlist with at most one auxiliary read after each electrical cycle. Neither tool is invoked by a browser. Do not start them while another workstation owns either logger or while the local service is running. See [protocol definitions](docs/inverter-configuration-registers.md), [firmware compatibility](docs/firmware-compatibility.md), [auxiliary scheduling](docs/auxiliary-acquisition.md), [transition research](docs/on-grid-transition-research.md) and [unresolved definitions](docs/unresolved-register-definitions.md).

Run offline checks with `python -m pytest -q`; optional Chromium browser tests require `pip install -e '.[browser]'` and `python -m playwright install chromium` (testing only, not runtime). For deliberately bounded, **physical** read-only acceptance, see `python tools/hardware_acceptance.py --help`. Do not run physical acceptance if another workstation owns acquisition.

## CHINT DTSU666 passive evidence

The CHINT path is separate from inverter acquisition. It accepts only bytes from
an external receive-only tap and has no transmit method. The local private meter
registry associates each meter with one installation; the service never opens a
meter interface and browsers only query persisted evidence.

```bash
# Offline synthetic demonstration, no serial or network device is contacted
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo --serve --port 8790

# Replay a captured JSONL stream (no transmission)
ari-sofar --config config.toml meters replay \
  --registry /path/to/meters.toml --meter <meter-id> \
  --capture /path/to/capture.jsonl --database /path/to/meters.sqlite \
  --mode passive_capture --source-label passive_capture
```

Use `ARI_SOFAR_METERS` / `ARI_SOFAR_METER_DB` or optional `meter_registry` /
`meter_database` settings to point the service at local private meter files.
Do not commit real meter serials, captures or operational databases. Physical
capture requires an isolated receive-only listener, exclusive bus ownership,
operator authorization and observed serial parameters; see
[CHINT physical integration](docs/chint-physical-integration.md).

## CLI

```bash
ari-sofar devices list
ari-sofar devices test --device inverter_lab
ari-sofar registers list
ari-sofar acquire --device inverter_lab --once
ari-sofar acquire --device inverter_lab --cycles 60
ari-sofar acquire --device inverter_lab
ari-sofar acquire --all
ari-sofar status
ari-sofar meters list
ari-sofar meters status
ari-sofar meters frames --meter <meter-id> --limit 50
ari-sofar meters compare --meter <meter-id> --start ... --end ...
ari-sofar export --device inverter_lab
ari-sofar export --device inverter_lab --raw --format csv
ari-sofar export --device inverter_lab --raw --format jsonl
ari-sofar export --device inverter_lab --calculated --format jsonl
```

HTTP export is bounded to **24 hours per request**, admits at most **4 concurrent exports per service process** (excess requests return HTTP 429), and runs in a producer thread with a bounded queue so it does not block the local HTTP/WebSocket event loop; the browser form validates layer/format/range and shows server/network errors inline. Use the CLI `ari-sofar export` commands above for longer research intervals; CLI export retains the shared byte-identical serializer and is not subject to the HTTP window limit.

Database operational commands (all require an explicit isolated/test or operator-authorized path; they never overwrite an existing destination and never migrate production automatically):

```bash
ari-sofar --config config.toml check-db [--full] [--skip-foreign-keys]
ari-sofar --config config.toml backup --output /new/path/evidence-backup.sqlite [--full-check]
ari-sofar restore --source /new/path/evidence-backup.sqlite --destination /new/path/restored.sqlite
```

See [backup and recovery](docs/v0.9.2-backup-recovery.md) for sidecar, verification-cost and offline restore/replacement procedures.

Relative paths in `config.toml` (`database`, `catalogue`, `meter_database`, `meter_registry` and per-device metadata/diagnostics catalogues) resolve against the configuration file's directory, not the process working directory. Absolute paths are preserved. If a legacy working-directory-relative database exists at a different path, startup refuses to switch silently and reports the conflict without moving or copying files. Explicit `ARI_SOFAR_METERS` / `ARI_SOFAR_METER_DB` and CLI meter path overrides keep their documented explicit meaning.

Acquisition is read-only, uses only function code 03, and requests the three tested blocks serially per cycle. `--once` and `--cycles N` are bounded attempts and terminate even when connection establishment fails. `--raw` with `acquire` includes response words in terminal output. Each device resolves and validates its own catalogue; equal values on separate devices are not assumed to have equal semantics.

The database schema is versioned. The published v0.9.2 operational schema is **v9** (additive query indexes only; no evidence row rewrite) with serialized migration ownership and version re-check; v0.9.1 used schema v8 (failure-marker block index), and earlier migrations added discovery/lifecycle state, auxiliary snapshots/raw blocks and provenance metadata without rewriting original evidence. Existing production deployments remain schema v8 until a separately authorized migration; older v0.9.1 binaries refuse schema v9 rather than downgrade, so migration requires a verified schema-v8 backup for rollback. Back up valuable databases first (`ari-sofar backup`, `ari-sofar check-db`, `ari-sofar restore`) and see [configuration evidence](docs/configuration-evidence.md), [architecture](docs/architecture.md) and [v0.9.2 database migration](docs/v0.9.2-database-migration.md). Production migration duration and storage requirements depend on the actual database/disk/WAL characteristics.

The tracked laboratory fixture is a sanitized public test copy: its logger serial is replaced, while electrical register words and timestamps are retained. The unmodified original remains local under the ignored `.private-evidence/` directory. The original fixture was included in the already-published v0.1.0 commit; removing it from the current tree does not erase the old public Git object. Repository owners should treat that serial as previously exposed and rotate/assess it as appropriate. Git history is not rewritten automatically.

## Integrity and uncertainty

See [AGENTS.md](AGENTS.md), [measurement integrity](docs/measurement-integrity.md), [architecture](docs/architecture.md), [register validation](docs/register-validation.md), [hardware evidence](docs/hardware-evidence.md), the [measurement-source architecture](docs/measurement-source-architecture.md), the [reactive power investigation](docs/reactive-power-investigation.md), [battery and BMS coverage](docs/battery-bms-coverage.md), [capability-mask semantics](docs/capability-mask-semantics.md), the [bounded acquisition plan](docs/acquisition-plan.md), the [CHINT communication research](docs/chint-communication-research.md), the [CHINT integration](docs/chint-integration.md), the [CHINT physical integration procedure](docs/chint-physical-integration.md), the [v0.6.0 offline acceptance record](docs/v0.6.0-offline-acceptance.md), the [v0.6.1 measurement-visibility acceptance record](docs/v0.6.1-ui-acceptance.md), the [v0.6.2 diagnostic phase-power policy](docs/v0.6.2-diagnostic-phase-power.md), the [v0.6.3 visual upgrade](docs/v0.6.3-visual-upgrade.md), the [v0.6.4 diagnostics acquisition design](docs/diagnostics-acquisition.md), the [v0.6.5 diagnostic integrity findings](docs/v0.6.5-diagnostic-integrity.md), the [v0.7.0 history and trend design](docs/v0.7.0-history-trends.md), the [v0.7.1 visualization and integrity findings](docs/v0.7.1-history-integrity.md),
the [v0.7.2 collapsible workspace panels](docs/v0.7.2-workspace-panels.md), the [v0.7.3 interface hierarchy](docs/v0.7.3-interface-hierarchy.md), the [v0.7.4 Emonio visual alignment](docs/v0.7.4-emonio-visual-alignment.md), the [v0.7.5 measurement colour language](docs/v0.7.5-measurement-color-language.md), the [v0.7.6 rolling measurement retention](docs/v0.7.6-rolling-retention.md), the [v0.7.7 performance optimization](docs/v0.7.7-performance-optimization.md), the [v0.7.8 device acquisition control](docs/v0.7.8-device-acquisition-control.md), the [v0.7.8.1 acquisition-state UI correction](docs/v0.7.8.1-acquisition-state-ui-correction.md), the [v0.8.0 Focus Mode](docs/v0.8.0-focus-mode.md), the [v0.8.1 dynamic Focus Mode geometry](docs/v0.8.1-dynamic-focus-geometry.md), the [v0.8.2 measurement origin and quality indicators](docs/v0.8.2-measurement-origin-quality.md), the [v0.8.3.1 PCC reconstruction availability correction](docs/v0.8.3.1-pcc-reconstruction-availability.md),
the [v0.8.3 experimental electrical reconstruction](docs/v0.8.3-experimental-electrical-reconstruction.md), the [v0.9.0 theme system](docs/v0.9.0-theme-system.md), the [v0.9.1 quality and reliability](docs/v0.9.1-quality-reliability.md), the [v0.9.2 performance and architecture](docs/v0.9.2-performance-architecture.md), the [v0.9.2 database migration](docs/v0.9.2-database-migration.md), the [v0.9.2 backup and recovery](docs/v0.9.2-backup-recovery.md), the [v0.9.2 benchmark methodology](docs/v0.9.2-benchmark-methodology.md), the [v0.9.2 implementation report](docs/v0.9.2-implementation-report.md), the [v0.9.2 final acceptance review](docs/v0.9.2-acceptance-review.md), the [v0.6.4 physical acceptance record](docs/v0.6.4-physical-acceptance-record.md) and [procedure](docs/v0.6.4-physical-acceptance.md), the [operating-state acquisition investigation](docs/operating-state-acquisition.md), the [operational activation procedure](docs/operational-state-activation.md), the [adaptive scheduling design](docs/adaptive-acquisition-scheduling.md), the [internal DC bus research](docs/internal-dc-bus-research.md), the [DC bus integration design](docs/dc-bus-integration-design.md), the [measurement availability inventory](docs/measurement-availability-inventory.md), the [v0.5.0 acceptance procedure](docs/v0.5.0-acceptance.md), the [v0.5.0 browser acceptance](docs/v0.5.0-browser-acceptance.md), the [offline electrical consistency analysis](docs/electrical-consistency-analysis.md) and the optional, development-only [Emonio validation procedure](docs/emonia-validation.md). Register definitions marked candidate or provisional are not validated merely because reads succeeded.
