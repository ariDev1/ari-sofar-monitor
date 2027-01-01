// Read-only visualization of the autonomous EMS controller's assigned Emonio
// P3 measurement source. Values come only from the authenticated Viewer proxy;
// this module never talks to a device and never substitutes external readings
// for SOFAR or CHINT evidence.
import {emsControllerEmonioMeasurement} from "./api.js";
import {createRefreshScheduler, pageHidden} from "./refresh-scheduler.js";
import {
  attachPanel, isFocusMode, isPanelContentHidden, onFocusChange,
  onPanelExpanded, setPanelSummary,
} from "./workspace.js";
import {formatValue} from "./formatting.js";
import {applyElectricalValue, electricalPresentation} from "./color-semantics.js";

const PANEL_ID = "external-measurements";
const CONTRACT = "ari_sofar_emonio_measurement_v1";
const PHASES = ["A", "B", "C"];
const RAW_BLOCKS = ["A", "B", "C", "TOTAL"];

const TOTAL_SPECS = [
  {key: "p", label: "Active power", name: "external_active_power_total",
    unit: "W", title: "Meter-reported signed active power total (meter-native sign preserved)"},
  {key: "q", label: "Reactive power", name: "external_reactive_power_total",
    unit: "var", title: "Meter-reported signed reactive power total (meter-native sign preserved)"},
  {key: "s", label: "Apparent power", name: "external_apparent_power_total",
    unit: "VA", title: "Meter-reported apparent power total"},
  {key: "pf", label: "Power factor", name: "external_power_factor_total",
    unit: "", title: "Meter-reported power factor total"},
];

const PHASE_ROWS = [
  {key: "vrms", label: "Voltage", name: "external_voltage", unit: "V"},
  {key: "irms", label: "Current", name: "external_current", unit: "A"},
  {key: "p", label: "Active power", name: "external_active_power", unit: "W"},
  {key: "q", label: "Reactive power", name: "external_reactive_power", unit: "var"},
  {key: "s", label: "Apparent power", name: "external_apparent_power", unit: "VA"},
  {key: "pf", label: "Power factor", name: "external_power_factor", unit: ""},
  {key: "frequency", label: "Frequency", name: "external_frequency", unit: "Hz"},
];

const DETAIL_SECTIONS = [
  ["Device identity & provenance", [
    ["device_id", "Assigned device"],
    ["firmware_version", "Firmware provenance"],
    ["measurement_point", "Measurement point"],
    ["phase_mapping", "Configured phase mapping"],
    ["sign_convention", "Sign convention"],
    ["transport", "Transport"],
    ["acquisition_owner", "Acquisition owner"],
    ["endpoint", "Endpoint"],
  ]],
  ["Acquisition & quality", [
    ["poll_interval_s", "Poll interval"],
    ["timeout_s", "Timeout"],
    ["max_age_s", "Maximum age"],
    ["reconnect_backoff_s", "Reconnect backoff"],
    ["state", "Acquisition state"],
    ["fresh", "Fresh"],
    ["stale", "Stale"],
    ["stale_reason", "Stale reason"],
    ["quality", "Latest sample quality"],
    ["warnings", "Warnings"],
  ]],
  ["Communication statistics", [
    ["cycle_id", "Latest cycle id"],
    ["cycles_total", "Cycles attempted"],
    ["successful_cycles", "Successful cycles"],
    ["valid_cycles", "Valid cycles"],
    ["degraded_cycles", "Degraded cycles"],
    ["failed_cycles", "Failed cycles"],
    ["timeouts", "Timeouts"],
    ["transport_errors", "Transport errors"],
    ["protocol_errors", "Protocol errors"],
    ["modbus_exceptions", "Modbus exceptions"],
    ["decode_errors", "Decode errors"],
    ["internal_errors", "Internal errors"],
    ["connections_opened", "TCP connections opened"],
    ["reconnects", "Reconnects"],
    ["consecutive_failures", "Consecutive failures"],
    ["last_attempt_outcome", "Last attempt outcome"],
    ["last_attempt_at", "Last attempt (UTC)"],
    ["last_success_at", "Last success (UTC)"],
    ["last_recovery_at", "Last recovery (UTC)"],
    ["last_failure", "Last failure"],
  ]],
  ["Timestamps", [
    ["started_at", "Cycle started (UTC)"],
    ["completed_at", "Cycle completed (UTC)"],
    ["cycle_span_ms", "Cycle span"],
    ["sample_age_s", "Sample age at response"],
    ["block_timestamps", "Per-block request / acquisition timestamps"],
  ]],
  ["Register map & calculated residuals", [
    ["register_map", "Register map identity"],
    ["register_count", "Registers per block"],
    ["word_order", "Word order"],
    ["block_bases", "Block bases"],
    ["fields", "Field offsets"],
    ["sum_p", "Calculated ΣP (A+B+C) *"],
    ["sum_q", "Calculated ΣQ (A+B+C) *"],
    ["sum_s", "Calculated ΣS (A+B+C) *"],
    ["delta_p", "Calculated ΔP (TOTAL − ΣP) *"],
    ["delta_q", "Calculated ΔQ (TOTAL − ΣQ) *"],
    ["delta_s", "Calculated ΔS (TOTAL − ΣS) *"],
  ]],
];

const state = {
  setup: false,
  scheduler: null,
  activeDeviceId: null,
  token: 0,
  panel: null,
  nodes: null,
  panelDeviceId: null,
  currentResponse: null,
  currentMeasurement: null,
  offlineError: null,
  lastResponseAt: 0,
  knownConfigured: new Map(),
  knownHeaders: new Map(),
  needsDiscovery: false,
};

function element(tag, className = "", text = null, title = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== null) node.textContent = text;
  if (title) node.title = title;
  return node;
}

function utcText(value) {
  if (!value) return "—";
  return String(value).replace("T", " ").replace("+00:00", "Z");
}

function formatAge(seconds) {
  if (seconds === null || seconds === undefined ||
      !Number.isFinite(Number(seconds))) return "—";
  const value = Math.max(0, Number(seconds));
  if (value < 120) return `${value.toFixed(1)} s`;
  if (value < 7200) return `${(value / 60).toFixed(1)} min`;
  return `${(value / 3600).toFixed(1)} h`;
}

function humanMeasurementPoint(value) {
  const raw = String(value || "").trim();
  if (!raw) return "Measurement point not configured";
  if (/^heat_pump_feeder_(on_)?branch_b$/i.test(raw) ||
      /^heat_pump.*branch_b$/i.test(raw)) return "Heat pump · Branch B";
  return raw.split(/[_\s]+/).filter(Boolean)
    .map(word => word[0].toUpperCase() + word.slice(1)).join(" ");
}

function humanState(value) {
  const text = String(value || "").replaceAll("_", " ").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : "Unavailable";
}

function displayValue(value, spec) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "—";
  return formatValue(numeric, spec.name, spec.unit);
}

function hexWord(value) {
  const numeric = Number(value);
  if (!Number.isInteger(numeric) || numeric < 0 || numeric > 0xFFFF) return "—";
  return `0x${numeric.toString(16).toUpperCase().padStart(4, "0")}`;
}

function formatMaybeNumber(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric.toFixed(digits) : "—";
}

function valueBlock(spec) {
  const host = element("div", "external-total");
  host.dataset.externalTotal = spec.key;
  const label = element("span", "label", spec.label, spec.title);
  const valueRow = element("div", "external-total-value");
  const strong = element("strong", "electrical-value", "—");
  strong.dataset.externalField = spec.key;
  strong.dataset.reported = "true";
  const unit = element("span", "unit", spec.unit);
  const meta = element("span", "external-total-meta", "meter-reported", spec.title);
  valueRow.append(strong, unit);
  host.append(label, valueRow, meta);
  return {host, strong, unit};
}

function buildPanel() {
  const panel = element("section", "external-measurements-section");
  panel.setAttribute("aria-label", "External measurements");
  const header = element("div", "section-title panel-header external-header");
  const heading = element("h2", "", "External measurements");
  const identity = element("div", "external-identity");
  const device = element("span", "external-device", "Assigned Emonio");
  const point = element("span", "external-point", "Measurement point");
  identity.append(device, point);
  const statusGroup = element("div", "external-status-group");
  const connection = element("span", "external-chip", "Unavailable");
  connection.dataset.externalConnection = "";
  const quality = element("span", "external-chip", "—");
  quality.dataset.externalQuality = "";
  const age = element("span", "external-age", "—");
  age.dataset.externalAge = "";
  statusGroup.append(connection, quality, age);
  header.append(heading, identity, statusGroup);

  const body = element("div", "external-body");
  const alert = element("p", "external-alert");
  alert.hidden = true;
  alert.setAttribute("role", "status");
  alert.dataset.externalAlert = "";

  const content = element("div", "external-content");
  const totalsHeading = element("div", "external-subheading",
    "Meter-reported totals · native signs preserved");
  const totals = element("div", "external-totals");
  const totalRefs = {};
  for (const spec of TOTAL_SPECS) {
    const built = valueBlock(spec);
    totalRefs[spec.key] = built;
    totals.append(built.host);
  }

  const phaseHeading = element("div", "external-subheading",
    "Meter-reported per-phase measurements");
  const tableWrap = element("div", "external-table-wrap");
  const table = element("table", "external-phases");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const corner = document.createElement("th");
  corner.scope = "col";
  corner.textContent = "Quantity";
  headRow.append(corner);
  for (const phase of PHASES) {
    const th = document.createElement("th");
    th.scope = "col";
    th.dataset.phase = phase.toLowerCase();
    th.textContent = phase;
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = document.createElement("tbody");
  const phaseRefs = {};
  for (const spec of PHASE_ROWS) {
    const tr = document.createElement("tr");
    tr.dataset.externalRow = spec.key;
    const rowHead = document.createElement("th");
    rowHead.scope = "row";
    rowHead.textContent = spec.label;
    rowHead.title = `${spec.label}${spec.unit ? ` (${spec.unit})` : ""}`;
    tr.append(rowHead);
    phaseRefs[spec.key] = {};
    for (const phase of PHASES) {
      const cell = document.createElement("td");
      cell.dataset.phase = phase.toLowerCase();
      const strong = element("strong", "electrical-value", "—");
      strong.dataset.externalField = `${phase.toLowerCase()}_${spec.key}`;
      strong.dataset.reported = "true";
      const unit = element("span", "unit", spec.unit);
      cell.append(strong, unit);
      tr.append(cell);
      phaseRefs[spec.key][phase] = {cell, strong, unit};
    }
    tbody.append(tr);
  }
  table.append(thead, tbody);
  tableWrap.append(table);

  const note = element("p", "external-note",
    "Meter-reported external values preserve meter-native signs. Phase mapping " +
    "and measurement boundary are operator-declared and not yet electrically " +
    "validated. Values are independent of SOFAR and CHINT; no combined branch " +
    "energy balance is calculated.");

  const details = element("details", "external-details");
  const summary = element("summary", "", "Details");
  details.append(summary);
  const detailsBody = element("div", "external-details-body");
  const detailRefs = {};
  for (const [sectionTitle, fields] of DETAIL_SECTIONS) {
    const section = element("section", "external-detail-section");
    section.append(element("h3", "", sectionTitle));
    const dl = element("dl", "external-detail-grid");
    for (const [key, label] of fields) {
      const dt = element("dt", "", label);
      const dd = element("dd", "", "—");
      dd.dataset.externalDetail = key;
      dl.append(dt, dd);
      detailRefs[key] = dd;
    }
    section.append(dl);
    detailsBody.append(section);
  }
  const rawHeading = element("h3", "", "Raw register evidence");
  const rawBody = element("div", "external-raw");
  const rawRefs = {};
  for (const blockName of RAW_BLOCKS) {
    const row = element("div", "external-raw-block");
    row.dataset.rawBlock = blockName;
    const head = element("div", "external-raw-head");
    const label = element("strong", "", `Block ${blockName}`);
    const meta = element("span", "external-raw-meta", "No raw block");
    head.append(label, meta);
    const code = element("code", "external-raw-words", "—");
    row.append(head, code);
    rawBody.append(row);
    rawRefs[blockName] = {row, meta, code};
  }
  detailsBody.append(rawHeading, rawBody);
  details.append(detailsBody);

  content.append(totalsHeading, totals, phaseHeading, tableWrap, note, details);
  body.append(alert, content);
  panel.append(header, body);
  return {
    panel, header, device, point, connection, quality, age, alert, content,
    totals, totalRefs, phaseRefs, detailRefs, rawRefs,
  };
}

function removePanel() {
  if (state.panel) state.panel.remove();
  state.panel = null;
  state.nodes = null;
  state.panelDeviceId = null;
}

function ensurePanel(deviceId) {
  if (state.panel && state.panel.isConnected &&
      state.panelDeviceId === deviceId) return state.panel;
  removePanel();
  const nodes = buildPanel();
  const anchor = document.querySelector(".dc-grid") ||
    document.querySelector(".internal-strip") || document.querySelector(".workstation");
  if (anchor?.parentNode && anchor.matches?.(".dc-grid")) {
    anchor.insertAdjacentElement("afterend", nodes.panel);
  } else if (anchor) {
    anchor.insertAdjacentElement("beforebegin", nodes.panel);
  } else {
    document.body.append(nodes.panel);
  }
  attachPanel(nodes.panel, PANEL_ID, {header: nodes.header});
  state.panel = nodes.panel;
  state.nodes = nodes;
  state.panelDeviceId = deviceId;
  return nodes.panel;
}

function setReportedValue(strong, unit, value, spec, {stale = false} = {}) {
  const numeric = value === null || value === undefined || value === ""
    ? null : Number(value);
  const usable = numeric !== null && Number.isFinite(numeric);
  const text = usable ? formatValue(numeric, spec.name, spec.unit) : "—";
  strong.textContent = text;
  const measurement = {
    unit: spec.unit, reported: true, external: true,
    stale, quality: stale ? "stale" : null,
  };
  const info = electricalPresentation(spec.name, usable ? numeric : null,
    measurement, {unit: spec.unit, valueText: text, stale});
  applyElectricalValue(strong, info, {dataset: true});
  strong.dataset.stale = stale ? "true" : "false";
  strong.title = `${spec.title || spec.label}${usable ? "" : " · unavailable"}` +
    `${stale ? " · stale observation (not current)" : ""}`;
  if (unit) unit.textContent = spec.unit;
}

function setDetail(key, value) {
  const node = state.nodes?.detailRefs?.[key];
  if (!node) return;
  const text = value === null || value === undefined || value === "" ? "—" : String(value);
  node.textContent = text;
}

function updateDetails(measurement, sample, offline) {
  const assigned = measurement?.assigned_device || {};
  const identity = sample?.identity || {};
  const comm = measurement?.communication || {};
  const acq = measurement?.acquisition || {};
  const derived = sample?.derived || {};
  const warnings = Array.isArray(sample?.warnings) ? sample.warnings : [];
  setDetail("device_id", assigned.id || identity.device_id || "—");
  setDetail("firmware_version", assigned.firmware_version ||
    identity.firmware_version ?
    `${assigned.firmware_version || identity.firmware_version} ` +
      "(operator-declared provenance; not device-probed)" : "—");
  setDetail("measurement_point", assigned.measurement_point ||
    identity.measurement_point ?
    `${humanMeasurementPoint(assigned.measurement_point ||
      identity.measurement_point)} (${assigned.measurement_point ||
      identity.measurement_point})` : "—");
  setDetail("phase_mapping", assigned.phase_mapping || identity.phase_mapping ?
    `${assigned.phase_mapping || identity.phase_mapping} ` +
      "(operator-declared, unvalidated)" : "—");
  setDetail("sign_convention", assigned.sign_convention ||
    identity.sign_convention ?
    `${assigned.sign_convention || identity.sign_convention} ` +
      "(meter-native signs preserved)" : "—");
  setDetail("transport", comm.transport || identity.transport || "—");
  setDetail("acquisition_owner", identity.acquisition_owner || "ari-sofar-ems-controller");
  setDetail("endpoint", assigned.address ?
    `${assigned.address}:${assigned.port} · unit ${assigned.unit_id}` : "—");

  setDetail("poll_interval_s", comm.poll_interval_s != null ?
    `${formatMaybeNumber(comm.poll_interval_s)} s` : "—");
  setDetail("timeout_s", comm.timeout_s != null ?
    `${formatMaybeNumber(comm.timeout_s)} s` : "—");
  setDetail("max_age_s", comm.max_age_s != null ?
    `${formatMaybeNumber(comm.max_age_s)} s` : "—");
  setDetail("reconnect_backoff_s", Array.isArray(comm.reconnect_backoff_s) ?
    `${comm.reconnect_backoff_s.map(value => formatMaybeNumber(value)).join(", ")} s` : "—");
  setDetail("state", measurement?.state || (offline ? "controller_unavailable" : "—"));
  setDetail("fresh", measurement ? String(Boolean(measurement.fresh)) : "—");
  setDetail("stale", measurement ? String(Boolean(measurement.stale)) : "—");
  setDetail("stale_reason", measurement?.stale_reason || (offline ? "controller_unavailable" : "—"));
  setDetail("quality", sample?.quality || "—");
  setDetail("warnings", warnings.length ? warnings.join(", ") : "None");

  for (const key of [
    "cycle_id", "cycles_total", "successful_cycles", "valid_cycles",
    "degraded_cycles", "failed_cycles", "timeouts", "transport_errors",
    "protocol_errors", "modbus_exceptions", "decode_errors", "internal_errors",
    "connections_opened", "reconnects", "consecutive_failures",
    "last_attempt_outcome",
  ]) {
    setDetail(key, acq[key] == null ? "—" : acq[key]);
  }
  setDetail("last_attempt_at", utcText(acq.last_attempt_at));
  setDetail("last_success_at", utcText(acq.last_success_at));
  setDetail("last_recovery_at", utcText(acq.last_recovery_at));
  const failure = acq.last_failure;
  setDetail("last_failure", failure && typeof failure === "object" ?
    `cycle ${failure.cycle_id ?? "—"} · block ${failure.block ?? "—"} · ` +
      `${failure.kind ?? "unknown"}${failure.exception_code != null ?
        ` (${failure.exception_code})` : ""} · ` +
      `${failure.detail || ""} · ${utcText(failure.occurred_at)}` : "None");

  setDetail("started_at", utcText(sample?.started_at));
  setDetail("completed_at", utcText(sample?.completed_at));
  setDetail("cycle_span_ms", sample?.cycle_span_ms != null ?
    `${formatMaybeNumber(sample.cycle_span_ms, 3)} ms` : "—");
  setDetail("sample_age_s", measurement?.sample_age_s != null ?
    `${formatMaybeNumber(measurement.sample_age_s, 3)} s` : "—");
  const blockTimestamps = [];
  for (const blockName of RAW_BLOCKS) {
    const block = blockName === "TOTAL" ? sample?.total :
      (sample?.phases || {})[blockName];
    if (!block) continue;
    blockTimestamps.push(
      `${blockName}: request ${utcText(block.request_started_at)} · ` +
      `acquired ${utcText(block.acquired_at)}`);
  }
  setDetail("block_timestamps", blockTimestamps.join("\n") || "—");

  setDetail("register_map", comm.register_map || identity.register_map || "—");
  setDetail("register_count", comm.register_count ?? "—");
  setDetail("word_order", comm.word_order || "—");
  setDetail("block_bases", comm.block_bases ?
    JSON.stringify(comm.block_bases) : "—");
  setDetail("fields", comm.fields ? JSON.stringify(comm.fields) : "—");

  const formatDerived = (value, spec) => value == null ||
    !Number.isFinite(Number(value)) ? "—" :
    `${formatValue(Number(value), spec.name, spec.unit)} ${spec.unit} *`;
  setDetail("sum_p", formatDerived(derived.sum_p,
    {name: "external_active_power", unit: "W"}));
  setDetail("sum_q", formatDerived(derived.sum_q,
    {name: "external_reactive_power", unit: "var"}));
  setDetail("sum_s", formatDerived(derived.sum_s,
    {name: "external_apparent_power", unit: "VA"}));
  setDetail("delta_p", formatDerived(derived.delta_p,
    {name: "external_active_power", unit: "W"}));
  setDetail("delta_q", formatDerived(derived.delta_q,
    {name: "external_reactive_power", unit: "var"}));
  setDetail("delta_s", formatDerived(derived.delta_s,
    {name: "external_apparent_power", unit: "VA"}));

  for (const blockName of RAW_BLOCKS) {
    const refs = state.nodes.rawRefs[blockName];
    if (!refs) continue;
    const block = blockName === "TOTAL" ? sample?.total :
      (sample?.phases || {})[blockName];
    const words = Array.isArray(block?.raw_words) ? block.raw_words : [];
    refs.row.dataset.rawCount = String(words.length);
    refs.meta.textContent = block ?
      `acquired ${utcText(block.acquired_at)} · ${words.length} words` :
      "No raw block";
    refs.code.textContent = words.length ?
      words.map(hexWord).join(" ") : "—";
    refs.code.title = words.length ?
      `Unsigned 16-bit registers in address order: ${words.join(", ")}` : "";
  }
  const details = state.nodes.panel.querySelector(".external-details");
  if (details) details.dataset.offline = offline ? "true" : "false";
}

function render() {
  const panel = state.panel;
  if (!panel || !state.nodes) return;
  const nodes = state.nodes;
  const measurement = state.currentMeasurement;
  const sample = measurement?.latest_sample || null;
  const offline = Boolean(state.offlineError);
  const assigned = measurement?.assigned_device || {};
  const identity = sample?.identity || {};
  const cached = state.knownHeaders.get(state.activeDeviceId) || {};
  const deviceName = assigned.id || identity.device_id || cached.device ||
    "Assigned Emonio";
  const rawPoint = assigned.measurement_point || identity.measurement_point ||
    cached.pointRaw || "";
  const pointText = humanMeasurementPoint(rawPoint);
  const rawState = offline ? "CONTROLLER_UNAVAILABLE" :
    String(measurement?.state || "UNAVAILABLE");
  const quality = sample?.quality || null;
  const warnings = Array.isArray(sample?.warnings) ? sample.warnings : [];
  const stale = Boolean(offline || measurement?.stale === true ||
    rawState === "STALE" || rawState === "OFFLINE" ||
    (measurement?.fresh === false && Boolean(sample)));

  const connectionText = offline ? "Controller unavailable" :
    (rawState === "ONLINE" ? "Online" :
      rawState === "DEGRADED" ? "Degraded" :
      rawState === "STALE" ? "Stale" :
      rawState === "OFFLINE" ? "Disconnected" :
      rawState === "STARTING" ? "Starting" :
      rawState === "STOPPED" ? "Stopped" :
      rawState === "DISABLED" ? "Disabled" : humanState(rawState));
  const connectionState = offline ? "error" :
    rawState === "ONLINE" ? "ok" :
    rawState === "DEGRADED" || rawState === "STALE" ? "warning" :
    rawState === "OFFLINE" || rawState === "STOPPED" ? "error" : "neutral";
  const qualityText = sample ? (quality || "Unknown") : "No sample";
  const qualityState = !sample ? "neutral" :
    quality === "VALID" ? "ok" : quality === "DEGRADED" ? "warning" : "neutral";

  let baseAge = null;
  if (measurement && Number.isFinite(Number(measurement.sample_age_s))) {
    baseAge = Number(measurement.sample_age_s);
  } else if (sample?.completed_at) {
    const parsed = Date.parse(sample.completed_at);
    if (Number.isFinite(parsed)) baseAge = Math.max(0, (Date.now() - parsed) / 1000);
  }
  const age = baseAge === null ? null :
    baseAge + (state.lastResponseAt ?
      Math.max(0, (Date.now() - state.lastResponseAt) / 1000) : 0);

  nodes.device.textContent = deviceName;
  nodes.device.title = `Assigned Emonio device: ${deviceName}`;
  nodes.point.textContent = pointText;
  nodes.point.title = `Measurement point: ${rawPoint || "unknown"} (operator-declared; unvalidated)`;
  nodes.connection.textContent = connectionText;
  nodes.connection.dataset.state = connectionState;
  nodes.quality.textContent = qualityText;
  nodes.quality.dataset.state = qualityState;
  nodes.age.textContent = formatAge(age);
  nodes.age.title = sample?.completed_at ?
    `Latest completed measurement: ${utcText(sample.completed_at)}` :
    "No completed measurement timestamp";
  panel.dataset.stale = stale ? "true" : "false";
  panel.dataset.state = rawState;

  let alertText = "";
  let alertSeverity = "warning";
  if (offline) {
    alertSeverity = "error";
    alertText = sample ?
      `Controller unavailable — showing the last observation from ` +
        `${utcText(sample.completed_at)} as stale, not as a current reading.` :
      "Controller unavailable — no external measurement observation available.";
  } else if (rawState === "OFFLINE") {
    alertSeverity = "error";
    alertText = sample ?
      `Emonio measurement disconnected — showing the last observation from ` +
        `${utcText(sample.completed_at)} as stale, not as a current reading.` :
      "Emonio measurement disconnected — no observation available.";
  } else if (rawState === "STALE") {
    alertText = sample ?
      `Measurement stale (${measurement?.stale_reason || "age exceeded"}) — ` +
        `showing the last observation from ${utcText(sample.completed_at)} as stale.` :
      "Measurement stale — no observation available.";
  } else if (rawState === "STARTING" && !sample) {
    alertText = "Waiting for the first Emonio measurement…";
  } else if (quality === "DEGRADED" || warnings.length) {
    alertText = `Measurement quality DEGRADED${warnings.length ?
      ` — warnings: ${warnings.join(", ")}` : ""}`;
  } else if (!sample && measurement) {
    alertText = "No measurement sample available yet.";
  }
  nodes.alert.hidden = !alertText;
  nodes.alert.textContent = alertText;
  nodes.alert.dataset.severity = alertSeverity;
  nodes.content.hidden = !sample;

  if (sample) {
    const total = sample.total || {};
    const phases = sample.phases || {};
    for (const spec of TOTAL_SPECS) {
      const refs = nodes.totalRefs[spec.key];
      setReportedValue(refs.strong, refs.unit, total[spec.key], spec, {stale});
      refs.host.dataset.stale = stale ? "true" : "false";
    }
    for (const spec of PHASE_ROWS) {
      for (const phase of PHASES) {
        const refs = nodes.phaseRefs[spec.key][phase];
        const block = phases[phase] || {};
        setReportedValue(refs.strong, refs.unit, block[spec.key], spec, {stale});
        refs.cell.dataset.stale = stale ? "true" : "false";
      }
    }
  }
  updateDetails(measurement, sample, offline);

  const summaryParts = [connectionText];
  if (sample) {
    const total = sample.total || {};
    const pSpec = TOTAL_SPECS[0], qSpec = TOTAL_SPECS[1];
    summaryParts.push(`P ${displayValue(total.p, pSpec)} W`);
    summaryParts.push(`Q ${displayValue(total.q, qSpec)} var`);
    summaryParts.push(qualityText);
  } else {
    summaryParts.push(qualityText);
  }
  summaryParts.push(formatAge(age));
  setPanelSummary(PANEL_ID, summaryParts.join(" · "));
}

function handleUnavailable(deviceId, error) {
  state.needsDiscovery = false;
  state.offlineError = {
    category: error?.category || "controller_unavailable",
    message: String(error?.message || "External measurement unavailable").slice(0, 200),
  };
  const known = state.knownConfigured.get(deviceId) === true;
  if (!known) {
    state.currentResponse = null;
    state.currentMeasurement = null;
    state.lastResponseAt = 0;
    removePanel();
    return;
  }
  if (pageHidden()) return;
  ensurePanel(deviceId);
  render();
}

function acceptPayload(deviceId, token, payload) {
  if (deviceId !== state.activeDeviceId || token !== state.token) return;
  const measurement = payload?.measurement;
  if (payload?.online === true && measurement) {
    if (measurement.contract !== CONTRACT) {
      handleUnavailable(deviceId, {
        category: "invalid_response",
        message: "Unexpected external measurement contract",
      });
      return;
    }
    const configured = measurement.configured === true &&
      measurement.enabled === true;
    if (!configured) {
      state.knownConfigured.set(deviceId, false);
      state.needsDiscovery = false;
      state.offlineError = null;
      state.currentResponse = null;
      state.currentMeasurement = null;
      state.lastResponseAt = 0;
      removePanel();
      return;
    }
    state.knownConfigured.set(deviceId, true);
    state.needsDiscovery = false;
    state.offlineError = null;
    state.currentResponse = payload;
    state.currentMeasurement = measurement;
    state.lastResponseAt = Date.now();
    const assigned = measurement.assigned_device || {};
    if (assigned.id || assigned.measurement_point) {
      state.knownHeaders.set(deviceId, {
        device: assigned.id || "",
        pointRaw: assigned.measurement_point || "",
      });
    }
    if (pageHidden()) return;
    ensurePanel(deviceId);
    render();
    return;
  }
  if (payload?.online === true && !measurement) {
    // Explicitly unconfigured/disabled controller response or no payload.
    state.knownConfigured.set(deviceId, false);
    state.needsDiscovery = false;
    state.offlineError = null;
    state.currentResponse = null;
    state.currentMeasurement = null;
    state.lastResponseAt = 0;
    removePanel();
    return;
  }
  const notConfigured = payload?.not_supported === true ||
    (payload?.online !== true && payload?.configured === false);
  if (notConfigured && state.knownConfigured.get(deviceId) !== true) {
    state.knownConfigured.set(deviceId, false);
    state.needsDiscovery = false;
    state.offlineError = null;
    state.currentResponse = null;
    state.currentMeasurement = null;
    state.lastResponseAt = 0;
    removePanel();
    return;
  }
  handleUnavailable(deviceId, payload?.error || {
    category: payload?.service_status || "controller_unavailable",
    message: "External measurement unavailable",
  });
}

async function fetchExternalMeasurement(signal) {
  const deviceId = state.activeDeviceId;
  const token = state.token;
  if (!deviceId) return false;
  let payload;
  try {
    payload = await emsControllerEmonioMeasurement(signal, deviceId);
  } catch (error) {
    if (error?.name === "AbortError") return false;
    if (deviceId !== state.activeDeviceId || token !== state.token) return false;
    handleUnavailable(deviceId, {
      category: "controller_unavailable",
      message: String(error?.message || "External measurement request failed")
        .slice(0, 200),
    });
    return false;
  }
  if (deviceId !== state.activeDeviceId || token !== state.token) return false;
  acceptPayload(deviceId, token, payload);
  return true;
}

function activateDevice(deviceId) {
  const id = deviceId ? String(deviceId) : null;
  state.activeDeviceId = id;
  state.token += 1;
  state.scheduler?.abort();
  state.currentResponse = null;
  state.currentMeasurement = null;
  state.offlineError = null;
  state.lastResponseAt = 0;
  state.needsDiscovery = Boolean(id);
  removePanel();
  if (!id) return;
  if (!pageHidden() && !isFocusMode()) {
    state.scheduler?.trigger({force: true}).catch(() => {});
  }
}

function shouldRun() {
  if (!state.activeDeviceId || pageHidden() || isFocusMode()) return false;
  if (state.needsDiscovery) return true;
  return Boolean(state.panel && state.panel.isConnected &&
    !isPanelContentHidden(PANEL_ID));
}

export function setupExternalMeasurements() {
  if (state.setup) return;
  state.setup = true;
  state.scheduler = createRefreshScheduler({
    intervalMs: 2000,
    minIntervalMs: 1200,
    shouldRun,
    refresh: ({signal}) => fetchExternalMeasurement(signal),
  });
  state.scheduler.start();
  window.addEventListener("ari:selected-device", event => {
    activateDevice(event?.detail?.deviceId);
  });
  onPanelExpanded(PANEL_ID, () => {
    if (!state.activeDeviceId) return;
    if (state.currentMeasurement) render();
    state.scheduler?.trigger({force: true}).catch(() => {});
  });
  onFocusChange(({panel}) => {
    if (!panel && state.activeDeviceId)
      state.scheduler?.trigger({force: true}).catch(() => {});
  });
}
