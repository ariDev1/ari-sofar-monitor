import {canPlotOffThread, drawFrame, invalidateFrame} from "./history-renderer.js";
import {series as querySeries, sample as querySample, cycle as queryCycle,
  energy as queryEnergy, diagnosticHistory as queryDiagnosticHistory,
  calculatedSample as queryCalculatedSample,
  extendedDiagnostics as queryExtendedDiagnostics,
  controlEvents as queryControlEvents,
  localHistory as queryLocalHistory} from "./api.js";
import {formatValue} from "./formatting.js";
import {electricalPresentation, applyElectricalValue, channelMarker}
  from "./color-semantics.js";
import {FIELDS, GROUPS, PHASES, channelFor, seriesFor, isDiagnosticGroup,
  isCounterGroup, diagnosticField, seriesColor, fieldLabel,
  isCalculatedHistoryChannel, isEstimatedHistoryChannel,
  isPersistentHistoryGroup, persistentSeries,
  PERSISTENT_FIELD_LABELS} from "./history-config.js";
import {isPanelCollapsed, isPanelContentHidden, isPanelFocused,
  isPanelHiddenByFocus, onPanelExpanded, onFocusChange, setPanelSummary} from "./workspace.js";
import {rollingTrend, stepPath, monotonePath} from "./trend.js";
import {getBaselineState} from "./baseline.js";
import {niceTickValues} from "./chart.js";
import {applyMeasurementIndicator, measurementIndicator,
  qualificationDescription} from "./measurement-presentation.js";

const SVG = "http://www.w3.org/2000/svg";
const node = (tag, properties = {}) => {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(properties)) el.setAttribute(k, String(v));
  return el;
};
const label = (svg, x, y, value, anchor = "start", style = "chart-label") => {
  const el = node("text", {x, y, "text-anchor": anchor, class: style});
  el.textContent = value;
  svg.append(el);
};
// Diagnostic points are identified by snapshot, timestamp and field; electrical
// measurements keep their exact stored measurement identity.
const identity = item => item.source === "diagnostic"
  ? `${item.device_id}/${item.series_id}/${item.evidence_id}`
  : `${item.device_id}/${item.cycle_id}/${item.block_id}/${item.series_id || item.name}/${item.measurement_id}`;
const timestamp = item => item?.response_received_at || item?.observed_at || item?.recorded_at || "";
const finiteMeasurement = value => {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};
const sampleTimestamp = item => timestamp(item) || null;
const withinSelectedWindow = (sample, start, end) => {
  const at = Date.parse(sampleTimestamp(sample));
  const startMs = Date.parse(start), endMs = Date.parse(end);
  return Number.isFinite(at) && Number.isFinite(startMs) &&
    Number.isFinite(endMs) && at >= startMs && at <= endMs;
};
const ordered = (a, b) => timestamp(a).localeCompare(timestamp(b)) ||
  (a.measurement_id || 0) - (b.measurement_id || 0) ||
  String(a.series_id || a.name).localeCompare(String(b.series_id || b.name));
const element = id => document.getElementById(id);
const utcLabel = value => value ? new Date(value).toLocaleString("en-GB", {
  timeZone: "UTC", day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}) + " UTC" : "—";
const specFor = () => isDiagnosticGroup(state.group) ?
  diagnosticField(state.group, state.field) : null;
// Canonical measurement kind. Every context-sensitive decision derives from
// this, never from a visible label or a leftover control state.
function measurementKind() {
  if (isCounterGroup(state.group)) return "counter";
  if (isDiagnosticGroup(state.group)) return "diagnostic";
  if (state.group === "internal" && state.field === "STATE") return "state";
  return "instantaneous";
}
export function energyDisplayUnit(results) {
  const maximum = Math.max(0, ...results.flatMap(({energy}) =>
    energy?.status === "calculated" ?
      [energy.positive_kwh, energy.negative_kwh, energy.net_kwh].map(Math.abs) : []));
  if (maximum > 0 && maximum < .000001) return {unit: "mWh", factor: 1e6};
  if (maximum < 1) return {unit: "Wh", factor: 1000};
  if (maximum < 1000) return {unit: "kWh", factor: 1};
  return {unit: "MWh", factor: .001};
}
function renderEnergy(results) {
  const target = element("energy-summary");
  target.replaceChildren();
  if (!results.length) { target.textContent = "No visible power series"; return; }
  const {unit, factor} = energyDisplayUnit(results);
  const table = document.createElement("table");
  table.className = "energy-table";
  const header = document.createElement("tr");
  for (const [label, tooltip] of [
    ["Series", "Each row uses its own stored measurement channel; Total is independently reported, not a phase sum"],
    [`E+ (${unit})`, "Positive signed-energy contribution; no import/export direction is inferred"],
    [`E− (${unit})`, "Negative signed-energy contribution; no import/export direction is inferred"],
    [`Net (${unit})`, "Algebraic sum of positive and negative signed-energy contributions"],
    ["Coverage", "Fraction of selected range covered by successful adjacent samples; leading/trailing gaps and failed intervals excluded, never extrapolated"],
  ]) {
    const th = document.createElement("th");
    th.scope = "col"; th.textContent = label; th.title = tooltip;
    header.append(th);
  }
  table.append(header);
  for (const {phase, energy, error} of results) {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.className = "energy-phase";
    name.style.color = `var(--phase-${phase})`;
    name.textContent = state.group === "pv" ? {l1: "PV1", l2: "PV2", total: "Total"}[phase] :
      state.group === "battery" ? "Battery" :
      state.group === "internal" ? "Internal" :
      phase === "total" ? "Total" : phase.toUpperCase();
    name.title = `${energy?.channel || "Unavailable"} · values integrated from that channel's own stored samples`;
    tr.append(name);
    for (const key of ["positive_kwh", "negative_kwh", "net_kwh"]) {
      const td = document.createElement("td");
      td.textContent = energy?.status === "calculated" && energy[key] != null ?
        Number((energy[key] * factor).toPrecision(4)).toString() : "—";
      tr.append(td);
    }
    const coverage = document.createElement("td");
    coverage.textContent = energy?.coverage_fraction != null ?
      `${(energy.coverage_fraction * 100).toFixed(1)}%` : "—";
    coverage.title = error || energy?.reason || energy?.status || "Unavailable";
    tr.append(coverage);
    table.append(tr);
  }
  target.append(table);
}
let historySetup = false;
let plotObserver = null;
let plotResizeFrame = null;
let lastPlotDimensions = {width: 0, height: 0};
let plotModel = {points: [], geometry: null};
export const state = {
  deviceId: null, group: "ac", location: "inverter", field: "P",
  available: new Set(), series: [], samples: [], pages: new Map(), failures: new Map(),
  historyErrors: new Map(), historyUnavailable: new Map(),
  historyResolutions: new Map(), historySessions: new Map(),
  historySources: new Map(),
  localResolution: null, localHistorySource: null,
  reconstructionNotes: new Map(),
  visible: new Set(PHASES), paused: false, follow: true, end: null,
  generation: 0, selectionGeneration: 0, controller: null, selected: null,
  pinned: false, selectedEvidence: null,
  energyAt: 0, pollInterval: 1, partial: false, lastRefreshAt: 0,
  layerSamples: true, layerTrace: true, layerTrend: false,
  trendWindow: 15, trendMethod: "mean", counterMode: "cumulative",
  diagnosticFields: null, diagnosticIntervals: new Map(),
  counterInterpretations: new Map(), diagnosticError: null,
  controlEvents: [], controlEventsAt: 0, controlEventsDevice: null,
  availabilityController: null,
  localError: null, localCoverage: null, localRetention: null,
  localStorageInfo: null, localCache: null,
};
function layersText() {
  const counter = isCounterGroup(state.group);
  const layers = [];
  if (counter && state.counterMode === "increment") layers.push("Derived increments");
  if (state.layerSamples) layers.push(counter && state.counterMode === "increment"
    ? "increment points" : "Samples");
  if (state.layerTrace) layers.push(counter ? "step trace" : "step trace");
  if (state.layerTrend && !counter)
    layers.push(`trend ${state.trendMethod} ${state.trendWindow} s (derived)`);
  if (!layers.length) return "No display layers";
  const text = layers.join(" + ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
function mode() {
  const liveLabel = "Live · chart refreshes ≤4 s";
  const value = state.pinned ? `Selected sample${state.paused ? " · Chart paused" : ""}` :
    state.paused ? "Paused · chart" : state.follow ? liveLabel : "Historical";
  const modeNode = element("history-mode");
  modeNode.textContent = value;
  modeNode.title = state.follow && !state.paused
    ? "Live follow refreshes the browser chart at most every 4 s from persisted evidence; acquisition cadence is independent"
    : state.paused
      ? "Chart refresh is paused in this browser only; device acquisition continues unless separately paused"
      : "Historical window; use Return to live to follow the latest persisted chart samples";
  const displayMode = element("history-display-mode");
  if (displayMode) displayMode.textContent = layersText();
  element("inspector-state").textContent = state.pinned &&
    !state.samples.some(s => identity(s) === identity(state.selected)) ?
    "Selected · outside time range" : value;
  const pause = element("history-pause");
  pause.textContent = state.paused ? "Resume chart" : "Pause chart";
  pause.title = state.paused
    ? "Resume chart refresh in this browser only; stored acquisition is not controlled here"
    : "Pause chart refresh in this browser only; device acquisition is controlled by the acquisition button";
  pause.setAttribute("aria-label", state.paused
    ? "Resume chart refresh in this browser" : "Pause chart refresh in this browser (not acquisition)");
  const live = element("history-live");
  const canReturnLive = state.paused || !state.follow || state.pinned;
  live.disabled = !canReturnLive;
  live.title = canReturnLive
    ? "Clear the pinned selection, resume chart refresh if paused and return to the latest live range"
    : "Already live with no pinned selection; nothing to return to";
  live.setAttribute("aria-label", canReturnLive
    ? "Return to live chart and clear selection" : "Already on live chart");
  const older = element("history-older");
  older.disabled = !state.end;
  older.title = state.end
    ? "Show the previous time range"
    : "No loaded history window yet; Earlier is available after chart data loads";
  const copy = element("copy-sample");
  copy.disabled = !state.selectedEvidence;
  copy.title = state.selectedEvidence
    ? "Copy exact stored provenance JSON to the clipboard"
    : "Select a stored sample to enable copying";
  const spec = specFor();
  const group = GROUPS[state.group] || state.group;
  const where = state.group === "ac" ?
    (state.location === "pcc" ? " · PCC" : " · Inverter") : "";
  const quantity = isPersistentHistoryGroup(state.group) ?
    (PERSISTENT_FIELD_LABELS[state.field] || fieldLabel(state.field)) :
    spec ? spec.label : `${fieldLabel(state.field)}(t)`;
  const running = state.pinned ? "selected" : state.paused ? "paused" :
    state.follow ? "live" : "historical";
  setPanelSummary("history", `${group}${where} · ${quantity} · ${running}`);
}
function clearCopyFeedback() {
  const feedback = element("copy-sample-feedback");
  if (feedback) feedback.textContent = "";
}
async function copySample() {
  const feedback = element("copy-sample-feedback");
  if (!state.selectedEvidence) return;
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard API unavailable");
    await navigator.clipboard.writeText(JSON.stringify(state.selectedEvidence, null, 2));
    if (feedback) feedback.textContent = "Sample provenance copied";
  } catch (error) {
    if (feedback) feedback.textContent =
      `Copy failed: ${error?.message || "clipboard unavailable"}`;
  }
}
function invalidate() {
  state.generation++;
  state.controller?.abort();
  state.controller = null;
}
function seriesName(series) {
  if (series?.label) return series.label;
  const phase = series?.phase;
  if (state.group === "pv")
    return {l1: "PV1", l2: "PV2", total: "Total"}[phase] || String(phase || "").toUpperCase();
  if (state.group === "battery") return "Battery";
  if (state.group === "internal") return "Internal";
  return phase === "total" ? "Total" : String(phase || "").toUpperCase();
}
function ensureApplicableVisible(available) {
  if (!available?.length) return;
  if (!available.some(item => state.visible.has(item.phase)))
    for (const item of available) state.visible.add(item.phase);
}
function fieldUnavailableReason(group, location, field, diagnosticSpec) {
  if (diagnosticSpec)
    return `unavailable on this device: no reviewed/acquired ${diagnosticSpec.kind} field evidence`;
  if (group === "ac" && location === "pcc" && field === "f")
    return "AC frequency is reported by the inverter; no separate PCC frequency channel is available (select Inverter location)";
  return "required measurement channel(s) are unavailable in the device catalogue for this location";
}
function historyUnavailableFrom(page) {
  if (page?.history_unavailable) return page.history_unavailable;
  if (page?.available === false)
    return {category: "history_store_unavailable",
      message: page.unavailable_reason || "stored history unavailable"};
  return null;
}
function historyUnavailableMessage(info) {
  return String(info?.message || info?.reason || info?.category ||
    "stored history unavailable");
}
function historyErrorInfo(error) {
  const raw = String(error?.message || error || "request failed");
  const matched = raw.match(/^(\d{3})\s+([\s\S]*)$/);
  if (!matched) return {status: null, category: null, message: raw.slice(0, 180)};
  let payload = null;
  try { payload = JSON.parse(matched[2]); } catch { }
  return {
    status: Number(matched[1]),
    category: payload?.error_category || payload?.category || null,
    message: String(payload?.error || payload?.message || matched[2] || raw).slice(0, 180),
  };
}
function assertLocalHistoryAvailable(payload) {
  if (payload?.online === false)
    throw new Error(payload.error || payload.error_category || "local history unavailable");
  if (payload?.query_error) throw new Error(payload.query_error);
}
export function showInternalHistory(field = "BUS") {
  if (!state.deviceId) return;
  const selectedField = field === "STATE" ? "STATE" : "BUS";
  state.group = "internal";
  state.location = "inverter";
  state.field = selectedField;
  element("history-group").value = "internal";
  changeContext(() => {
    state.group = "internal";
    state.location = "inverter";
    state.field = selectedField;
  });
}

export async function focusHistoryAt(timestampValue, windowSeconds = 300) {
  if (!state.deviceId) return false;
  const deviceId = state.deviceId, generation = state.generation;
  const target = Date.parse(timestampValue);
  if (!Number.isFinite(target)) return false;
  const windowNode = element("history-window");
  const options = [...(windowNode?.options || [])]
    .map(option => Number(option.value))
    .filter(value => Number.isFinite(value) && value > 0)
    .sort((a, b) => a - b);
  const requested = Number(windowSeconds) > 0 ? Number(windowSeconds) : 300;
  const chosen = options.find(value => value >= requested) ||
    options.at(-1) || requested;
  if (windowNode) windowNode.value = String(chosen);
  invalidate();
  // Historical inspection: stop live following without changing acquisition.
  state.paused = false;
  state.follow = false;
  state.pinned = false;
  state.selectionGeneration++;
  state.selected = null;
  state.selectedEvidence = null;
  state.end = new Date(target + (chosen * 1000) / 2).toISOString();
  state.pages = new Map();
  state.localCache = null;
  state.energyAt = 0;
  state.diagnosticError = null;
  clearCopyFeedback();
  await refreshHistory(true);
  if (deviceId !== state.deviceId || generation !== state.generation)
    return false;
  const candidates = state.samples.filter(item =>
    state.visible.has(item.phase) || isDiagnosticGroup(state.group) ||
    isCounterGroup(state.group));
  let nearest = null;
  let nearestDistance = Number.POSITIVE_INFINITY;
  for (const item of candidates) {
    const at = Date.parse(timestamp(item));
    if (!Number.isFinite(at)) continue;
    const distance = Math.abs(at - target);
    if (distance < nearestDistance) {
      nearestDistance = distance;
      nearest = item;
    }
  }
  if (nearest) {
    try { await select(nearest, true); }
    catch (error) { console.error("history focus selection", error); }
  }
  if (deviceId !== state.deviceId || generation !== state.generation)
    return false;
  mode();
  renderPlot();
  return true;
}

export function resetHistory(deviceId, definitions = [], loadAvailability = true) {
  invalidate();
  if (state.availabilityController) {
    state.availabilityController.abort();
    state.availabilityController = null;
  }
  state.deviceId = deviceId;
  state.available = new Set(definitions.map(d => d.id));
  state.pages = new Map();
  state.failures = new Map();
  state.historyErrors = new Map();
  state.historyUnavailable = new Map();
  state.historyResolutions = new Map();
  state.historySessions = new Map();
  state.historySources = new Map();
  state.localResolution = null; state.localHistorySource = null;
  state.reconstructionNotes = new Map();
  state.samples = [];
  state.selectionGeneration++;
  state.selected = state.selectedEvidence = null; state.pinned = false;
  state.group = "ac"; state.location = "inverter"; state.field = "P";
  if (!isDiagnosticGroup(state.group) && !isCounterGroup(state.group))
    ensureApplicableVisible(seriesFor(state.group, state.location, state.field,
      state.available));
  state.end = null; state.follow = true; state.paused = false;
  state.energyAt = 0; state.partial = false;
  state.lastRefreshAt = 0;
  state.controlEvents = []; state.controlEventsAt = 0;
  state.controlEventsDevice = null;
  state.diagnosticFields = null;
  state.diagnosticIntervals = new Map();
  state.counterInterpretations = new Map();
  state.diagnosticError = null;
  state.localError = null; state.localCoverage = null;
  state.localRetention = null; state.localStorageInfo = null;
  state.localCache = null;
  updatePersistentMeta();
  element("history-group").value = state.group;
  element("history-location").value = state.location;
  element("sample-summary").textContent = "Select a stored point";
  element("sample-details").replaceChildren();
  element("energy-summary").textContent = "Select P(t)";
  clearCopyFeedback();
  updateControls();
  renderPlot();
  if (loadAvailability && !isPanelHiddenByFocus("history")) loadDiagnosticAvailability();
}
async function loadDiagnosticAvailability() {
  const deviceId = state.deviceId, generation = state.generation;
  state.availabilityController?.abort();
  const controller = new AbortController();
  state.availabilityController = controller;
  try {
    const payload = await queryExtendedDiagnostics(deviceId, controller.signal);
    if (controller.signal.aborted || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    const available = new Set();
    for (const [plan, value] of Object.entries(payload.plans || {})) {
      const kind = `diagnostics_${plan}`;
      const blocks = [...(value.blocks || []),
        ...Object.values(value.latest_field_observations || {})];
      for (const block of blocks)
        if (block.value && typeof block.value === "object")
          for (const field of Object.keys(block.value.fields || {}))
            available.add(`${kind}:${field}`);
      if (value.snapshot?.kind) state.diagnosticIntervals.set(
        value.snapshot.kind, value.interval_s);
    }
    state.diagnosticFields = available;
    updateControls();
  } catch (error) {
    if (error?.name === "AbortError" || controller.signal.aborted) return;
    // Availability is a convenience; a reviewed field stays selectable and
    // simply reports "no stored samples" when the request is unavailable.
    if (generation !== state.generation || deviceId !== state.deviceId) return;
    state.diagnosticFields = null;
    updateControls();
  } finally {
    if (state.availabilityController === controller)
      state.availabilityController = null;
  }
}
function diagnosticAvailable(field) {
  const spec = diagnosticField(state.group, field);
  if (!spec) return false;
  return state.diagnosticFields === null ||
    state.diagnosticFields.has(`${spec.kind}:${spec.field}`);
}
function updateControls() {
  const diagnostic = isDiagnosticGroup(state.group);
  const fields = element("history-fields");
  fields.replaceChildren();
  for (const field of FIELDS[state.group]) {
    const spec = diagnostic ? diagnosticField(state.group, field) : null;
    const persistent = isPersistentHistoryGroup(state.group);
    const persistentSeriesInfo = persistent ?
      seriesFor(state.group, state.location, field, state.available) : [];
    const applicable = diagnostic ? [] :
      seriesFor(state.group, state.location, field, state.available);
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = persistent ?
      (PERSISTENT_FIELD_LABELS[field] || field) :
      spec ? spec.label : `${fieldLabel(field)}(t)`;
    const baseTitle = persistent ?
      `${PERSISTENT_FIELD_LABELS[field] || field} · persistent Omarchy history · ` +
      persistentSeriesInfo.map(item => item.boundary).filter(Boolean).join("; ") :
      spec ? `${spec.label} · ${spec.kind} · stored diagnostic evidence` :
      `${fieldLabel(field)}(t)`;
    const disabled = diagnostic ? !diagnosticAvailable(field) : !applicable.length;
    button.title = disabled ?
      `${baseTitle} · ${fieldUnavailableReason(state.group, state.location, field,
        diagnostic ? spec : null)}` : baseTitle;
    button.dataset.field = field;
    button.disabled = disabled;
    button.classList.toggle("is-active", field === state.field);
    button.setAttribute("aria-pressed", field === state.field ? "true" : "false");
    button.addEventListener("click", () => changeContext(() => { state.field = field; }));
    fields.append(button);
  }
  const controls = element("history-phases");
  controls.replaceChildren();
  if (!diagnostic) {
    const available = seriesFor(state.group, state.location, state.field, state.available);
    const persistent = isPersistentHistoryGroup(state.group);
    for (const phase of PHASES) {
      if (state.group === "battery" && phase !== "total") continue;
      const persistentItem = persistent ?
        available.find(s => s.phase === phase) : null;
      if (persistent && !persistentItem) continue;
      const check = document.createElement("input");
      const disabled = !available.some(s => s.phase === phase);
      check.type = "checkbox"; check.checked = state.visible.has(phase);
      check.disabled = disabled;
      check.addEventListener("change", () => {
        if (check.checked) state.visible.add(phase);
        else state.visible.delete(phase);
        renderPlot();
        refreshEnergy(true).catch(console.error);
      });
      const l = document.createElement("label");
      l.dataset.series = phase;
      if (persistentItem) {
        l.title = persistentItem.boundary || persistentItem.label || "";
        l.append(check, document.createTextNode(persistentItem.label || phase.toUpperCase()));
      } else {
        const phaseLabel =
          state.group === "pv" ? {l1: "PV1", l2: "PV2", l3: "—", total: "Total*"}[phase] :
          state.group === "battery" ? (phase === "total" ? "Battery" : "—") :
            phase === "total" ? "Total" : phase.toUpperCase();
        l.append(check, document.createTextNode(phaseLabel));
        if (disabled) {
          const reason = state.group === "ac" && state.field === "f" ?
            `No separate ${phaseLabel} frequency channel; frequency is reported as Total` :
            "Not applicable to this measurement for the current device/location";
          l.title = reason;
          check.title = reason;
        }
      }
      controls.append(l);
    }
  }
  syncContextControls();
  // Counters use the same summary area for their own report; diagnostics and
  // discrete internal state have no energy section.
  // Counters are diagnostic-sourced but still use the summary area.
  element("energy-meta").hidden = measurementKind() === "diagnostic" ||
    isPersistentHistoryGroup(state.group) ||
    state.group === "internal" ||
    (measurementKind() === "instantaneous" && state.field !== "P");
  state.series = seriesFor(state.group, state.location, state.field,
    diagnostic ? new Set() : state.available);
  mode();
}
function syncLayerControls() {
  const kind = measurementKind();
  const counter = kind === "counter";
  const discrete = kind === "state";
  const trendToggle = element("history-layer-trend");
  trendToggle.disabled = counter || discrete;
  trendToggle.title = counter
    ? "Trend smoothing is not applied to cumulative counters; use the derived increment view"
    : discrete
      ? "Trend smoothing is not applied to discrete operating-state codes"
      : "Derived rolling average over several stored samples; never a measurement";
  if ((counter || discrete) && state.layerTrend) state.layerTrend = false;
  trendToggle.checked = state.layerTrend;
  for (const id of ["history-trend-window", "history-trend-method"])
    element(id).disabled = counter || discrete || !state.layerTrend;
}
function syncContextControls() {
  const kind = measurementKind();
  const controls = element("history-controls");
  if (controls) controls.dataset.measurementKind = kind;
  element("history-counter").hidden = kind !== "counter";
  element("history-trend-controls").hidden = kind === "counter" || kind === "state";
  const location = element("history-location");
  location.hidden = state.group !== "ac";
  location.disabled = state.group !== "ac";
  element("history-phases").hidden = kind === "diagnostic" || kind === "counter";
  syncLayerControls();
}
function changeContext(change) {
  invalidate();
  change();
  const diagnostic = isDiagnosticGroup(state.group);
  const usable = field => diagnostic ? diagnosticAvailable(field) :
    seriesFor(state.group, state.location, field, state.available).length;
  if (!FIELDS[state.group].includes(state.field) || !usable(state.field))
    state.field = FIELDS[state.group].find(usable) || FIELDS[state.group][0];
  if (!diagnostic && !isCounterGroup(state.group))
    ensureApplicableVisible(seriesFor(state.group, state.location, state.field,
      state.available));
  state.pages = new Map(); state.samples = [];
  state.failures = new Map(); state.historyErrors = new Map();
  state.historyUnavailable = new Map();
  state.historyResolutions = new Map();
  state.historySessions = new Map();
  state.historySources = new Map();
  state.reconstructionNotes = new Map();
  state.counterInterpretations = new Map();
  state.controlEvents = []; state.controlEventsAt = 0;
  state.controlEventsDevice = null;
  state.localError = null; state.localCoverage = null;
  state.localRetention = null; state.localStorageInfo = null;
  state.localCache = null;
  updatePersistentMeta();
  state.selectionGeneration++;
  state.selected = state.selectedEvidence = null; state.pinned = false;
  state.energyAt = 0; state.partial = false;
  state.lastRefreshAt = 0;
  element("sample-summary").textContent = "Select a stored point";
  element("sample-details").replaceChildren();
  element("energy-summary").textContent = measurementKind() === "instantaneous" &&
    state.field === "P" ? "Loading stored samples…" : "—";
  updateControls();
  renderPlot();
  refreshHistory(true).catch(console.error);
}
function diagnosticSample(series, point, deviceId = state.deviceId) {
  const spec = series.spec;
  const rawUnit = point.unit || spec.unit;
  const unresolvedCapacity = (spec.field === "bms_realtime_capacity" ||
    point.parameter_id === "bms_realtime_capacity") &&
    (rawUnit === "%" || !rawUnit);
  const unitUnresolved = spec.unit === "unresolved" ||
    rawUnit === "unresolved" || unresolvedCapacity;
  const unit = unresolvedCapacity ? "unresolved" : rawUnit;
  return {
    ...point,
    device_id: deviceId,
    response_received_at: point.observed_at,
    phase: "total",
    series_id: series.channel,
    source: "diagnostic",
    evidence_id: `${point.snapshot_id}/${point.observed_at}/${point.address}`,
    measurement_id: 0,
    cycle_id: null,
    block_id: point.block,
    field: spec.field,
    kind: series.kind,
    original_unit: point.unit || null,
    unit,
    unit_status: unitUnresolved ? "unresolved" : point.unit_status,
    display_unit: unitUnresolved ? "raw" : unit,
  };
}
async function loadChannel(series, start, end, incremental, signal,
                         deviceId, generation) {
  if (isDiagnosticGroup(state.group)) {
    try {
      const payload = await queryDiagnosticHistory(deviceId, series.kind,
        series.spec.field, start, end, signal);
      return {
        samples: payload.points.map(point => diagnosticSample(series, point, deviceId)),
        partial: payload.has_more, failures: null,
        counterInterpretation: payload.counter_interpretation || null,
        diagnosticInterval: {kind: payload.kind, interval_s: payload.interval_s},
        diagnosticError: null,
      };
    } catch (error) {
      if (error.name === 'AbortError') throw error;
      // An older running backend may not expose the diagnostic-history route.
      // Degrade to an explicit message instead of breaking the history view.
      return {samples: [], partial: false, failures: null,
              diagnosticError: historyErrorInfo(error).message};
    }
  }
  const previous = state.pages.get(series.channel) || [];
  const previousSession = state.historySessions.get(series.channel) || null;
  const previousResolution = state.historyResolutions.get(series.channel) || null;
  const previousHistorySource = state.historySources.get(series.channel) || null;
  const previousReconstruction = state.reconstructionNotes.get(series.channel) || null;
  let resolution = previousResolution, historySource = previousHistorySource;
  let historySession = previousSession, reconstruction = previousReconstruction;
  const windowed = samples => samples.filter(sample =>
    withinSelectedWindow(sample, start, end));
  try {
    if (incremental && previous.length) {
      const sampleId = sample =>
        (sample.calculated || sample.series_calculated) ? sample.block_id : sample.measurement_id;
      const unique = new Map(previous.map(s => [identity(s), s]));
      // Previous samples arrive chronologically; use the newest chronologically
      // identified sample as cursor (measurement/block IDs are opaque).
      let cursor = sampleId(previous.at(-1));
      let hasMore = false;
      let failures = null;
      let historyUnavailable = null;
      for (let page = 0; page < 10; page += 1) {
        const next = await querySeries(deviceId, series.channel, start, end, 5000,
          {after: cursor, ...(isCalculatedHistoryChannel(series.channel) ? {compact: 1} : {})}, signal);
        failures = next.failures;
        resolution = next.resolution ?? resolution;
        historySource = next.history_source ?? historySource;
        historySession = next.history_session ?? historySession;
        reconstruction = next.reconstruction ?? reconstruction;
        if ((previousSession && historySession && previousSession !== historySession) ||
            (previousResolution && resolution && previousResolution !== resolution) ||
            (previousHistorySource && historySource &&
             previousHistorySource !== historySource)) {
          // Owner restart/reset or raw/summary resolution switch invalidates
          // the numeric cursor; reload the full selected window instead.
          return await loadChannel(series, start, end, false, signal,
            deviceId, generation);
        }
        historyUnavailable = historyUnavailable || historyUnavailableFrom(next);
        for (const sample of next.samples || []) unique.set(identity(sample), sample);
        hasMore = Boolean(next.has_more);
        const newest = (next.samples || []).at(-1);
        if (!hasMore || !newest) break;
        const nextCursor = sampleId(newest);
        if (nextCursor === cursor) break;
        cursor = nextCursor;
      }
      return {samples: windowed([...unique.values()]).sort(ordered),
        partial: hasMore, failures, historyUnavailable, historyError: null,
        resolution, historySource, historySession, reconstruction};
    }
    let page = await querySeries(deviceId, series.channel, start, end, 5000,
      isCalculatedHistoryChannel(series.channel) ? {compact: 1} : {}, signal);
    resolution = page.resolution ?? resolution;
    historySource = page.history_source ?? historySource;
    historySession = page.history_session ?? historySession;
    reconstruction = page.reconstruction ?? reconstruction;
    const historyUnavailable = historyUnavailableFrom(page);
    const all = [...(page.samples || [])];
    let pages = 1;
    while (page.has_more && page.oldest_id && pages < 12) {
      if (deviceId !== state.deviceId || generation !== state.generation) return null;
      page = await querySeries(deviceId, series.channel, start, end, 5000,
        {before: page.oldest_id,
         ...(isCalculatedHistoryChannel(series.channel) ? {compact: 1} : {})}, signal);
      resolution = page.resolution ?? resolution;
      historySource = page.history_source ?? historySource;
      historySession = page.history_session ?? historySession;
      reconstruction = page.reconstruction ?? reconstruction;
      all.push(...(page.samples || []));
      pages++;
    }
    return {samples: windowed(all).sort(ordered), partial: page.has_more,
      failures: page.failures, historyUnavailable, historyError: null,
      resolution, historySource, historySession, reconstruction};
  } catch (error) {
    if (error?.name === "AbortError") throw error;
    const info = historyErrorInfo(error);
    // Preserve the last valid session/resolution/source identity so a failed
    // poll cannot make the next incremental cursor look compatible with a
    // restarted owner session.
    const preserved = {resolution: previousResolution,
      historySource: previousHistorySource, historySession: previousSession,
      reconstruction: previousReconstruction};
    const retained = windowed(previous).sort(ordered);
    if (info.status === 404)
      return {samples: retained, partial: false, failures: null,
        historyUnavailable: null, historyError: null, ...preserved};
    return {samples: retained, partial: false, failures: null,
      historyUnavailable: null, historyError: info, ...preserved};
  }
}

function updatePersistentMeta() {
  const meta = element("history-persistent-meta");
  if (!meta) return;
  if (!isPersistentHistoryGroup(state.group)) {
    meta.hidden = true;
    return;
  }
  meta.hidden = false;
  const source = meta.querySelector("[data-persistent-source]");
  const span = meta.querySelector("[data-persistent-span]");
  const coverage = meta.querySelector("[data-persistent-coverage]");
  const retention = meta.querySelector("[data-persistent-retention]");
  if (source) {
    source.textContent = state.localError ?
      `Omarchy local SQLite · RAM-first + summaries · unavailable: ${state.localError}` :
      "Omarchy local SQLite · RAM-first + summaries · independent of Workstation";
    source.title = "Persistent Omarchy recorder read-only history; Workstation/Viewer outages do not interrupt Omarchy recording.";
  }
  if (span) {
    span.textContent = state.localCoverage?.first && state.localCoverage?.last ?
      `${utcLabel(state.localCoverage.first)} – ${utcLabel(state.localCoverage.last)}` : "—";
  }
  if (coverage) {
    coverage.textContent = state.localCoverage ?
      `${(state.localCoverage.coverage * 100).toFixed(1)}% of selected window · ` +
      `${state.localCoverage.gaps} gap(s) · ${state.localCoverage.samples} samples` : "—";
    coverage.title = "Coverage is calculated from consecutive stored samples of the primary plotted series; gaps above the recording cadence are reported, never filled.";
  }
  if (retention) {
    const r = state.localRetention || {};
    const s = state.localStorageInfo || {};
    const pieces = [];
    if (r.retention_hours != null)
      pieces.push(`${r.retention_hours} h / ${Number(r.max_rows || 0).toLocaleString("en-GB")} rows`);
    if (r.prune_interval_s != null) pieces.push(`prune ${r.prune_interval_s} s`);
    if (r.mode) pieces.push(`mode ${r.mode}`);
    if (r.summary_retention_days != null) pieces.push(`summaries ${r.summary_retention_days} d`);
    if (state.localResolution) pieces.push(`display ${state.localResolution}`);
    if (s.measurement_rows != null) pieces.push(`${Number(s.measurement_rows).toLocaleString("en-GB")} stored rows`);
    if (s.db_bytes != null) pieces.push(`${(Number(s.db_bytes) / 1048576).toFixed(1)} MiB DB`);
    retention.textContent = pieces.length ? pieces.join(" · ") : "—";
    retention.title = "Configured Omarchy retention bounds and current RAM/summary storage; detailed history is the 15-minute RAM ring, longer spans use compact minute/hour/day summaries.";
  }
}
function localRecordedAt(sample) {
  return sample?.recorded_at || sample?.response_received_at || sample?.observed_at || null;
}
function localRawSample(channel, raw) {
  const unresolvedCapacity = channel === "bms_realtime_capacity";
  const unit = unresolvedCapacity ? "raw" :
    (raw.unit === "unresolved" ? "raw" : raw.unit);
  const recordedAt = localRecordedAt(raw);
  return {
    ...raw,
    device_id: state.deviceId,
    name: channel,
    series_id: channel,
    cycle_id: raw.sequence,
    block_id: raw.block_name || channel,
    // Persistent history is plotted at the Omarchy snapshot recording time so
    // every recorded field shares a coherent x-axis; the original block
    // request/response timestamps remain preserved for inspection.
    original_request_started_at: raw.request_started_at || null,
    original_response_received_at: raw.response_received_at || null,
    response_received_at: recordedAt,
    observed_at: recordedAt,
    recorded_at: recordedAt,
    original_unit: raw.unit,
    unit_status: unresolvedCapacity ? "unresolved" : raw.unit_status,
    recorder_source: raw.source,
    source: "local_acquisition_history",
    unit,
    display_unit: unit,
  };
}
function usableLocalRaw(sample) {
  return sample && sample.fresh === true && sample.outcome === "success" &&
    sample.value != null && Number.isFinite(Number(sample.value));
}
function pairedLocalSeries(rawByChannel, channelA, channelB, build) {
  const first = rawByChannel.get(channelA) || [];
  const second = rawByChannel.get(channelB) || [];
  const bySequenceA = new Map();
  const bySequenceB = new Map();
  for (const sample of first)
    if (usableLocalRaw(sample) && sample.sequence != null)
      bySequenceA.set(String(sample.sequence), sample);
  for (const sample of second)
    if (usableLocalRaw(sample) && sample.sequence != null)
      bySequenceB.set(String(sample.sequence), sample);
  const sequences = [...bySequenceA.keys()].filter(key => bySequenceB.has(key))
    .sort((a, b) => (Number(a) || 0) - (Number(b) || 0));
  return sequences.map(sequence =>
    build(bySequenceA.get(sequence), bySequenceB.get(sequence), sequence));
}
function deriveLocalSeries(channel, rawByChannel) {
  const base = {
    device_id: state.deviceId,
    series_id: channel,
    name: channel,
    block_id: "derived_local",
    measurement_id: null,
    source: "local_acquisition_history",
    derived_local: true,
    calculated: true,
    semantic_status: "calculated",
  };
  if (channel === "derived_soc_difference") {
    return pairedLocalSeries(rawByChannel, "battery1_soc", "bms_soc",
      (inverter, bms, sequence) => {
        const recordedAt = localRecordedAt(bms) || localRecordedAt(inverter);
        return {
          ...base,
          cycle_id: sequence,
          recorded_at: recordedAt,
          observed_at: recordedAt,
          response_received_at: recordedAt,
          value: Number(bms.value) - Number(inverter.value),
          unit: "pp", display_unit: "pp",
          formula: "bms_soc − battery1_soc",
          assumption: "Same Omarchy recording snapshot; inverter and BMS SOC definitions/scales are not independently validated",
          source_location: "Same snapshot inverter battery SOC 0x0608 and BMS pack SOC 0x9012",
          boundary: "Boundary-crossing calculated difference; not calibrated SOC agreement",
          sources: [
            {name: "battery1_soc", value: inverter.value, unit: inverter.unit,
             measurement_id: inverter.measurement_id, recorded_at: localRecordedAt(inverter)},
            {name: "bms_soc", value: bms.value, unit: bms.unit,
             measurement_id: bms.measurement_id, recorded_at: localRecordedAt(bms)},
          ],
        };
      });
  }
  if (channel === "derived_bms_power_candidate") {
    return pairedLocalSeries(rawByChannel, "bms_total_voltage", "bms_total_current",
      (voltage, current, sequence) => {
        const recordedAt = localRecordedAt(current) || localRecordedAt(voltage);
        return {
          ...base,
          cycle_id: sequence,
          recorded_at: recordedAt,
          observed_at: recordedAt,
          response_received_at: recordedAt,
          value: Number(voltage.value) * Number(current.value),
          unit: "W", display_unit: "W",
          estimated: true, calculation_origin: "estimated",
          source_qualified: true, validation_status: "documented_unverified",
          formula: "bms_total_voltage × bms_total_current",
          assumption: "Display candidate from firmware-scaled BMS voltage/current raw words; BMS current sign and measurement point remain unresolved; not a BMS power measurement",
          source_location: "BMS pack telemetry 0x900E/8 (0x900F voltage, 0x9010 current)",
          boundary: "Derived candidate; no BMS power register is recorded",
          sources: [
            {name: "bms_total_voltage", value: voltage.value, unit: voltage.unit,
             measurement_id: voltage.measurement_id, recorded_at: localRecordedAt(voltage)},
            {name: "bms_total_current", value: current.value, unit: current.unit,
             measurement_id: current.measurement_id, recorded_at: localRecordedAt(current)},
          ],
        };
      });
  }
  return [];
}
const PERSISTENT_PAGE_LIMIT = 2000;
const PERSISTENT_INCREMENTAL_LIMIT = 500;
const PERSISTENT_MAX_INITIAL_PAGES = 12;
const PERSISTENT_MAX_INCREMENTAL_PAGES = 10;
function persistentRequestedChannels(field) {
  const all = persistentSeries(field);
  const visible = all.filter(item => state.visible.has(item.phase));
  const chosen = visible.length ? visible : all;
  const channels = new Set();
  for (const item of chosen) {
    for (const channel of (item.dependencies || [item.channel])) {
      if (!channel.startsWith("derived_")) channels.add(channel);
    }
  }
  return [...channels].sort();
}
function localSampleKey(sample) {
  return sample.measurement_id ?? `${sample.sequence}:${localRecordedAt(sample)}`;
}
function localCursorAfter(samples, previous = null) {
  let cursor = Number.isFinite(Number(previous)) && previous != null ?
    Number(previous) : null;
  for (const sample of samples || []) {
    const id = Number(sample?.measurement_id);
    if (Number.isFinite(id) && (cursor == null || id > cursor)) cursor = id;
  }
  return cursor;
}
function mergeLocalRawByChannel(existing, additions) {
  const merged = new Map();
  for (const [channel, entries] of existing || []) {
    merged.set(channel, new Map(entries));
  }
  for (const [channel, entries] of additions || []) {
    if (!merged.has(channel)) merged.set(channel, new Map());
    const target = merged.get(channel);
    for (const [key, sample] of entries) target.set(key, sample);
  }
  return merged;
}
function filterLocalWindow(rawByChannel, startISO, endISO) {
  const startMs = Date.parse(startISO), endMs = Date.parse(endISO);
  for (const [channel, entries] of rawByChannel) {
    for (const [key, sample] of entries) {
      const at = Date.parse(localRecordedAt(sample));
      if (!Number.isFinite(at) || at < startMs || at > endMs) entries.delete(key);
    }
    if (!entries.size) rawByChannel.delete(channel);
  }
}
function sortedRawByChannel(collected) {
  const rawByChannel = new Map();
  for (const [channel, entries] of collected) {
    rawByChannel.set(channel, [...entries.values()].sort((a, b) =>
      String(localRecordedAt(a)).localeCompare(String(localRecordedAt(b))) ||
      (a.measurement_id || 0) - (b.measurement_id || 0)));
  }
  return rawByChannel;
}
function localHistoryIdentity(payload, fallback = {}) {
  return {
    historySession: payload.history_session ?? fallback.historySession ?? null,
    historySource: payload.history_source ?? fallback.historySource ?? null,
    resolution: payload.resolution ?? fallback.resolution ?? null,
  };
}
function localHistoryIdentityChanged(previous, next) {
  return Boolean(
    (previous.historySession && next.historySession &&
     previous.historySession !== next.historySession) ||
    (previous.historySource && next.historySource &&
     previous.historySource !== next.historySource) ||
    (previous.resolution && next.resolution &&
     previous.resolution !== next.resolution));
}
async function loadPersistentFull(field, start, end, channels, signal) {
  let after = null;
  let retention = null, storage = null, hasMore = false;
  const collected = new Map();
  let cursor = null;
  let identity = {};
  for (let page = 0; page < PERSISTENT_MAX_INITIAL_PAGES; page += 1) {
    const payload = await queryLocalHistory(state.deviceId, {
      start, end, channels, limit: PERSISTENT_PAGE_LIMIT, after,
      includeRaw: false,
    }, signal);
    assertLocalHistoryAvailable(payload);
    identity = localHistoryIdentity(payload, identity);
    retention = retention || payload.retention || null;
    storage = storage || payload.storage || null;
    const samples = payload.samples || [];
    cursor = localCursorAfter(samples, cursor);
    for (const sample of samples) {
      const key = localSampleKey(sample);
      if (!collected.has(sample.name)) collected.set(sample.name, new Map());
      collected.get(sample.name).set(key, sample);
    }
    hasMore = Boolean(payload.has_more);
    if (!hasMore || payload.next_after == null) break;
    if (payload.next_after === after) break;
    after = payload.next_after;
  }
  return {rawByChannel: collected, retention, storage, hasMore,
          cursor, partial: hasMore, ...identity};
}
async function loadPersistentIncremental(previous, start, end, channels,
                                         signal) {
  let after = previous.cursor ?? 0;
  let retention = previous.retention || null;
  let storage = previous.storage || null;
  let cursor = previous.cursor ?? null;
  let partial = false;
  let identity = localHistoryIdentity({}, previous);
  const additions = new Map();
  for (let page = 0; page < PERSISTENT_MAX_INCREMENTAL_PAGES; page += 1) {
    const payload = await queryLocalHistory(state.deviceId, {
      start, end, channels, limit: PERSISTENT_INCREMENTAL_LIMIT, after,
      includeRaw: false,
    }, signal);
    assertLocalHistoryAvailable(payload);
    const nextIdentity = localHistoryIdentity(payload, identity);
    if (localHistoryIdentityChanged(previous, nextIdentity)) {
      // Owner restart/reset or raw-RAM <-> summaries switch: numeric cursors
      // are not comparable across sources; request a full window instead of
      // freezing or skipping rows.
      return {resetRequired: true, ...nextIdentity};
    }
    identity = nextIdentity;
    retention = payload.retention || retention;
    storage = payload.storage || storage;
    const samples = payload.samples || [];
    cursor = localCursorAfter(samples, cursor);
    for (const sample of samples) {
      const key = localSampleKey(sample);
      if (!additions.has(sample.name)) additions.set(sample.name, new Map());
      additions.get(sample.name).set(key, sample);
    }
    const hasMore = Boolean(payload.has_more);
    if (!hasMore) break;
    const nextAfter = payload.next_after;
    if (nextAfter == null || nextAfter === after) {
      partial = true;
      break;
    }
    after = nextAfter;
    if (page + 1 >= PERSISTENT_MAX_INCREMENTAL_PAGES) partial = true;
  }
  return {rawByChannel: additions, retention, storage, cursor, partial,
          ...identity};
}
async function refreshPersistentHistory(force = false) {
  if (!state.deviceId || (state.paused && !force) || !state.series.length) return;
  if (!force && (state.controller || isPanelContentHidden("history") ||
                 document.visibilityState === "hidden" ||
                 Date.now() - state.lastRefreshAt < 4000)) return;
  invalidate();
  const generation = state.generation, deviceId = state.deviceId;
  const controller = new AbortController();
  state.controller = controller;
  state.lastRefreshAt = Date.now();
  const end = state.follow ? new Date() : new Date(state.end);
  const windowS = Number(element("history-window").value);
  const start = new Date(end.getTime() - windowS * 1000);
  const startISO = start.toISOString(), endISO = end.toISOString();
  const channels = persistentRequestedChannels(state.field);
  const channelsKey = channels.join(",");
  const cacheKey = `${deviceId}|${state.field}|${windowS}`;
  const previous = state.localCache;
  // Summary rows can be updated in place with the same ID; reconcile the full
  // window periodically while keeping ordinary polls incremental.
  const summaryReconcileDue = Boolean(
    previous && previous.resolution && previous.resolution !== "raw_ram" &&
    Date.now() - (previous.lastFullAt || 0) >= 30000);
  const incremental = !force && state.follow && previous &&
    previous.key === cacheKey && previous.channelsKey === channelsKey &&
    !summaryReconcileDue;
  try {
    let loaded;
    let fullLoaded = false;
    if (incremental) {
      const delta = await loadPersistentIncremental(
        previous, startISO, endISO, channels, controller.signal);
      if (generation !== state.generation || deviceId !== state.deviceId) return;
      if (!delta.resetRequired) {
        const merged = mergeLocalRawByChannel(previous.collectedByChannel,
                                              delta.rawByChannel);
        filterLocalWindow(merged, startISO, endISO);
        loaded = {
          collectedByChannel: merged,
          retention: delta.retention,
          storage: delta.storage,
          cursor: delta.cursor,
          partial: Boolean(previous.partial || delta.partial),
          historySession: delta.historySession,
          historySource: delta.historySource,
          resolution: delta.resolution,
        };
      } else {
        fullLoaded = true;
      }
    } else {
      fullLoaded = true;
    }
    if (fullLoaded) {
      const full = await loadPersistentFull(
        state.field, startISO, endISO, channels, controller.signal);
      if (generation !== state.generation || deviceId !== state.deviceId) return;
      filterLocalWindow(full.rawByChannel, startISO, endISO);
      loaded = {
        collectedByChannel: full.rawByChannel,
        retention: full.retention,
        storage: full.storage,
        cursor: full.cursor,
        partial: Boolean(full.partial),
        historySession: full.historySession,
        historySource: full.historySource,
        resolution: full.resolution,
      };
    }
    const rawByChannel = sortedRawByChannel(loaded.collectedByChannel);
    state.localCache = {
      key: cacheKey, channelsKey,
      collectedByChannel: loaded.collectedByChannel,
      cursor: loaded.cursor, retention: loaded.retention,
      storage: loaded.storage, partial: loaded.partial,
      historySession: loaded.historySession,
      historySource: loaded.historySource,
      resolution: loaded.resolution,
      lastFullAt: fullLoaded ? Date.now() : (previous?.lastFullAt || Date.now()),
    };
    const pages = new Map();
    for (const series of state.series) {
      const samples = series.channel.startsWith("derived_") ?
        deriveLocalSeries(series.channel, rawByChannel) :
        (rawByChannel.get(series.channel) || [])
          .map(raw => localRawSample(series.channel, raw));
      pages.set(series.channel, samples);
    }
    state.pages = pages;
    state.failures = new Map();
    state.samples = state.series.flatMap(series =>
      (pages.get(series.channel) || []).map(item => ({
        ...item, phase: series.phase, series_id: series.channel}))).sort(ordered);
    state.partial = loaded.partial;
    state.end = endISO;
    state.localError = null;
    state.localRetention = loaded.retention;
    state.localStorageInfo = loaded.storage;
    state.localResolution = loaded.resolution;
    state.localHistorySource = loaded.historySource;
    const primarySeries = state.series[0] || null;
    const primary = primarySeries ? (pages.get(primarySeries.channel) || []) : [];
    const times = primary.map(item => Date.parse(localRecordedAt(item)))
      .filter(Number.isFinite).sort((a, b) => a - b);
    const gapMs = seriesGapSeconds(primarySeries || {}) * 1000;
    let coveredMs = 0, gaps = 0;
    for (let index = 1; index < times.length; index += 1) {
      const dt = times[index] - times[index - 1];
      if (dt > gapMs) gaps += 1;
      else if (dt > 0) coveredMs += dt;
    }
    state.localCoverage = times.length ? {
      first: new Date(times[0]).toISOString(),
      last: new Date(times.at(-1)).toISOString(),
      coverage: Math.min(1, coveredMs / Math.max(1, end - start)),
      gaps, samples: primary.length,
    } : {first: null, last: null, coverage: 0, gaps: 0, samples: 0};
    updatePersistentMeta();
    const visible = state.samples.filter(sample => state.visible.has(sample.phase));
    element("history-count").textContent = `${visible.length}${state.partial ? "+" : ""}`;
    element("history-count").title = `${visible.length} individual stored points across visible persistent Omarchy series${state.partial ?
      "; additional stored points outside this page" : ""}; not acquisition cycles`;
    const last = state.samples.at(-1);
    element("history-last").textContent = utcLabel(last && timestamp(last));
    element("history-last").title = (last && timestamp(last)) || "—";
    const autoSelectDue = Date.now() - (state.lastAutoSelectAt || 0) >= 4000;
    if (!state.pinned && state.follow && !state.paused && visible.length &&
        autoSelectDue &&
        (!state.selected || identity(visible.at(-1)) !== identity(state.selected) ||
         !state.selectedEvidence)) {
      state.lastAutoSelectAt = Date.now();
      select(visible.at(-1), false).catch(console.error);
    } else renderPlot();
  } catch (error) {
    if (error.name === "AbortError") return;
    if (generation !== state.generation || deviceId !== state.deviceId) return;
    state.localCache = null;
    state.localError = (historyErrorInfo(error).message || "unavailable").slice(0, 160);
    state.localCoverage = null;
    state.pages = new Map();
    state.samples = [];
    state.failures = new Map();
    state.partial = false;
    state.end = endISO;
    updatePersistentMeta();
    element("history-count").textContent = "0";
    element("history-last").textContent = "—";
    renderPlot();
  } finally {
    if (state.controller === controller) state.controller = null;
  }
}

export async function refreshHistory(force = false) {
  if (isPersistentHistoryGroup(state.group)) {
    await refreshPersistentHistory(force);
    return;
  }
  if (!state.deviceId || (state.paused && !force) || !state.series.length) return;
  if (!force && (state.controller || isPanelContentHidden("history") ||
                 document.visibilityState === "hidden" ||
                 Date.now() - state.lastRefreshAt < 4000)) return;
  invalidate();
  const generation = state.generation, deviceId = state.deviceId, controller = new AbortController();
  state.controller = controller;
  state.lastRefreshAt = Date.now();
  const end = state.follow ? new Date() : new Date(state.end);
  const start = new Date(end.getTime() - Number(element("history-window").value) * 1000);
  const startISO = start.toISOString(), endISO = end.toISOString();
  const incremental = !force && state.follow && state.pages.size > 0 &&
    !isDiagnosticGroup(state.group);
  try {
    // Control markers change rarely; cache them briefly during live polling.
    // Forced refreshes (focus/historical/window changes) always re-read.
    const eventsDue = force || !state.controlEventsAt ||
      state.controlEventsDevice !== deviceId ||
      Date.now() - state.controlEventsAt >= 15000;
    if (eventsDue) {
      state.controlEventsAt = Date.now();
      state.controlEventsDevice = deviceId;
    }
    const eventsPromise = eventsDue ?
      queryControlEvents(deviceId, startISO, endISO,
        controller.signal).catch(() => null) :
      Promise.resolve(null);
    const result = await Promise.all(state.series.map(async series => {
      const loaded = await loadChannel(series, startISO, endISO,
        incremental, controller.signal, deviceId, generation);
      return loaded ? {channel: series.channel, ...loaded} : null;
    }));
    const eventsPayload = await eventsPromise;
    if (generation !== state.generation || deviceId !== state.deviceId) return;
    if (result.some(item => item === null)) return;
    if (eventsPayload && eventsPayload.device_id === deviceId &&
        Array.isArray(eventsPayload.events)) {
      state.controlEvents = eventsPayload.events;
    }
    state.pages = new Map(result.map(r => [r.channel, r.samples]));
    state.failures = new Map(result.map(r => [r.channel, r.failures]));
    state.historyErrors = new Map(result
      .filter(r => r.historyError).map(r => [r.channel, r.historyError]));
    state.historyUnavailable = new Map(result
      .filter(r => r.historyUnavailable).map(r => [r.channel, r.historyUnavailable]));
    state.historyResolutions = new Map(result
      .filter(r => r.resolution).map(r => [r.channel, r.resolution]));
    state.historySessions = new Map(result
      .filter(r => r.historySession)
      .map(r => [r.channel, r.historySession]));
    state.historySources = new Map(result
      .filter(r => r.historySource)
      .map(r => [r.channel, r.historySource]));
    state.reconstructionNotes = new Map(result
      .filter(r => r.reconstruction).map(r => [r.channel, r.reconstruction]));
    for (const item of result) {
      if (item.counterInterpretation !== undefined)
        state.counterInterpretations.set(item.channel, item.counterInterpretation);
      if (item.diagnosticInterval)
        state.diagnosticIntervals.set(item.diagnosticInterval.kind,
          item.diagnosticInterval.interval_s);
      if (item.diagnosticError !== undefined)
        state.diagnosticError = item.diagnosticError;
    }
    state.samples = state.series.flatMap(s => (state.pages.get(s.channel) || [])
      .map(item => ({...item, phase: s.phase, series_id: s.channel}))).sort(ordered);
    state.partial = result.some(r => r.partial || r.failures?.truncated);
    state.end = endISO;
    const visible = isDiagnosticGroup(state.group) || isCounterGroup(state.group) ?
      state.samples : state.samples.filter(s => state.visible.has(s.phase));
    element("history-count").textContent = `${visible.length}${state.partial ? "+" : ""}`;
    element("history-count").title = `${visible.length} individual stored points across visible series${state.partial ?
      "; additional stored points outside this page" : ""}; not acquisition cycles`;
    const last = state.samples.at(-1);
    element("history-last").textContent = utcLabel(last && timestamp(last));
    element("history-last").title = (last && timestamp(last)) || "—";
    const autoSelectDue = Date.now() - (state.lastAutoSelectAt || 0) >= 4000;
    if (!state.pinned && state.follow && !state.paused && visible.length &&
        autoSelectDue &&
        (!state.selected || identity(visible.at(-1)) !== identity(state.selected) ||
         !state.selectedEvidence)) {
      state.lastAutoSelectAt = Date.now();
      select(visible.at(-1), false).catch(console.error);
    } else renderPlot();
    if (measurementKind() === "counter") renderCounterSummary();
    else if (measurementKind() === "instantaneous" && state.field === "P" &&
             (!state.energyAt || Date.now() - state.energyAt > 60000))
      refreshEnergy().catch(console.error);
  } catch (error) {
    if (error.name !== "AbortError") throw error;
  } finally {
    if (state.controller === controller) state.controller = null;
  }
}
function counterPoints() {
  // A counter is a single stored series; phase visibility does not apply.
  return (state.samples || [])
    .map(point => ({time: Date.parse(timestamp(point)), value: point.value,
      sample: point})).sort((a, b) => a.time - b.time);
}
function setEnergyHeading(mode) {
  const heading = element("energy-meta").querySelector(".energy-heading strong");
  const note = element("energy-meta").querySelector(".energy-heading span");
  if (!heading || !note) return;
  if (mode === "counter") {
    heading.textContent = "Device-reported counters over selected time range";
    note.textContent = "Not sample-integrated energy";
  } else {
    heading.textContent = "Energy over selected time range";
    note.textContent = "Sample-derived · not device counters";
  }
}
const COUNTER_INCREMENT_STATE = "observed_increment_semantics_unverified";
const COUNTER_DAILY_STATE = "daily_reset_boundary";
const COUNTER_RESET_STATE = "reset_or_rollover_unresolved";
function counterIntervalEntries() {
  const series = state.series[0];
  const interpretation = series ?
    state.counterInterpretations.get(series.channel) : null;
  if (!interpretation) return null;
  return {
    interpretation,
    intervals: (interpretation.intervals || []).map(entry => ({
      time: Date.parse(entry.time),
      previous: entry.previous ? Date.parse(entry.previous) : null,
      value: entry.state === COUNTER_INCREMENT_STATE && entry.difference != null ?
        Number(entry.difference) : null,
      difference: entry.difference,
      state: entry.state,
      label: entry.label || entry.state,
    })),
  };
}
function renderCounterSummary() {
  if (measurementKind() !== "counter") return;
  setEnergyHeading("counter");
  const target = element("energy-summary");
  target.replaceChildren();
  const points = counterPoints();
  if (!points.length) { target.textContent = "No stored counter observations"; return; }
  const backend = counterIntervalEntries();
  if (!backend) {
    target.textContent = "Backend counter interpretation unavailable for this series";
    return;
  }
  const increments = backend.intervals;
  const dailyBoundaries = increments.filter(entry =>
    entry.state === COUNTER_DAILY_STATE).length;
  const resets = increments.filter(entry =>
    entry.state === COUNTER_RESET_STATE || entry.state === "invalid_observation").length;
  const missing = increments.filter(entry => entry.state === "gap").length;
  const first = points[0], last = points.at(-1);
  const table = document.createElement("table");
  table.className = "energy-table";
  const header = document.createElement("tr");
  for (const value of [
    "Counter", "First / last stored", "Net change",
    "Daily boundaries (UTC basis)", "Unexplained decreases",
    "Coverage gaps", "Note",
  ]) { const th = document.createElement("th"); th.textContent = value; header.append(th); }
  table.append(header);
  const row = document.createElement("tr");
  const spec = specFor() || {};
  const qualification = backend.interpretation;
  for (const value of [
    spec.label || state.field,
    `${first.value} → ${last.value} ${spec.unit || ""}`,
    `${Number((last.value - first.value).toPrecision(6))} ${spec.unit || ""}`,
    String(dailyBoundaries), String(resets), String(missing),
    "Device-reported · quantized 0.01/0.1 kWh · not sample-integrated energy · " +
      "backend interpretation; inverter reset timezone unresolved",
  ]) { const td = document.createElement("td"); td.textContent = value; row.append(td); }
  table.append(row);
  const note = document.createElement("caption");
  note.textContent = qualification.reset_timezone_note || "";
  table.append(note);
  target.append(table);
}
async function refreshEnergy(force = false) {
  if (isPersistentHistoryGroup(state.group) ||
      isDiagnosticGroup(state.group) || isCounterGroup(state.group)) {
    element("energy-summary").textContent = "—";
    return;
  }
  if (state.field !== "P" || !state.deviceId || !state.end) {
    element("energy-summary").textContent = "Select P(t)";
    setEnergyHeading("instantaneous");
    return;
  }
  const generation = state.generation;
  const deviceId = state.deviceId;
  const end = state.end, start = new Date(Date.parse(end) -
    Number(element("history-window").value) * 1000).toISOString();
  const requested = state.series.filter(s => state.visible.has(s.phase) &&
    !s.channel.includes("combined") &&
    !(s.channel.startsWith("inverter_active_power_") &&
      (state.pages.get(s.channel) || []).some(p =>
        p.capability_status === "unsupported")));
  if (!requested.length) {
    element("energy-summary").textContent =
      "Diagnostic phase active power is excluded from production energy integration";
    state.energyAt = Date.now();
    return;
  }
  const results = await Promise.all(requested.map(async s => {
    try { return {phase: s.phase, energy: await queryEnergy(deviceId, s.channel, start, end)}; }
    catch (error) { return {phase: s.phase, error: error.message}; }
  }));
  if (generation !== state.generation || deviceId !== state.deviceId) return;
  state.energyAt = Date.now();
  setEnergyHeading("instantaneous");
  renderEnergy(results);
}
function resolutionInfo(resolution) {
  if (resolution == null || resolution === "") return null;
  const text = String(resolution);
  if (["minute", "hour", "day"].includes(text)) {
    return {category: "summary", tag: `${text} summary`,
      text: `${text} summary means (min/max, coverage; not raw samples)`};
  }
  if (text.includes("reconstruct")) {
    return {category: "reconstructed", tag: "raw reconstructed",
      text: "exact raw reconstructed samples (from retained blocks)"};
  }
  if (text.includes("raw")) {
    return {category: "raw", tag: "raw samples", text: "exact raw samples"};
  }
  return {category: "other", tag: text, text};
}
function seriesGapSeconds(series) {
  if (isDiagnosticGroup(state.group)) {
    const interval = state.diagnosticIntervals.get(series.kind) || 300;
    return Math.max(10, interval * 2.5);
  }
  if (isPersistentHistoryGroup(state.group)) {
    if (series.channel?.startsWith("integrated_")) return 130;
    return Math.max(2.5, state.pollInterval * 2.5);
  }
  return Math.max(2, state.pollInterval * 2);
}
function groupTitle() {
  if (isDiagnosticGroup(state.group)) return specFor()?.label || state.field;
  if (isPersistentHistoryGroup(state.group))
    return `${PERSISTENT_FIELD_LABELS[state.field] || state.field} · Persistent Omarchy (ARI)`;
  return `${fieldLabel(state.field)}(t) · ${
    state.group === "ac" ? state.location === "pcc" ? "Grid (PCC)" : "Inverter AC" :
      state.group === "pv" ? "DC input" :
      state.group === "load" ? "Signed AC LOAD" :
      state.group === "internal" ? "Internal" : "Battery"}`;
}
function plotDimensions(svg) {
  const focused = isPanelFocused("history");
  const fallbackWidth = svg.parentElement?.clientWidth || 760;
  const fallbackHeight = svg.parentElement?.clientHeight || 310;
  const width = Math.max(240, Math.round(svg.clientWidth || fallbackWidth || 760));
  const height = Math.max(200, Math.round(svg.clientHeight || fallbackHeight || 310));
  const plotLeft = focused ? (width < 420 ? 48 : 64) : (width < 420 ? 46 : 62);
  const right = focused ? (width < 420 ? 12 : 20) : (width < 420 ? 12 : 18);
  const plotRight = Math.max(plotLeft + 80, width - right);
  const plotTop = focused ? (height < 300 ? 22 : 26)
    : Math.max(20, Math.min(49, height * 0.16));
  const bottomMargin = focused ? (height < 300 ? 28 : 34)
    : Math.max(26, Math.min(86, height * 0.28));
  const plotBottom = Math.max(plotTop + 60, height - bottomMargin);
  return {
    focused, width, height, plotLeft, plotTop, plotRight, plotBottom,
    plotWidth: plotRight - plotLeft, plotHeight: plotBottom - plotTop,
  };
}
let deferredPlot = false;
export function renderPlot() {
  invalidateFrame();
  deferredPlot = document.visibilityState === "hidden";
  if (deferredPlot) return;
  mode();
  // Collapsed or focus-hidden history keeps its data and selections but does
  // no plot work; revealing re-renders from the latest stored evidence.
  if (isPanelContentHidden("history")) return;
  const svg = element("history-plot");
  svg.replaceChildren();
  const dims = plotDimensions(svg);
  lastPlotDimensions = {width: dims.width, height: dims.height};
  plotModel = {points: [], geometry: dims};
  svg.setAttribute("viewBox", `0 0 ${dims.width} ${dims.height}`);
  svg.dataset.plotLeft = dims.plotLeft.toFixed(2);
  svg.dataset.plotTop = dims.plotTop.toFixed(2);
  svg.dataset.plotWidth = dims.plotWidth.toFixed(2);
  svg.dataset.plotHeight = dims.plotHeight.toFixed(2);
  svg.dataset.viewWidth = String(dims.width);
  svg.dataset.viewHeight = String(dims.height);
  const diagnostic = isDiagnosticGroup(state.group);
  const persistent = isPersistentHistoryGroup(state.group);
  const counter = isCounterGroup(state.group);
  const kind = measurementKind();
  const trendActive = state.layerTrend && !counter && kind !== "state";
  const incrementMode = counter && state.counterMode === "increment";
  const visible = diagnostic ? state.samples :
    state.samples.filter(s => state.visible.has(s.phase));
  const plottedSeries = state.series.filter(s =>
    state.visible.has(s.phase) || diagnostic);
  const unavailableVisible = plottedSeries
    .map(series => ({series, info: state.historyUnavailable.get(series.channel)}))
    .filter(item => item.info);
  const errorVisible = plottedSeries
    .map(series => ({series, info: state.historyErrors.get(series.channel)}))
    .filter(item => item.info);
  // Keep the existing vector representation for small and counter plots.
  const dense = !counter && visible.length >= 1000 &&
    (state.layerSamples || state.layerTrace || trendActive) && canPlotOffThread();
  const layers = [];
  const spec = specFor();
  const unit = incrementMode ? `${spec?.unit || "kWh"} increment` :
    (visible[0]?.display_unit || visible[0]?.unit || spec?.unit ||
      state.series[0]?.unit || "—");
  const counterData = counter ? counterPoints() : [];
  const backendCounter = counter ? counterIntervalEntries() : null;
  const incrementData = incrementMode && backendCounter ?
    backendCounter.intervals.filter(entry => entry.value !== null)
      .map(entry => ({time: entry.time, value: entry.value})) : [];
  const values = (incrementMode ? incrementData : counter ? counterData : visible)
    .map(point => finiteMeasurement(point.value))
    .filter(value => value !== null);
  const signed = !counter && (state.field === "P" || state.field === "Q" ||
    state.field === "PF" || (state.group === "battery" && state.field === "I") ||
    (persistent && ["I", "P", "DSOC", "ENET"].includes(state.field)));
  let minimum, maximum;
  if (signed) {
    minimum = -Math.max(1, ...values.map(Math.abs));
    maximum = -minimum;
  } else if (values.length) {
    minimum = Math.min(...values);
    maximum = Math.max(...values);
    const padding = Math.max(counter ? 1e-9 : 0.01,
      (maximum - minimum) * .1, Math.abs(minimum) * .005);
    minimum -= padding; maximum += padding;
  } else {
    minimum = 0; maximum = 1;
  }
  const manualMin = element("history-min").value, manualMax = element("history-max").value;
  if (manualMin !== "") minimum = Number(manualMin);
  if (manualMax !== "") maximum = Number(manualMax);
  if (!Number.isFinite(minimum) || !Number.isFinite(maximum) || minimum >= maximum) {
    label(svg, dims.plotLeft + dims.plotWidth / 2,
      dims.plotTop + dims.plotHeight / 2,
      "Invalid Y-axis range · minimum must be less than maximum", "middle");
    return;
  }
  const end = state.end ? Date.parse(state.end) : Date.now();
  const start = end - Number(element("history-window").value) * 1000;
  const x = t => dims.plotLeft + Math.max(0, Math.min(1,
    (t - start) / Math.max(1, end - start))) * dims.plotWidth;
  const y = v => dims.plotBottom -
    (v - minimum) / (maximum - minimum) * dims.plotHeight;
  const clamp = v => Math.max(dims.plotTop,
    Math.min(dims.plotBottom - 2, v));
  const xTickCount = dims.focused ?
    (dims.plotWidth < 460 ? 2 : dims.plotWidth < 900 ? 3 :
      dims.plotWidth < 1500 ? 5 : dims.plotWidth < 2600 ? 7 : 9) : 2;
  const xGridIntervals = dims.focused ? Math.max(4, xTickCount - 1) : 4;
  for (let index = 0; index <= xGridIntervals; index++) {
    const gx = dims.plotLeft + (index / xGridIntervals) * dims.plotWidth;
    svg.append(node("line", {x1: gx, x2: gx, y1: dims.plotTop,
      y2: dims.plotBottom, class: "chart-grid"}));
  }
  const horizontalTicks = dims.focused ?
    niceTickValues(minimum, maximum,
      dims.plotHeight < 280 ? 3 : dims.plotHeight < 440 ? 5 :
        dims.plotHeight < 700 ? 7 : 9) : [minimum, 0, maximum];
  for (const v of horizontalTicks) {
    if (v < minimum || v > maximum) continue;
    svg.append(node("line", {x1: dims.plotLeft, x2: dims.plotRight,
      y1: y(v), y2: y(v), class: v === 0 ? "chart-zero" : "chart-grid"}));
    label(svg, dims.plotLeft - 7, y(v) - 3,
      formatValue(v, state.series[0]?.channel, unit), "end");
  }
  if (minimum > 0 || maximum < 0)
    label(svg, dims.plotLeft + 4, dims.plotTop - 10, "Zero outside visible range");
  for (let index = 0; index < xTickCount; index++) {
    const fraction = xTickCount === 1 ? 0 : index / (xTickCount - 1);
    const at = start + (end - start) * fraction;
    const text = new Date(at).toISOString().slice(11, 19) + " UTC";
    const anchor = index === 0 ? "start" : index === xTickCount - 1 ? "end" : "middle";
    label(svg, dims.plotLeft + fraction * dims.plotWidth,
      dims.plotBottom + (dims.focused ? 20 : 26), text, anchor);
  }
  const commandEvents = (state.controlEvents || []).filter(event => {
    const time = Date.parse(event.created_at);
    return Number.isFinite(time) && time >= start && time <= end;
  });
  for (const event of commandEvents) {
    const eventTime = Date.parse(event.created_at);
    const eventX = x(eventTime);
    const marker = node("line", {x1: eventX, x2: eventX, y1: dims.plotTop,
      y2: dims.plotBottom, class: "history-command-event",
      "data-event-type": event.event_type || "control_event",
      "data-event-id": event.event_id || ""});
    const title = node("title");
    title.textContent = `${event.label || event.event_type || "control event"} · ` +
      `${event.summary || ""} · ${event.created_at}`;
    marker.append(title);
    svg.append(marker);
    const eventLabel = node("text", {x: eventX + 3, y: dims.plotTop + 10,
      class: "history-command-label"});
    eventLabel.textContent = (event.label || "command").slice(0, 28);
    svg.append(eventLabel);
  }
  const baseline = getBaselineState();
  const baselineTime = baseline?.captured_at ? Date.parse(baseline.captured_at) : NaN;
  if (baseline && Number.isFinite(baselineTime) && baselineTime >= start && baselineTime <= end) {
    const bx = x(baselineTime);
    const marker = node("line", {x1: bx, x2: bx, y1: dims.plotTop, y2: dims.plotBottom,
      class: "history-baseline-marker", "data-baseline-at": baseline.captured_at});
    const title = node("title");
    title.textContent = `Baseline captured · ${baseline.window_ended_at || baseline.captured_at} · ` +
      `${baseline.sample_count} samples / ${Number(baseline.window_seconds || 0).toFixed(1)} s window`;
    marker.append(title);
    svg.append(marker);
    label(svg, Math.min(dims.plotRight - 4, bx + 3), dims.plotBottom - 5,
      "baseline", "start", "history-baseline-label");
  }
  for (const s of plottedSeries) {
    const reference = baseline?.values?.[s.channel];
    if (!Number.isFinite(Number(reference))) continue;
    const ry = y(Number(reference));
    if (ry < dims.plotTop || ry > dims.plotBottom) continue;
    svg.append(node("line", {x1: dims.plotLeft, x2: dims.plotRight, y1: ry, y2: ry,
      class: "history-baseline-reference", "data-baseline-channel": s.channel,
      "data-baseline-value": Number(reference)}));
  }
  element("chart-title").textContent = groupTitle() + (incrementMode ? " · derived increment" : "");
  const diagnosticPower = state.group === "ac" && state.field === "P" &&
    state.samples.some(s => s.capability_status === "unsupported");
  const resolutionEntries = plottedSeries.map(series => {
    const resolution = persistent ? state.localResolution :
      state.historyResolutions.get(series.channel);
    return {series, resolution, info: resolutionInfo(resolution)};
  });
  const knownResolutionEntries = resolutionEntries.filter(entry => entry.info);
  const resolutionKinds = new Set(knownResolutionEntries.map(
    entry => entry.info.category));
  const mixedResolution = !persistent && resolutionKinds.size > 1;
  let resolutionText = "";
  if (mixedResolution) {
    resolutionText = " · mixed resolution: " + knownResolutionEntries.map(entry =>
      `${seriesName(entry.series)} ${entry.info.text}`).join("; ");
  } else if (knownResolutionEntries.length) {
    resolutionText = ` · ${knownResolutionEntries[0].info.text}`;
  } else if (persistent) {
    resolutionText = " · Omarchy persistent SQLite/RAM-first summaries";
  }
  element("chart-scale").textContent = `${unit} · ${signed ? "Signed" : "Observed"} · ` +
    layersText() + resolutionText +
    (state.partial ? " · More samples available" : "") +
    (diagnosticPower ? " · † diagnostic source (mask-unsupported phase P)" : "") +
    (state.field === "PF" && values.some(v => Math.abs(v) > 1) ?
      " · |PF| > 1 unexpected, unchanged" : "");
  const legend = element("history-legend"); legend.replaceChildren();
  const layerLegend = document.createElement("span");
  layerLegend.className = "history-layer-legend";
  layerLegend.textContent = [
    state.layerSamples ? "● stored samples" : null,
    state.layerTrace ? "— step trace (display)" : null,
    state.layerTrend && !counter ? `━ trend (${state.trendMethod}, derived)` : null,
  ].filter(Boolean).join("  ") || "no layers";
  layerLegend.title = "Only the stored samples are measurements; the step trace " +
    "and trend are derived display geometry.";
  legend.append(layerLegend);
  if (commandEvents.length) {
    const eventLegend = document.createElement("span");
    eventLegend.className = "history-command-legend";
    eventLegend.textContent = `┆ command/session events (${commandEvents.length})`;
    eventLegend.title = commandEvents.map(event =>
      `${event.created_at} · ${event.label || event.event_type}`).join("\n");
    legend.append(eventLegend);
  }
  for (const s of plottedSeries) {
    const segment = document.createElement("span");
    const seriesFill = seriesColor(state.group, state.field, s.phase, s.channel);
    segment.style.color = seriesFill;
    segment.dataset.marker = s.marker || channelMarker(s.phase, state.group);
    segment.dataset.series = s.phase;
    if (s.dashed) segment.dataset.dashed = "true";
    if (s.kind) segment.dataset.seriesKind = s.kind;
    const baseLabel = persistent ? (s.label || s.channel) :
      diagnostic ? (spec?.label || s.channel) :
      state.group === "pv" ? {l1: "PV1", l2: "PV2", total: "Total"}[s.phase] :
      state.group === "battery" ? "Battery" :
      state.group === "internal" ? "Internal" : s.phase.toUpperCase();
    segment.textContent = baseLabel;
    const seriesSample = (state.pages.get(s.channel) || []).find(Boolean) ||
      state.samples.find(item => item.series_id === s.channel) || null;
    const seriesMeta = seriesSample || (diagnostic ?
      {source: "diagnostic", semantic_status: "documented_unverified"} :
      {calculated: isCalculatedHistoryChannel(s.channel) &&
        !s.channel.startsWith("pcc_voltage_estimated_"),
       calculation_origin: s.channel.startsWith("pcc_voltage_estimated_") ?
         "estimated" : "calculated",
       estimated: isEstimatedHistoryChannel(s.channel)});
    const seriesInfo = measurementIndicator(seriesMeta);
    if (seriesInfo.symbols) {
      const seriesIndicator = document.createElement("sup");
      seriesIndicator.className = "measurement-indicator";
      segment.append(seriesIndicator);
      applyMeasurementIndicator(segment, seriesMeta, {
        indicator: seriesIndicator, info: seriesInfo});
    }
    const seriesResolutionEntry = resolutionEntries.find(
      entry => entry.series.channel === s.channel) || null;
    const seriesResolution = seriesResolutionEntry?.resolution;
    const seriesResolutionInfo = seriesResolutionEntry?.info || null;
    if (seriesResolution != null) {
      segment.dataset.resolution = String(seriesResolution);
      segment.dataset.resolutionKind = seriesResolutionInfo?.category || "";
    }
    if (mixedResolution && seriesResolutionInfo) {
      const resolutionTag = document.createElement("small");
      resolutionTag.className = "history-resolution-tag";
      resolutionTag.textContent = seriesResolutionInfo.tag;
      resolutionTag.title = seriesResolutionInfo.text;
      segment.append(document.createTextNode(" "), resolutionTag);
    }
    const unsupported = (state.pages.get(s.channel) || []).some(p =>
      p.capability_status === "unsupported");
    const directionInfo = state.field === "P" && seriesSample ?
      electricalPresentation(s.channel, seriesSample.value, seriesSample, {
        valueText: "value",
      }).direction : null;
    segment.dataset.title = `${s.channel} · ${persistent ?
      "persistent Omarchy recorded history" :
      diagnostic ? "stored diagnostic evidence" :
      s.channel.includes("candidate") ? "provisional definition" : "exact stored channel"}${unsupported ?
        " · † mask-unsupported phase active power; not physically validated; excluded from energy integration" : ""}${
        persistent && s.boundary ? ` · ${s.boundary}` : ""}${
        directionInfo?.qualification ? ` · ${directionInfo.qualification}` : ""}${
        seriesInfo.description ? ` · ${seriesInfo.description}` : ""}`;
    legend.append(segment);
    if (!diagnostic) {
      for (const failure of state.failures.get(s.channel)?.markers || []) {
        const fx = x(Date.parse(failure.at));
        const mark = node("line", {x1: fx, x2: fx, y1: dims.plotTop - 3,
          y2: dims.plotBottom - 1, class: "history-gap"});
        mark.setAttribute("aria-label", `${s.phase} failed request ${failure.at} ${failure.reason}`);
        svg.append(mark);
      }
    }
    const storedPoints = counter ? counterData.map(point => ({
        time: point.time, value: finiteMeasurement(point.value),
        sample: point.sample})) :
      (state.pages.get(s.channel) || []).sort(ordered)
        .map(point => ({
          time: Date.parse(sampleTimestamp(point)),
          value: finiteMeasurement(point.value), sample: point}));
    const increments = counter && backendCounter ? backendCounter.intervals : [];
    const sampleAt = new Map(counterData.map(point => [point.time, point.sample]));
    const displayPoints = counter && incrementMode ?
      increments.filter(entry => entry.value !== null)
        .map(entry => ({time: entry.time, value: entry.value,
          sample: sampleAt.get(entry.time)})) : storedPoints;
    const gapSeconds = seriesGapSeconds(s);
    // Step/hold trace: stored samples only, horizontal then vertical, broken at gaps.
    const diagnosticLine = !diagnostic && (state.pages.get(s.channel) || []).some(p =>
      p.capability_status === "unsupported");
    if (!dense && state.layerTrace && displayPoints.length) {
      const geometry = stepPath(displayPoints, {x, y, gapSeconds, clamp});
      const path = node("path", {d: geometry.d,
        class: (counter && incrementMode ? "history-increment" : "history-signal-trace") +
          (trendActive ? " is-secondary" : ""),
        stroke: seriesColor(state.group, state.field, s.phase, s.channel), fill: "none", "data-series": s.channel,
        "data-diagnostic": diagnosticLine ? "true" : "false",
        "data-series-kind": s.kind || "",
        "data-dashed": s.dashed ? "true" : "false",
        "data-segments": geometry.segments});
      if (diagnosticLine) path.setAttribute("stroke-dasharray", "3 3");
      else if (s.dashed) path.setAttribute("stroke-dasharray", "5 3");
      path.setAttribute("aria-label", `${s.phase} step/hold trace of ` +
        `${counter && incrementMode ? "derived counter increments" : "stored samples"}; ` +
        `${geometry.segments} segment(s), broken at missing data`);
      svg.append(path);
    }
    if (counter) {
      for (const entry of increments) {
        if (entry.state === COUNTER_INCREMENT_STATE) continue;
        const ex = x(entry.time);
        const mark = node("line", {x1: ex, x2: ex, y1: dims.plotTop - 3,
          y2: dims.plotBottom - 1,
          class: entry.state === "gap" ? "history-gap" :
            entry.state === COUNTER_DAILY_STATE ?
              "history-reset history-daily-boundary" : "history-reset"});
        mark.setAttribute("aria-label",
          `${s.phase} counter ${entry.label || entry.state.replaceAll("_", " ")} ` +
          `at ${new Date(entry.time).toISOString()}`);
        svg.append(mark);
      }
    } else {
      for (let index = 1; index < storedPoints.length; index++) {
        if (storedPoints[index].time - storedPoints[index - 1].time > gapSeconds * 1000) {
          const gap = node("line", {x1: x(storedPoints[index - 1].time),
            x2: x(storedPoints[index].time), y1: dims.plotBottom + 5,
            y2: dims.plotBottom + 5, class: "history-gap"});
          gap.setAttribute("aria-label", `${s.phase} ` +
            `${diagnostic ? "missing diagnostic interval" : "missing interval"}`);
          svg.append(gap);
        }
      }
    }
    for (const point of storedPoints) {
      const numeric = finiteMeasurement(point.value);
      if (numeric !== null || !Number.isFinite(point.time)) continue;
      const px = x(point.time);
      const sample = point.sample;
      const missingLine = node("line", {x1: px, x2: px,
        y1: dims.plotTop - 3, y2: dims.plotBottom - 1,
        class: "history-gap history-missing-measurement",
        "data-series": s.channel,
        "data-measurement-id": sample?.measurement_id ?? null,
        "data-outcome": sample?.outcome || "missing"});
      missingLine.setAttribute("aria-label", `${s.phase} missing measurement ` +
        `at ${sample ? timestamp(sample) : new Date(point.time).toISOString()}` +
        `${sample?.error_category ? ` · ${sample.error_category}` : ""}`);
      if (sample) {
        const target = {...sample, phase: s.phase, series_id: s.channel};
        missingLine.style.cursor = "pointer";
        missingLine.addEventListener("click", event => {
          event.stopPropagation();
          select(target).catch(console.error);
        });
      }
      svg.append(missingLine);
    }
    if (dense) {
      const values = new Float64Array(displayPoints.length * 3);
      let selected = -1;
      const selection = state.selected?.series_id === s.channel && identity(state.selected);
      for (let i = 0; i < displayPoints.length; i++) {
        const {time, value, sample} = displayPoints[i];
        const numeric = finiteMeasurement(value);
        const validTime = Number.isFinite(time);
        values[3*i] = validTime ? time : NaN;
        values[3*i+1] = numeric === null ? NaN : numeric;
        values[3*i+2] = sample?.capability_status === "unsupported" ? 1 : 0;
        if (state.layerSamples && numeric !== null && validTime) {
          if (selection && sample.measurement_id === state.selected.measurement_id &&
              identity({...sample, series_id: s.channel}) === selection) selected = i;
          plotModel.points.push({x: x(time), y: clamp(y(numeric)), target: sample, series: s});
        }
      }
      layers.push({key: JSON.stringify([state.deviceId, s.channel]), values, selected,
        shape: segment.dataset.marker, color: seriesFill, diagnostic: diagnosticLine,
        gapSeconds, dashed: Boolean(s.dashed),
        radius: {l1: 2.7, l2: 3, l3: 3.5, total: 2.5}[s.phase] || 2.7});
      continue;
    }
    // Derived trend: rolling mean/median over contiguous stored samples only.
    if (trendActive && storedPoints.length) {
      const trend = rollingTrend(storedPoints, {windowSeconds: state.trendWindow,
        method: state.trendMethod, gapSeconds, minSamples: 3});
      if (trend.length > 1) {
        // Monotone cubic display curve through the derived values only.
        const geometry = monotonePath(trend, {x, y, gapSeconds, clamp});
        const path = node("path", {d: geometry.d, class: "history-trend",
          stroke: seriesColor(state.group, state.field, s.phase, s.channel), fill: "none", "data-series": s.channel,
          "data-diagnostic": diagnosticLine ? "true" : "false",
          "data-series-kind": s.kind || "",
          "data-interpolation": "monotone",
          "data-window": state.trendWindow, "data-method": state.trendMethod});
        if (diagnosticLine) path.setAttribute("stroke-dasharray", "3 3");
        else if (s.dashed) path.setAttribute("stroke-dasharray", "4 3");
        path.setAttribute("aria-label", `${s.phase} derived ${state.trendMethod} trend ` +
          `over ${state.trendWindow} s; not a measurement`);
        svg.append(path);
      } else {
        label(svg, dims.plotLeft + 28, Math.max(14, dims.plotTop - 9),
          `Trend needs at least 3 stored samples within ${state.trendWindow} s`, "start",
          "history-trend-note");
      }
    }
    if (state.layerSamples) {
      for (const point of displayPoints) {
        const numeric = finiteMeasurement(point.value);
        if (numeric === null || !Number.isFinite(point.time)) continue;
        const px = x(point.time);
        const sample = point.sample;
        const actualY = y(numeric), py = clamp(actualY);
        const selected = sample && state.selected &&
          identity({...sample, series_id: s.channel}) === identity(state.selected);
        const baseRadius = {l1: 2.7, l2: 3, l3: 3.5, total: 2.5}[s.phase];
        const sampleInfo = measurementIndicator(sample || seriesMeta);
        const markerName = s.marker || channelMarker(s.phase, state.group);
        const radius = selected ? (trendActive ? 5.5 : 5) :
          trendActive ? baseRadius * .62 : baseRadius;
        const opacity = selected ? 1 : trendActive ? .5 :
          sample?.capability_status === "unsupported" ? .35 : 1;
        const ariaLabel = `${s.phase} ${sample ? timestamp(sample) : ""} ` +
          `${sample ? sample.value : point.value} ${unit}${sampleInfo.symbols ?
            ` ${sampleInfo.originLabel}` : ""}${sample?.source === "diagnostic" ?
            " · stored diagnostic evidence" : ""}${counter && incrementMode ?
            " · derived increment" : ""}${actualY !== py ? " outside vertical range" : ""}`;
        const dataAttrs = {
          "data-measurement-id": sample?.measurement_id || null,
          "data-evidence-id": sample?.evidence_id || null,
          "data-series": s.channel,
          "data-phase": s.phase,
          "data-origin": sampleInfo.origin,
          "data-qualification": sampleInfo.qualification || "",
          "data-indicator": sampleInfo.symbols,
          "data-outside-range": actualY !== py,
          "data-capability": sample?.capability_status || "unknown",
        };
        if (markerName === "square" || markerName === "diamond") {
          const size = radius * 2;
          const shapeAttrs = {
            x: (px - radius).toFixed(2), y: (py - radius).toFixed(2),
            width: size.toFixed(2), height: size.toFixed(2),
            fill: seriesFill,
            opacity,
            stroke: selected ? "var(--text)" : "none", "stroke-width": 1.4,
            class: "history-sample-point",
            "data-marker": markerName,
            ...dataAttrs,
          };
          if (markerName === "diamond")
            shapeAttrs.transform = `rotate(45 ${px.toFixed(2)} ${py.toFixed(2)})`;
          const marker = node("rect", shapeAttrs);
          marker.setAttribute("pointer-events", "none");
          marker.setAttribute("aria-label", ariaLabel);
          svg.append(marker);
          // Transparent circular hit target keeps exact pointer/keyboard
          // compatibility while the visible marker carries the shape identity.
          const hit = node("circle", {
            cx: px.toFixed(2), cy: py.toFixed(2), r: radius.toFixed(2),
            fill: seriesFill, opacity: 0,
            stroke: selected ? "var(--text)" : "none", "stroke-width": 1.4,
            class: "history-sample-hit",
            ...dataAttrs,
          });
          hit.setAttribute("aria-label", ariaLabel);
          if (sample) {
            const target = {...sample, phase: s.phase, series_id: s.channel};
            plotModel.points.push({x: px, y: py, target});
            hit.addEventListener("click", () => select(target));
          }
          svg.append(hit);
        } else {
          const circle = node("circle", {cx: px.toFixed(2), cy: py.toFixed(2),
            r: radius.toFixed(2),
            fill: seriesFill,
            opacity,
            stroke: selected ? "var(--text)" :
              markerName === "ring" ? seriesFill : "none",
            "stroke-width": markerName === "ring" || selected ? 1.4 : 0,
            class: "history-sample-point" + (markerName === "ring" ? " is-ring" : ""),
            "data-marker": markerName,
            ...dataAttrs});
          circle.setAttribute("aria-label", ariaLabel);
          if (sample) {
            const target = {...sample, phase: s.phase, series_id: s.channel};
            plotModel.points.push({x: px, y: py, target});
            circle.addEventListener("click", () => select(target));
          }
          svg.append(circle);
        }
      }
    }
  }
  if (visible.length && unavailableVisible.length) {
    const note = document.createElement("span");
    note.className = "history-status-note";
    const names = [...new Set(unavailableVisible.map(item =>
      seriesName(item.series)))].join(", ");
    const reasons = [...new Set(unavailableVisible.map(item =>
      historyUnavailableMessage(item.info)))].join("; ");
    note.textContent = `History unavailable: ${names} · ${reasons}`;
    note.title = unavailableVisible.map(item =>
      `${item.series.channel}: ${historyUnavailableMessage(item.info)}`).join("\n");
    legend.append(note);
  }
  if (visible.length && errorVisible.length) {
    const note = document.createElement("span");
    note.className = "history-status-note";
    const names = [...new Set(errorVisible.map(item =>
      seriesName(item.series)))].join(", ");
    const reasons = [...new Set(errorVisible.map(item =>
      item.info.message || "request failed"))].join("; ");
    note.textContent = `History communication error: ${names} · ${reasons}`;
    note.title = errorVisible.map(item =>
      `${item.series.channel}: ${item.info.message || "request failed"}`).join("\n");
    legend.append(note);
  }
  if (dense) {
    const theme = getComputedStyle(document.documentElement);
    const frame = {dims, start, end, minimum, maximum, layers,
      scale: window.devicePixelRatio || 1, samples: state.layerSamples, trace: state.layerTrace,
      text: theme.getPropertyValue("--text").trim(),
      inset: theme.getPropertyValue("--inset").trim(),
      trend: trendActive ? {windowSeconds: state.trendWindow, method: state.trendMethod} : null};
    drawFrame(svg, frame, ({shortTrend}) => {
      if (shortTrend) label(svg, dims.plotLeft + 28, Math.max(14, dims.plotTop - 9),
        `Trend needs at least 3 stored samples within ${state.trendWindow} s`, "start",
        "history-trend-note");
    }, renderPlot);
  }
  const allApplicableHidden = !diagnostic && !counter && state.series.length > 0 &&
    !plottedSeries.length;
  if (allApplicableHidden && !visible.length)
    label(svg, dims.plotLeft + dims.plotWidth / 2,
      dims.plotTop + dims.plotHeight / 2,
      "All applicable series are hidden · enable a series to display stored samples",
      "middle", "history-hidden");
  else if (diagnostic && state.diagnosticError && !visible.length)
    label(svg, dims.plotLeft + dims.plotWidth / 2,
      dims.plotTop + dims.plotHeight / 2,
      `Stored diagnostic history unavailable · ${state.diagnosticError}`,
      "middle", "history-unavailable");
  else if (persistent && state.localError && !visible.length)
    label(svg, dims.plotLeft + dims.plotWidth / 2,
      dims.plotTop + dims.plotHeight / 2,
      `Persistent Omarchy history unavailable · ${state.localError}`,
      "middle", "history-unavailable");
  else if (!visible.length && !counter) {
    if (errorVisible.length) {
      const message = [...new Set(errorVisible.map(item =>
        item.info.message || "request failed"))].join("; ");
      label(svg, dims.plotLeft + dims.plotWidth / 2,
        dims.plotTop + dims.plotHeight / 2,
        `History communication error · ${message}`,
        "middle", "history-unavailable");
    } else if (unavailableVisible.length &&
               unavailableVisible.length === plottedSeries.length) {
      const message = [...new Set(unavailableVisible.map(item =>
        historyUnavailableMessage(item.info)))].join("; ");
      label(svg, dims.plotLeft + dims.plotWidth / 2,
        dims.plotTop + dims.plotHeight / 2,
        `History unavailable · ${message}`, "middle", "history-unavailable");
    } else if (unavailableVisible.length) {
      const names = [...new Set(unavailableVisible.map(item =>
        seriesName(item.series)))].join(", ");
      label(svg, dims.plotLeft + dims.plotWidth / 2,
        dims.plotTop + dims.plotHeight / 2,
        `No stored samples in selected time range · History unavailable for ${names}`,
        "middle", "history-unavailable");
    } else if (plottedSeries.length &&
               plottedSeries.every(s => isCalculatedHistoryChannel(s.channel))) {
      label(svg, dims.plotLeft + dims.plotWidth / 2,
        dims.plotTop + dims.plotHeight / 2,
        "No stored samples in selected time range · calculated History has no persisted Viewer cycles",
        "middle");
    } else {
      label(svg, dims.plotLeft + dims.plotWidth / 2,
        dims.plotTop + dims.plotHeight / 2,
        "No stored samples in selected time range", "middle");
    }
  }
  if (counter && !counterData.length)
    label(svg, dims.plotLeft + dims.plotWidth / 2,
      dims.plotTop + dims.plotHeight / 2,
      "No stored counter observations in selected time range", "middle");
}
function eventPlotPoint(svg, event) {
  const ctm = svg.getScreenCTM?.();
  if (ctm && svg.createSVGPoint) {
    const point = svg.createSVGPoint();
    point.x = event.clientX;
    point.y = event.clientY;
    const local = point.matrixTransform(ctm.inverse());
    return {x: local.x, y: local.y};
  }
  const rect = svg.getBoundingClientRect();
  const view = svg.viewBox.baseVal;
  return {
    x: view && rect.width ? (event.clientX - rect.left) / rect.width * view.width : 0,
    y: view && rect.height ? (event.clientY - rect.top) / rect.height * view.height : 0,
  };
}
function nearestPlottedPoint(svg, event) {
  if (!plotModel.points.length) return null;
  const location = eventPlotPoint(svg, event);
  let best = null, bestDistance = Infinity;
  for (const point of plotModel.points) {
    const distance = Math.hypot(point.x - location.x, point.y - location.y);
    if (distance < bestDistance) { best = point; bestDistance = distance; }
  }
  return bestDistance <= 16 ? best : null;
}
function scheduleHistoryResize() {
  if (plotResizeFrame !== null) return;
  plotResizeFrame = requestAnimationFrame(() => {
    plotResizeFrame = null;
    const svg = element("history-plot");
    if (!svg || !state.deviceId || isPanelContentHidden("history")) return;
    const width = Math.round(svg.clientWidth), height = Math.round(svg.clientHeight);
    if (!width || !height) return;
    if (width === lastPlotDimensions.width && height === lastPlotDimensions.height) return;
    renderPlot();
  });
}
function setupHistoryResize() {
  const svg = element("history-plot");
  if (typeof ResizeObserver !== "undefined" && !plotObserver) {
    plotObserver = new ResizeObserver(scheduleHistoryResize);
    plotObserver.observe(svg);
  }
  window.addEventListener("resize", scheduleHistoryResize);
}
async function hydrateLocalRawWords(pinned, selectionGeneration) {
  const recorded = localRecordedAt(pinned);
  const at = Date.parse(recorded);
  if (!Number.isFinite(at) || !pinned.name || !state.deviceId) return;
  const start = new Date(at - 1000).toISOString();
  const end = new Date(at + 1000).toISOString();
  let payload;
  try {
    payload = await queryLocalHistory(state.deviceId, {
      start, end, channels: [pinned.name], limit: 50, includeRaw: true,
    });
  } catch (error) {
    return;
  }
  if (selectionGeneration !== state.selectionGeneration ||
      state.selected !== pinned) return;
  const match = (payload.samples || []).find(sample =>
    (pinned.measurement_id != null &&
     sample.measurement_id === pinned.measurement_id) ||
    (sample.sequence === pinned.sequence &&
     localRecordedAt(sample) === recorded));
  if (!match || match.raw_words === undefined) return;
  pinned.raw_words = match.raw_words;
  const cached = state.localCache?.collectedByChannel?.get(pinned.name);
  if (cached) {
    const key = localSampleKey(pinned);
    const item = cached.get(key) ||
      [...cached.values()].find(sample =>
        sample.measurement_id === pinned.measurement_id);
    if (item) item.raw_words = match.raw_words;
  }
  renderLocalSelection(pinned);
}
function missingAwareValueText(value, name, unit) {
  return value === null || value === undefined ? "—" :
    `${formatValue(value, name, unit)}${unit ? ` ${unit}` : ""}`;
}
function missingAwareStoredText(value, unit) {
  return value === null || value === undefined ? "—" :
    `${value}${unit ? ` ${unit}` : ""}`;
}
function renderSummarySelection(pinned) {
  const info = measurementIndicator(pinned, {valueText: missingAwareValueText(
    pinned.value, pinned.name, pinned.unit)});
  const summary = element("sample-summary");
  summary.replaceChildren();
  const add = (title, value) => {
    const span = document.createElement("span");
    span.appendChild(document.createTextNode(`${title}: `));
    const strong = document.createElement("strong");
    strong.className = "sample-value";
    strong.textContent = String(value);
    span.append(strong);
    summary.append(span);
  };
  const measurementSpan = document.createElement("span");
  measurementSpan.append(document.createTextNode("Measurement: "));
  const strong = document.createElement("strong");
  strong.className = "sample-value";
  strong.textContent = missingAwareValueText(pinned.value, pinned.name, pinned.unit);
  measurementSpan.append(strong);
  summary.append(measurementSpan);
  add("Summary bucket start (UTC)", localRecordedAt(pinned));
  add("Channel", pinned.name);
  add("Resolution", pinned.resolution || "summary");
  add("Aggregation", pinned.aggregation || "mean");
  add("Quality / outcome", `${pinned.quality || "—"} / ${pinned.outcome || "—"}`);
  add("Source", "Compact Omarchy minute/hour/day summary · not a raw sample");
  const details = element("sample-details");
  details.replaceChildren();
  renderDetails(details, {
    "Recording source": "Omarchy compact summaries (read-only)",
    "Meaning": `${pinned.aggregation || "mean"} of stored samples in the ${pinned.resolution || "summary"} bucket; not an exact raw sample and never interpolated`,
    "Value": missingAwareStoredText(pinned.value, pinned.unit),
    "Unit": pinned.unit,
    "Bucket start (UTC)": localRecordedAt(pinned),
    "Min": pinned.min ?? "—",
    "Max": pinned.max ?? "—",
    "First": pinned.first ?? "—",
    "Last": pinned.last ?? "—",
    "Sample count": pinned.sample_count ?? "—",
    "Covered seconds": pinned.covered_seconds ?? "—",
    "Expected seconds": pinned.expected_seconds ?? "—",
    "Gap count": pinned.gap_count ?? "—",
    "Quality": pinned.quality || "—",
    "Quality details": pinned.quality_details ? JSON.stringify(pinned.quality_details) : "—",
    "Integration basis": pinned.integration_basis || "—",
    "Delta Wh": pinned.delta_wh ?? "—",
    "Interval start (UTC)": pinned.delta_start_at || "—",
    "Interval end (UTC)": pinned.delta_end_at || "—",
    "Semantic status": pinned.semantic_status || "—",
    "Sign status": pinned.sign_status || "—",
    "Catalogue": pinned.catalogue_id ? `${pinned.catalogue_id}@${pinned.catalogue_version}` : "—",
    "Decoder": pinned.decoder_version || "—",
    "Source": pinned.source || "omarchy_summary",
    "Measurement ID": pinned.measurement_id ?? "—",
    "Series ID": identity(pinned),
  });
  state.selectedEvidence = {selected: pinned, summary: true};
}

function renderReconstructedSelection(pinned) {
  const info = measurementIndicator(pinned, {valueText: missingAwareValueText(
    pinned.value, pinned.name, pinned.unit)});
  const summary = element("sample-summary");
  summary.replaceChildren();
  const add = (title, value) => {
    const span = document.createElement("span");
    span.appendChild(document.createTextNode(`${title}: `));
    const strong = document.createElement("strong");
    strong.className = "sample-value";
    strong.textContent = String(value);
    span.append(strong);
    summary.append(span);
  };
  const measurementSpan = document.createElement("span");
  measurementSpan.append(document.createTextNode("Measurement: "));
  const strong = document.createElement("strong");
  strong.className = "sample-value";
  strong.textContent = missingAwareValueText(pinned.value, pinned.name, pinned.unit);
  measurementSpan.append(strong);
  if (info.symbols) {
    const indicator = document.createElement("sup");
    indicator.className = "measurement-indicator";
    measurementSpan.append(indicator);
    applyMeasurementIndicator(measurementSpan, pinned, {
      indicator, info, prefix: measurementSpan.textContent});
  }
  summary.append(measurementSpan);
  add("Timestamp (UTC)", localRecordedAt(pinned));
  add("Channel", pinned.series_id || pinned.name);
  add("Snapshot sequence", pinned.sequence ?? "—");
  add("Quality / outcome", `${pinned.quality || "—"} / ${pinned.outcome || "—"}`);
  add("Fresh", pinned.fresh === true ? "yes" : "no");
  add("Source", "Exact raw reconstruction on Viewer from retained Omarchy block");
  const details = element("sample-details");
  details.replaceChildren();
  const derivation = pinned.derivation || null;
  renderDetails(details, {
    "Recording source": "Omarchy retained raw AC/PV block (read-only); decoded and derived on the Viewer workstation",
    "Measurement origin": info.originLabel,
    "Qualification": info.qualificationText || "None",
    "Formula": info.formula || (derivation && derivation.formula) || "—",
    "Assumption": info.assumption || (derivation && derivation.assumption) || "—",
    "Source location": info.sourceLocation || (derivation && derivation.source_location) || "—",
    "Source measurements": info.sourceText || "—",
    "Device": pinned.device_id,
    "Channel": pinned.series_id || pinned.name,
    "Value": missingAwareStoredText(pinned.value, pinned.unit),
    "Unit": pinned.unit,
    "Recorded (UTC)": localRecordedAt(pinned),
    "Block capture response (UTC)": pinned.response_received_at || "—",
    "Block request (UTC)": pinned.request_started_at || "—",
    "Snapshot sequence": pinned.sequence ?? "—",
    "Block": pinned.block_name || "—",
    "Raw block observation ID": pinned.raw_block_id ?? pinned.measurement_id ?? "—",
    "Measurement ID": pinned.measurement_id ?? "—",
    "Quality": pinned.quality || "—",
    "Outcome": pinned.outcome || "—",
    "Fresh": pinned.fresh === true ? "yes" : "no",
    "Error category": pinned.error_category || "—",
    "Error": pinned.error || "—",
    "Semantic status": pinned.semantic_status || "—",
    "Sign status": pinned.sign_status || "—",
    "Capability": pinned.capability_status || "unknown",
    "Register": pinned.raw_address != null ?
      `0x${Number(pinned.raw_address).toString(16).toUpperCase()}` : "—",
    "Original words": pinned.raw_words == null ? "—" : JSON.stringify(pinned.raw_words),
    "Catalogue": pinned.catalogue_id ?
      `${pinned.catalogue_id}@${pinned.catalogue_version}` : "—",
    "Block catalogue": pinned.block_catalogue_id ?
      `${pinned.block_catalogue_id}@${pinned.block_catalogue_version}` : "—",
    "Decoder": pinned.decoder_version || "—",
    "Resolution / aggregation": `${pinned.resolution || "—"} / ${pinned.aggregation || "—"}`,
    "Reconstruction basis": pinned.reconstruction_basis || "—",
    "Derivation": pinned.derived_local ? null :
      ((pinned.calculated || pinned.series_calculated) ? JSON.stringify(pinned.derivation) : "Decoded reconstructed measurement"),
    "Original block words count": pinned.raw_block_word_count ?? "—",
    "Series ID": identity(pinned),
  });
  state.selectedEvidence = {selected: pinned, reconstructed_local: true,
    history_source: "omarchy_raw_reconstruction"};
}

function renderLocalSelection(pinned) {
  const persistent = isPersistentHistoryGroup(state.group);
  const fieldText = persistent ?
    (PERSISTENT_FIELD_LABELS[state.field] || state.field) : state.field;
  const info = measurementIndicator(pinned, {valueText: missingAwareValueText(
    pinned.value, pinned.name, pinned.unit)});
  const summary = element("sample-summary");
  summary.replaceChildren();
  const add = (title, value) => {
    const span = document.createElement("span");
    span.appendChild(document.createTextNode(`${title}: `));
    const strong = document.createElement("strong");
    strong.className = "sample-value";
    strong.textContent = String(value);
    span.append(strong);
    summary.append(span);
  };
  const measurementSpan = document.createElement("span");
  measurementSpan.append(document.createTextNode("Measurement: "));
  const strong = document.createElement("strong");
  strong.className = "sample-value";
  strong.textContent = missingAwareValueText(pinned.value, pinned.name, pinned.unit);
  measurementSpan.append(strong);
  if (info.symbols) {
    const indicator = document.createElement("sup");
    indicator.className = "measurement-indicator";
    measurementSpan.append(indicator);
    applyMeasurementIndicator(measurementSpan, pinned, {
      indicator, info, prefix: measurementSpan.textContent});
  }
  summary.append(measurementSpan);
  add("Recorded timestamp (UTC)", localRecordedAt(pinned));
  add("Source block response (UTC)", pinned.original_response_received_at ||
    (pinned.derived_local ? "same paired snapshot" : pinned.response_received_at || "—"));
  add("Channel", pinned.series_id || pinned.name);
  add("Snapshot sequence", pinned.sequence ?? pinned.cycle_id ?? "—");
  add("Quality / outcome", `${pinned.quality || "—"} / ${pinned.outcome || "—"}`);
  add("Fresh", pinned.fresh === true ? "yes" : "no");
  add("Field", fieldText);
  const details = element("sample-details");
  details.replaceChildren();
  const ownerRam = pinned.source === "local_acquisition";
  renderDetails(details, {
    "Recording source": ownerRam ?
      "Omarchy shared local-acquisition RAM ring (read-only) · exact retained owner sample" :
      "Persistent Omarchy local acquisition SQLite (read-only) · RAM-first 15 min + compact summaries",
    "Measurement origin": info.originLabel,
    "Qualification": info.qualificationText || "None",
    "Formula": info.formula || "—",
    "Assumption": info.assumption || "—",
    "Source location": info.sourceLocation || "—",
    "Boundary": pinned.boundary || "—",
    "Source measurements": info.sourceText || "—",
    "Device": pinned.device_id,
    "Channel": pinned.series_id || pinned.name,
    "Value": missingAwareStoredText(pinned.value, pinned.unit),
    "Unit": pinned.unit,
    "Original recorder unit": pinned.original_unit || pinned.unit,
    "Recorded (UTC)": localRecordedAt(pinned),
    "Source block request (UTC)": pinned.original_request_started_at ||
      pinned.request_started_at || "—",
    "Source block response (UTC)": pinned.original_response_received_at ||
      (pinned.derived_local ? "same paired snapshot" : pinned.response_received_at || "—"),
    "Snapshot sequence": pinned.sequence ?? "—",
    "Block": pinned.block_name || pinned.block_id || "—",
    "Measurement ID": pinned.measurement_id ?? "—",
    "Quality": pinned.quality || "—",
    "Outcome": pinned.outcome || "—",
    "Fresh": pinned.fresh === true ? "yes" : "no",
    "Error category": pinned.error_category || "—",
    "Error": pinned.error || "—",
    "Semantic status": pinned.semantic_status || "—",
    "Sign status": pinned.sign_status || "—",
    "Catalogue": pinned.catalogue_id ?
      `${pinned.catalogue_id}@${pinned.catalogue_version}` : "—",
    "Decoder": pinned.decoder_version || "—",
    "Recorder source": pinned.recorder_source || pinned.source || "—",
    "Original words": pinned.raw_words == null ? "—" : JSON.stringify(pinned.raw_words),
    "Series ID": identity(pinned),
    "Coverage": state.localCoverage ?
      `${(state.localCoverage.coverage * 100).toFixed(1)}% selected window · ${state.localCoverage.gaps} gap(s)` : "—",
  });
  state.selectedEvidence = {selected: pinned, local_history: true,
    coverage: state.localCoverage, retention: state.localRetention};
}

export async function select(item, pin = true) {
  if (!item) return;
  const pinned = {...item};
  state.selectionGeneration++;
  state.selected = pinned;
  state.pinned = pin;
  clearCopyFeedback();
  mode();
  renderPlot();
  if (pinned.source === "omarchy_raw_reconstruction") {
    renderReconstructedSelection(pinned);
    return;
  }
  if (pinned.source === "omarchy_summary" ||
      ["minute", "hour", "day"].includes(pinned.resolution)) {
    renderSummarySelection(pinned);
    return;
  }
  if (pinned.source === "local_acquisition" ||
      pinned.source === "local_acquisition_history" ||
      pinned.source === "local_acquisition_integration") {
    renderLocalSelection(pinned);
    if ((pinned.source === "local_acquisition" ||
         pinned.source === "local_acquisition_history") &&
        !pinned.derived_local && pinned.raw_words === undefined) {
      hydrateLocalRawWords(pinned, state.selectionGeneration).catch(() => {});
    }
    return;
  }
  if (pinned.source === "diagnostic") {
    renderDiagnosticSelection(pinned);
    return;
  }
  const selectionGeneration = state.selectionGeneration;
  const selectedId = identity(pinned);
  let exact, related;
  try {
    [exact, related] = await Promise.all([
      querySample(pinned.device_id, pinned.measurement_id),
      queryCycle(pinned.device_id, pinned.cycle_id)]);
  } catch (error) {
    if (!/^404\b/.test(error.message)) throw error;
    if (selectionGeneration !== state.selectionGeneration || selectedId !== identity(state.selected)) return;
    const pinnedInfo = measurementIndicator(pinned);
    const summary = element("sample-summary"); summary.replaceChildren();
    const note = document.createElement("span");
    note.textContent = "This sample is no longer retained. The configured recording " +
      "period has expired or rolling cleanup removed its cycle.";
    summary.append(note);
    const details = element("sample-details"); details.replaceChildren();
    renderDetails(details, {
      Status: "No longer retained",
      "Measurement ID": pinned.measurement_id,
      Cycle: pinned.cycle_id,
      Channel: pinned.series_id,
      "Last known timestamp (UTC)": pinned.response_received_at,
      "Selected value (last known)": `${pinned.value} ${pinned.unit}${pinnedInfo.symbols}`,
      "Measurement origin": pinnedInfo.originLabel,
      Note: "Previously deleted measurements cannot be restored.",
    });
    state.selectedEvidence = null;
    return;
  }
  if (selectionGeneration !== state.selectionGeneration || selectedId !== identity(state.selected)) return;
  if ((pinned.calculated || pinned.series_calculated) && !pinned.derivation &&
      pinned.block_id != null) {
    try {
      const detail = await queryCalculatedSample(pinned.device_id, pinned.block_id,
                                                pinned.series_id);
      if (selectionGeneration !== state.selectionGeneration || selectedId !== identity(state.selected)) return;
      if (detail) Object.assign(pinned, detail);
    } catch (error) {
      if (!/^404\b/.test(error.message)) throw error;
    }
  }
  const sameBlock = related.measurements.filter(m => m.block_id === pinned.block_id);
  const byName = new Map(sameBlock.map(m => [m.name, m]));
  const sourceLookup = new Map(related.measurements.map(m => [m.measurement_id, m]));
  const domainName = state.group === "battery" ? "Battery" :
    state.group === "pv" ? "DC input" :
    state.group === "internal" ? "Internal" : "AC";
  const phaseName = phase => state.group === "battery" ? "Battery" :
    state.group === "pv" ? {l1: "PV1", l2: "PV2", l3: "—", total: "Total"}[phase] :
    state.group === "internal" ? "Internal" : phase.toUpperCase();
  const phasePrefix = state.group === "battery" || state.group === "internal" ?
    "" : `${phaseName(pinned.phase)} `;
  const selectedText = `${domainName} · ${phasePrefix}${fieldLabel(state.field)}(t) · ${
    formatValue(pinned.value, pinned.series_id, pinned.unit)} ${pinned.unit}`;
  const selectedPresentation = electricalPresentation(pinned.series_id, pinned.value,
    pinned, {valueText: selectedText, stale: false});
  const pinnedInfo = measurementIndicator(pinned, {
    sourceLookup, direction: selectedPresentation.direction,
  });
  const summary = element("sample-summary"); summary.replaceChildren();
  const add = (title, value, color, className = "", measurement = null,
               indicatorInfo = null, presentation = null) => {
    const span = document.createElement("span");
    span.append(document.createTextNode(`${title}: `));
    const strong = document.createElement("strong");
    strong.className = "sample-value";
    strong.textContent = String(value);
    const directionTitle = presentation?.direction ?
      presentation.direction.accessibleLabel : "";
    if (presentation) {
      applyElectricalValue(strong, presentation);
    } else if (color) {
      strong.style.color = color;
      span.classList.add("sample-marker");
    }
    if (className) strong.classList.add(className);
    span.append(strong);
    const info = indicatorInfo || (measurement ? measurementIndicator(measurement,
      {sourceLookup, direction: presentation?.direction}) : null);
    if (info && info.symbols) {
      const indicator = document.createElement("sup");
      indicator.className = "measurement-indicator";
      span.append(indicator);
      applyMeasurementIndicator(span, measurement, {
        indicator, info, prefix: span.textContent,
        suffix: color ? undefined : undefined});
    }
    span.dataset.title = [directionTitle, info?.symbols ? info.description : null]
      .filter(Boolean).join("; ");
    summary.append(span);
  };
  add("Timestamp (UTC)", pinned.response_received_at);
  add("Measurement", selectedText,
    undefined, "", pinned, pinnedInfo, selectedPresentation);
  add("Channel", pinned.series_id);
  if (state.group !== "battery" && state.group !== "internal") {
    for (const phase of PHASES) {
      if (phaseName(phase) === "—") continue;
      const channel = channelFor(state.group, state.location, state.field, phase);
      const row = byName.get(channel);
      let value = channel === pinned.series_id &&
        (pinned.calculated || pinned.series_calculated) ? pinned : row;
      if (!value && related.derived?.[channel]) {
        const calculation = related.derived[channel];
        value = {...calculation,
          calculated: calculation.calculated !== false,
          semantic_status: calculation.semantic_status ||
            (calculation.calculated === false ? "estimated" : "calculated")};
      }
      const text = value ? `${formatValue(value.value, channel, value.unit)} ${value.unit}` : "—";
      const presentation = electricalPresentation(channel, value?.value ?? null, value, {
        valueText: text, stale: false,
      });
      add(phaseName(phase), text, undefined, "", value, null, presentation);
    }
  }
  const measurementPoint = state.group === "battery" ? "Battery (inverter-reported)" :
    state.group === "pv" ? "DC input (inverter-reported)" :
    state.group === "internal" ? "Internal (documented candidate)" :
    pinned.location || "Historical definition unavailable";
  const details = element("sample-details"); details.replaceChildren();
  const qualificationDetail = pinnedInfo.qualified ?
    pinnedInfo.qualificationText || qualificationDescription(pinned) ||
      pinnedInfo.qualified :
    pinnedInfo.estimated ?
      "Explicitly estimated from an assumption; no diagnostic source qualification" :
      pinnedInfo.calculated ?
        "None (calculated quantity without diagnostic source qualification)" :
        "Directly reported without diagnostic qualification";
  const values = {
    "Measurement point": measurementPoint,
    "Measurement origin": pinnedInfo.originLabel,
    "Qualification": qualificationDetail,
    "Calculation quantity": pinnedInfo.quantity || "—",
    "Calculation formula": pinnedInfo.formula || "—",
    "Calculation location": pinnedInfo.location || "—",
    "Source location": pinnedInfo.sourceLocation || "—",
    "Calculation assumptions": pinnedInfo.assumption || "—",
    "Source qualification": pinnedInfo.sourceQualification || "None",
    "Calculation eligibility": pinnedInfo.eligibilityLabel || "—",
    "Estimate status": pinnedInfo.estimateStatus || "not_estimated",
    "Topology applicability": pinnedInfo.topology ?
      JSON.stringify(pinnedInfo.topology) : "—",
    "Calculation version": pinnedInfo.version || "—",
    "Measurement ID": exact.measurement_id, Device: exact.device_id, Cycle: exact.cycle_id,
    Capability: exact.capability_status || "unknown",
    "Same-cycle calculations": JSON.stringify(related.derived || {}),
    "Raw block": exact.block_id, Channel: pinned.series_id, "Series ID": identity(pinned),
    Register: `0x${exact.raw_address.toString(16).toUpperCase()}`,
    "Original words": JSON.stringify(exact.raw_words),
    "Original stored value": `${exact.value} ${exact.unit}`,
    "Selected value": pinned.value === null || pinned.value === undefined ?
      "—" : `${pinned.value} ${pinned.unit}${pinnedInfo.symbols}`,
    Derivation: (pinned.calculated || pinned.series_calculated) ?
      JSON.stringify(pinned.derivation) : "Reported decoded measurement",
    "Source measurements": pinnedInfo.sourceText || JSON.stringify(pinned.sources || [exact.measurement_id]),
    "Source measurement evidence": JSON.stringify(pinned.sources || [exact.measurement_id]),
    "Request (UTC)": exact.request_started_at, "Timestamp (UTC)": exact.response_received_at,
    "Acquisition time (ms)": exact.communication_latency_ms,
    Catalogue: `${exact.catalogue_id}@${exact.catalogue_version}`,
    "Historical definition": pinned.definition_status,
    "Catalogue compatibility": exact.catalogue_compatibility_status,
    Decoder: exact.decoder_version, Communication: exact.communication_outcome,
    Decoding: exact.decode_outcome, Storage: exact.storage_outcome,
    Semantics: exact.semantic_status, Validation: exact.validation_status,
    "Sign status": exact.sign_status,
  };
  renderDetails(details, values);
  state.selectedEvidence = {selected: pinned, exact, same_block: sameBlock,
    derived: related.derived, original_block: related.blocks.find(b => b.block_id === pinned.block_id)};
}
function renderDetails(details, values) {
  for (const [title, value] of Object.entries(values)) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = title;
    const printed = String(value ?? "—");
    if (printed.length > 160) {
      const disclosure = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Show full stored context";
      const full = document.createElement("code");
      full.textContent = printed;
      disclosure.append(summary, full);
      dd.append(disclosure);
    } else dd.textContent = printed;
    details.append(dt, dd);
  }
}
function renderDiagnosticSelection(pinned) {
  const spec = specFor() || {};
  const diagnosticMeta = {...pinned, source: "diagnostic", diagnostic_kind: "diagnostic"};
  const pinnedInfo = measurementIndicator(diagnosticMeta);
  const summary = element("sample-summary"); summary.replaceChildren();
  const add = (title, value, measurement = null, info = null) => {
    const span = document.createElement("span");
    span.textContent = `${title}: ${value}`;
    if (info && info.symbols) {
      const indicator = document.createElement("sup");
      indicator.className = "measurement-indicator";
      span.append(indicator);
      applyMeasurementIndicator(span, measurement, {
        indicator, info, prefix: span.textContent});
      span.dataset.title = info.description;
    }
    summary.append(span);
  };
  const unresolved = spec.unit === "unresolved";
  add("Timestamp (UTC)", pinned.observed_at);
  add("Measurement", `${spec.label || state.field} · ` +
    (pinned.value === null || pinned.value === undefined ? "—" :
      unresolved ? `raw ${pinned.value}` :
      `${formatValue(pinned.value, pinned.series_id, pinned.unit)} ${pinned.unit}`),
    diagnosticMeta, pinnedInfo);
  add("Channel", `${spec.kind}`);
  if (unresolved) add("Unit", "unresolved · raw value");
  const details = element("sample-details"); details.replaceChildren();
  renderDetails(details, {
    "Measurement origin": pinnedInfo.originLabel,
    "Qualification": qualificationDescription(diagnosticMeta),
    "Calculation eligibility": "not calculation-eligible (diagnostic stored evidence)",
    "Source kind": spec.kind, Field: spec.field, Device: state.deviceId,
    "Timestamp (UTC)": pinned.observed_at,
    Value: pinned.value === null || pinned.value === undefined ? "—" : pinned.value,
    Unit: pinned.unit || spec.unit,
    "Displayed unit": unresolved ? "raw (unit unresolved)" : pinned.unit,
    "Original words": JSON.stringify(pinned.raw_words),
    Register: pinned.address == null ? "—" :
      `0x${Number(pinned.address).toString(16).toUpperCase()}`,
    Scale: pinned.scale, "Data type": pinned.data_type,
    "Semantic status": pinned.semantic_status,
    "Snapshot": pinned.snapshot_id, "Snapshot status": pinned.snapshot_status,
    "Snapshot completed (UTC)": pinned.snapshot_completed_at,
    "Block": pinned.block, "Block address": pinned.block_address == null ? "—" :
      `0x${Number(pinned.block_address).toString(16).toUpperCase()}`,
    "Block registers": pinned.block_count,
    "Acquisition time (ms)": pinned.latency_ms,
    Catalogue: pinned.catalogue, Decoder: pinned.decoder_version,
    "Series ID": identity(pinned),
  });
  state.selectedEvidence = {selected: pinned, diagnostic: {
    kind: spec.kind, field: spec.field, snapshot_id: pinned.snapshot_id,
    snapshot_status: pinned.snapshot_status, raw_words: pinned.raw_words,
    address: pinned.address, scale: pinned.scale, data_type: pinned.data_type,
    semantic_status: pinned.semantic_status, catalogue: pinned.catalogue,
    decoder_version: pinned.decoder_version}};
}
function setLayer(name, value) {
  state[name] = value;
  renderPlot();
  if (measurementKind() === "counter") renderCounterSummary();
}
export function setupHistory() {
  if (historySetup) return;
  historySetup = true;
  element("history-group").addEventListener("change", event =>
    changeContext(() => { state.group = event.target.value; }));
  element("history-location").addEventListener("change", event =>
    changeContext(() => { state.location = event.target.value; }));
  element("history-plot").addEventListener("keydown", event => {
    if (!["ArrowRight", "ArrowLeft"].includes(event.key)) return;
    event.preventDefault();
    const points = state.samples.filter(s => state.visible.has(s.phase));
    const index = points.findIndex(s => state.selected && identity(s) === identity(state.selected));
    const next = index < 0 ? (event.key === "ArrowRight" ? 0 : points.length - 1) :
      Math.max(0, Math.min(points.length - 1, index + (event.key === "ArrowRight" ? 1 : -1)));
    select(points[next]).catch(console.error);
  });
  element("history-plot").addEventListener("click", event => {
    if (event.target.closest?.("circle")) return;
    const nearest = nearestPlottedPoint(element("history-plot"), event);
    if (nearest) {
      const {target, series} = nearest;
      select(series ? {...target, phase: series.phase, series_id: series.channel} : target)
        .catch(console.error);
    }
  });
  element("history-pause").addEventListener("click", () => {
    state.paused = !state.paused;
    if (state.paused) { invalidate(); state.follow = false; }
    else {
      // Resuming browser refresh never clears the selected or pinned sample.
      state.follow = true; state.end = null;
      refreshHistory(true).catch(console.error);
    }
    mode();
  });
  element("history-live").addEventListener("click", () => {
    if (!state.paused && state.follow && !state.pinned) return;
    invalidate();
    state.selectionGeneration++;
    state.selected = state.selectedEvidence = null;
    state.pinned = false;
    state.paused = false; state.follow = true; state.end = null;
    state.pages = new Map(); state.localCache = null; state.energyAt = 0;
    clearCopyFeedback();
    refreshHistory(true).catch(console.error);
    mode();
  });
  element("history-older").addEventListener("click", () => {
    if (!state.end) return;
    state.follow = false;
    state.end = new Date(Date.parse(state.end) -
      Number(element("history-window").value) * 1000).toISOString();
    state.pages = new Map(); state.localCache = null; state.energyAt = 0;
    state.diagnosticError = null;
    refreshHistory(true).catch(console.error);
    mode();
  });
  element("history-window").addEventListener("change", () => {
    state.pages = new Map(); state.localCache = null; state.energyAt = 0;
    refreshHistory(true).catch(console.error);
  });
  element("history-samples").addEventListener("change", event =>
    setLayer("layerSamples", Boolean(event.target.checked)));
  element("history-trace").addEventListener("change", event =>
    setLayer("layerTrace", Boolean(event.target.checked)));
  element("history-layer-trend").addEventListener("change", event => {
    const enabling = event.target.checked && !state.layerTrend;
    state.layerTrend = Boolean(event.target.checked);
    if (enabling && state.layerTrace) {
      // One-time declutter when the trend is switched on; the operator can
      // re-enable the step trace afterwards and that choice is respected.
      state.layerTrace = false;
      element("history-trace").checked = false;
    }
    syncLayerControls();
    renderPlot();
    if (measurementKind() === "counter") renderCounterSummary();
  });
  element("history-trend-window").addEventListener("change", event => {
    state.trendWindow = Number(event.target.value);
    renderPlot();
  });
  element("history-trend-method").addEventListener("change", event => {
    state.trendMethod = event.target.value;
    renderPlot();
  });
  for (const radio of document.querySelectorAll("[name=history-counter-mode]"))
    radio.addEventListener("change", event => {
      if (!event.target.checked || measurementKind() !== "counter") return;
      state.counterMode = event.target.value;
      renderPlot();
      renderCounterSummary();
      mode();
    });
  for (const name of ["history-min", "history-max"])
    element(name).addEventListener("change", renderPlot);
  element("history-reset-zoom")?.addEventListener("click", () => {
    element("history-min").value = "";
    element("history-max").value = "";
    renderPlot();
  });
  element("copy-sample").addEventListener("click", copySample);
  onPanelExpanded("history", () => {
    renderPlot();
    refreshHistory(true).catch(console.error);
  });
  onFocusChange(({panel}) => {
    if (isPanelContentHidden("history")) {
      // A focused Four-Quadrant view suppresses hidden history work entirely.
      if (state.controller) {
        state.controller.abort();
        state.controller = null;
      }
      return;
    }
    requestAnimationFrame(() => {
      if (isPanelContentHidden("history")) return;
      renderPlot();
      if (state.deviceId && state.diagnosticFields === null)
        loadDiagnosticAvailability();
      if (!state.paused && state.follow) {
        if (panel === "history" && isPanelCollapsed("history"))
          refreshHistory(true).catch(console.error);
        else
          refreshHistory().catch(console.error);
      }
    });
  });
  setupHistoryResize();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (state.controller) state.controller.abort();
      state.controller = null;
      return;
    }
    if (deferredPlot) renderPlot();
    if (!state.paused && state.follow && !isPanelContentHidden("history"))
      refreshHistory(true).catch(console.error);
  });
}
