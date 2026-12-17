// Persistent, read-only Energy Management research workspace (shadow only).
// Mounted once per open; periodic refreshes update existing elements instead of
// replacing the workspace. No physical control buttons, sliders or write API.
import {emsStatus, emsLatest, emsHistory, emsComparison, controlReadiness,
  interactiveControlState, interactiveControlSession, interactiveControlPropose,
  interactiveControlReview, interactiveControlApply, interactiveControlRestore,
  interactiveControlEnd, interactiveControlResearchEnvelope, registry} from "./api.js";
import {formatValue} from "./formatting.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REFRESH_LATEST_MS = 1000;
const REFRESH_STATUS_MS = 4000;
const REFRESH_HISTORY_MS = 5000;
const REFRESH_COMPARISON_MS = 20000;
const REFRESH_READINESS_MS = 5000;
const REFRESH_CONTROL_MS = 1500;

const CONTROL_LIVE_FIELDS = [
  ["pcc_l1_active_power_w", "PCC L1", "W"],
  ["pcc_l2_active_power_w", "PCC L2", "W"],
  ["pcc_l3_active_power_w", "PCC L3", "W"],
  ["pcc_total_w", "PCC total", "W"],
  ["inverter_l1_active_power_w", "Inverter L1", "W"],
  ["inverter_l2_active_power_w", "Inverter L2", "W"],
  ["inverter_l3_active_power_w", "Inverter L3", "W"],
  ["inverter_active_power_total_w", "Inverter total", "W"],
  ["battery_voltage_v", "Battery voltage", "V"],
  ["battery_current_a", "Battery current", "A"],
  ["battery_power_w", "Battery active power", "W"],
  ["pv_power_w", "PV active power", "W"],
  ["load_power_w", "Reported system load power", "W"],
  ["load_active_power_total_w", "AC LOAD/EPS active power total", "W"],
  ["load_l1_active_power_w", "AC LOAD/EPS active power L1", "W"],
  ["load_l2_active_power_w", "AC LOAD/EPS active power L2", "W"],
  ["load_l3_active_power_w", "AC LOAD/EPS active power L3", "W"],
  ["dc_bus_voltage_v", "Internal DC bus voltage", "V"],
  ["pcc_opposing_power_w", "Opposing phase power", "W"],
  ["pcc_negative_phase_power_w", "Total negative phase power", "W"],
  ["inverter_operating_state", "Operating state", "code"],
  ["energy_management_mode", "Actual energy storage mode", "mode"],
];

const STRATEGY_LABELS = Object.freeze({
  observe_autonomous: "Autonomous reference",
  zero_pcc: "Zero PCC",
  charge_only: "Charge only",
  fixed_battery_power: "Fixed battery power",
  phase_aware_research: "Phase-aware analysis",
});
const STRATEGY_ORDER = Object.freeze(Object.keys(STRATEGY_LABELS));
const VALIDITY_LABELS = Object.freeze({
  valid: "Valid",
  valid_with_limitations: "Limited validity",
  analysis_only: "Analysis only",
  unavailable: "Unavailable",
  invalid: "Invalid",
  degraded: "Limited (degraded)",
  not_applicable: "Not applicable",
});
const CONSTRAINT_LABELS = Object.freeze({
  accepted: "Accepted",
  constraint_adjusted: "Adjusted",
  rejected: "Rejected",
  analysis_only: "Analysis only",
  not_applicable: "Not applicable",
});
const SIMULATION_LABELS = Object.freeze({
  accepted: "Simulated accepted",
  rejected: "Simulated rejected",
  timeout: "Simulated timeout",
  readback_mismatch: "Simulated readback mismatch",
  control_authority_lost: "Simulated authority lost",
  fallback_transition: "Simulated fallback",
  not_applicable: "—",
});
const COMPARISON_STATUS_LABELS = Object.freeze({
  compared_descriptive_only_not_causal: "Descriptive only (not causal)",
  not_comparable_missing_measurement: "Not comparable — missing measurement",
  not_comparable_no_overlapping_frames: "Not comparable — no overlap",
});
const LIMITATION_LABELS = Object.freeze({
  bms_battery_limits_missing_not_invented: "BMS power limits missing (not invented)",
  bms_battery_limits_missing_proposed_research_bounds_only:
    "BMS limits missing — research bounds only",
  zero_aggregate_pcc_does_not_imply_zero_phase_power:
    "Zero aggregate PCC does not imply zero power on each phase",
  passive_control_effect_not_physically_validated:
    "Passive control effect not physically validated",
  charge_only_interval_does_not_guarantee_actual_charging:
    "Charging interval does not guarantee actual charging",
  grid_import_pv_availability_inverter_and_bms_constraints_remain:
    "Grid/PV/inverter/BMS constraints remain",
  equal_bounds_fixed_power_unverified_research_hypothesis:
    "Equal battery bounds are an unverified research hypothesis",
  does_not_guarantee_fixed_physical_battery_power:
    "Does not guarantee fixed physical battery power",
  battery_bms_grid_and_inverter_limits_may_change_actual_power:
    "BMS/grid/inverter limits may change actual power",
  phase_cancellation_is_descriptive_not_efficiency_or_generation:
    "Cancellation is descriptive, not efficiency or generation",
  pcc_phase_boundary_not_inverter_terminal_power:
    "PCC phase boundary is not inverter terminal power",
  no_independent_per_phase_inverter_command_available:
    "No independent per-phase inverter command",
  aggregate_target_only_no_per_phase_commands:
    "Aggregate target only; no per-phase commands",
  missing_battery_limits: "Battery power limits missing",
  unsupported_measurement: "Unsupported register/mask value",
  stale_measurement: "Stale measurement",
  active_fault_or_warning: "Active fault/warning indicator",
  operating_state_missing: "Operating state missing",
  fault_indicators_missing_or_stale: "Fault/warning evidence missing or stale",
});

const READINESS_STATUS_LABELS = Object.freeze({
  READY: "Ready (technical checks)",
  NOT_READY: "Not ready",
  UNKNOWN: "Unknown",
  STALE: "Stale",
  UNSUPPORTED: "Unsupported",
  BLOCKED_BY_CONFIGURATION: "Blocked by configuration",
  BLOCKED_BY_FAULT: "Blocked by fault",
  BLOCKED_BY_BMS: "Blocked by BMS",
  BLOCKED_BY_OWNERSHIP: "Blocked by ownership",
  BLOCKED_BY_AUTHORIZATION: "Blocked by authorization",
});
const FAULT_STATUS_LABELS = Object.freeze({
  confirmed_fault_free: "Confirmed fault-free (complete fresh coverage)",
  confirmed_fault: "Confirmed fault",
  unknown_fault_status: "Unknown fault status",
  stale_fault_information: "Stale fault information",
  unsupported_fault_information: "Unsupported fault information",
});
const BMS_ALARM_LABELS = Object.freeze({
  confirmed_clear: "Confirmed clear",
  confirmed_fault: "Confirmed BMS protection/fault",
  unknown: "Unknown / unresolved",
  stale: "Stale",
  unsupported: "Unsupported",
  invalid: "Invalid",
});
const READINESS_FIELDS = [
  ["overall_status", "Overall control readiness"],
  ["selected_inverter", "Selected inverter"],
  ["control_authority", "Control authority"],
  ["operating_mode", "Operating mode"],
  ["operating_state", "Operating state"],
  ["bms_charge_permission", "BMS charging permission"],
  ["bms_discharge_permission", "BMS discharging permission"],
  ["bms_communication_status", "BMS communication status"],
  ["configured_battery_limits", "Configured battery current limits"],
  ["pack_current_limits", "Pack current limits"],
  ["dynamic_charge_limit", "Dynamic charge limit"],
  ["dynamic_discharge_limit", "Dynamic discharge limit"],
  ["fault_status", "Fault status"],
  ["bms_alarm_status", "BMS alarm/protection status"],
  ["measurement_freshness", "Measurement freshness"],
  ["communication_ownership", "Communication ownership"],
  ["register_capabilities", "Verified register capabilities"],
  ["watchdog", "Watchdog verification"],
  ["watchdog_configuration", "Watchdog configuration"],
  ["restoration_plan", "Restoration-plan status"],
  ["write_authorization", "Operator write authorization"],
];

const STATUS_FIELDS = [
  ["selected_device", "Selected inverter"],
  ["sofor_mode", "Current SOFAR operating mode"],
  ["storage_mode", "Energy storage mode"],
  ["ems_mode", "EMS execution mode"],
  ["measurement_validity", "Measurement validity"],
  ["active_strategies", "Active strategies"],
  ["decision_interval", "Decision interval"],
  ["last_decision", "Last decision (UTC)"],
];

const CONDITION_GROUPS = [
  {
    title: "PCC active power · actual, normalized (+ import / − export)",
    fields: [
      ["pcc_l1_active_power_w", "PCC L1", "pcc", "W", true],
      ["pcc_l2_active_power_w", "PCC L2", "pcc", "W", true],
      ["pcc_l3_active_power_w", "PCC L3", "pcc", "W", true],
      ["pcc_total_w", "Aggregate PCC", "pcc", "W", true],
      ["pcc_positive_phase_power_w", "Positive phase power", "positive_phase", "W", false],
      ["pcc_negative_phase_power_w", "Negative phase power", "negative_phase", "W", false],
      ["pcc_opposing_power_w", "Opposing phase power", "opposing", "W", false],
      ["pcc_phase_spread_w", "Phase spread", "spread", "W", false],
      ["phase_cancellation", "Phase cancellation", "phase_cancellation", "", false],
    ],
  },
  {
    title: "Inverter AC terminals · actual measurements",
    fields: [
      ["inverter_l1_active_power_w", "Inverter L1", "pcc", "W", true],
      ["inverter_l2_active_power_w", "Inverter L2", "pcc", "W", true],
      ["inverter_l3_active_power_w", "Inverter L3", "pcc", "W", true],
      ["inverter_active_power_total_w", "Inverter total", "pcc", "W", true],
    ],
  },
  {
    title: "Storage, PV and DC · actual measurements",
    fields: [
      ["battery_power_w", "Battery power", "battery_power", "W", true],
      ["pv_power_w", "PV power", "pv_power", "W", false],
      ["dc_bus_voltage_v", "DC bus voltage", "voltage", "V", false],
      ["battery_soc_pct", "Battery SOC", "soc", "%", false],
      ["battery_temperature_c", "Battery temperature", "temperature", "°C", false],
    ],
  },
  {
    title: "AC LOAD/EPS active power · signed (+ consumption / − feedback)",
    fields: [
      ["load_active_power_total_w", "AC LOAD total", "pcc", "W", true],
      ["load_l1_active_power_w", "AC LOAD L1", "pcc", "W", true],
      ["load_l2_active_power_w", "AC LOAD L2", "pcc", "W", true],
      ["load_l3_active_power_w", "AC LOAD L3", "pcc", "W", true],
    ],
  },
];

const COMPARISON_METRICS = [
  "pcc_total_w", "pcc_l1_active_power_w", "pcc_l2_active_power_w",
  "pcc_l3_active_power_w", "pcc_positive_phase_power_w",
  "pcc_negative_phase_power_w", "pcc_opposing_power_w", "pcc_phase_spread_w",
  "phase_cancellation", "inverter_active_power_total_w",
  "inverter_l1_active_power_w", "inverter_l2_active_power_w",
  "inverter_l3_active_power_w", "battery_power_w", "battery_charge_power_w",
  "battery_discharge_power_w", "pv_power_w", "battery_soc_pct",
  "battery_temperature_c", "dc_bus_voltage_v",
  "load_power_w", "load_active_power_total_w", "load_l1_active_power_w",
  "load_l2_active_power_w", "load_l3_active_power_w",
];
const METRIC_LABELS = Object.freeze({
  pcc_total_w: "PCC total",
  pcc_l1_active_power_w: "PCC L1",
  pcc_l2_active_power_w: "PCC L2",
  pcc_l3_active_power_w: "PCC L3",
  pcc_positive_phase_power_w: "Positive phase power",
  pcc_negative_phase_power_w: "Negative phase power",
  pcc_opposing_power_w: "Opposing phase power",
  pcc_phase_spread_w: "Phase spread",
  phase_cancellation: "Phase cancellation",
  inverter_active_power_total_w: "Inverter total",
  inverter_l1_active_power_w: "Inverter L1",
  inverter_l2_active_power_w: "Inverter L2",
  inverter_l3_active_power_w: "Inverter L3",
  battery_power_w: "Battery power",
  battery_charge_power_w: "Battery charging",
  battery_discharge_power_w: "Battery discharging",
  pv_power_w: "PV power",
  load_power_w: "Reported system load power",
  load_active_power_total_w: "AC LOAD total",
  load_l1_active_power_w: "AC LOAD L1",
  load_l2_active_power_w: "AC LOAD L2",
  load_l3_active_power_w: "AC LOAD L3",
  battery_soc_pct: "Battery SOC",
  battery_temperature_c: "Battery temperature",
  dc_bus_voltage_v: "DC bus voltage",
});
const METRIC_UNITS = Object.freeze({
  phase_cancellation: "",
  battery_soc_pct: "%",
  battery_temperature_c: "°C",
  dc_bus_voltage_v: "V",
});

const state = {
  host: null,
  mounted: false,
  active: false,
  deviceId: null,
  deviceName: null,
  generation: 0,
  status: null,
  statusError: false,
  latest: null,
  latestDeviceId: null,
  latestUpdatedAt: null,
  latestError: false,
  historyPoints: [],
  historyDeviceId: null,
  historyLastFrameId: null,
  historyUpdatedAt: null,
  historySyncedAt: null,
  historyError: false,
  historyLimitReached: false,
  historyPending: null,
  historyMetric: "pcc",
  historyRangeSeconds: 900,
  historyStrategy: "zero_pcc",
  comparison: null,
  comparisonDeviceId: null,
  comparisonError: false,
  comparisonUpdatedAt: null,
  readiness: null,
  readinessDeviceId: null,
  readinessUpdatedAt: null,
  readinessError: false,
  control: null,
  controlDeviceId: null,
  controlUpdatedAt: null,
  controlError: false,
  controlBusy: false,
  controlMessage: "",
  controlReview: null,
  controlRestore: null,
  controlRows: new Map(),
  controlLiveRows: new Map(),
  controlAcRows: new Map(),
  manualBupDraft: null,
  manualModeDraft: null,
  manualCriteriaDirty: false,
  updatingControlInputs: false,
  devices: null,
  historyLoading: false,
  chartZoom: null,
  chartCursorTime: null,
  chartSignature: null,
  chartGeometry: null,
  chartNodes: null,
  chartMarkerCount: 0,
  chartDecimated: false,
  timers: {latest: null, status: null, history: null, comparison: null, readiness: null, control: null},
  inFlight: {latest: false, status: false, history: false, comparison: false, readiness: false, control: false},
  controllers: {latest: null, status: null, history: null, comparison: null, readiness: null, control: null},
  elements: {},
  legendKey: null,
  strategyRows: new Map(),
  comparisonRows: new Map(),
};

function el(tag, attrs = {}, text = null) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.className = value;
    else if (key === "title") node.title = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value);
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.setAttribute("class", value);
    else node.setAttribute(key, String(value));
  }
  return node;
}

function chartPointer(event) {
  const svg = state.elements.chartSvg;
  if (!svg) return null;
  const matrix = svg.getScreenCTM();
  if (!matrix) return null;
  const point = svg.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  const transformed = point.matrixTransform(matrix.inverse());
  return {x: transformed.x, y: transformed.y};
}

function sameText(node, text) {
  const value = String(text ?? "");
  if (node.textContent !== value) node.textContent = value;
}

function display(value, name = "", unit = "", signed = true) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `${formatValue(value, name, unit, signed)}${unit ? ` ${unit}` : ""}`;
}

function humanStrategy(strategyId) {
  return STRATEGY_LABELS[strategyId] || strategyId || "Unknown strategy";
}

function humanValidity(value) {
  return VALIDITY_LABELS[value] || (value ? String(value).replaceAll("_", " ") : "—");
}

function humanConstraint(value) {
  return CONSTRAINT_LABELS[value] || (value ? String(value).replaceAll("_", " ") : "—");
}

function humanSimulation(value) {
  return SIMULATION_LABELS[value] || (value ? String(value).replaceAll("_", " ") : "—");
}

function humanLimitation(value) {
  if (LIMITATION_LABELS[value]) return LIMITATION_LABELS[value];
  const text = String(value || "").replaceAll("_", " ");
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}

function feasibilityDetail(value) {
  if (!value) return "";
  if (value === "within_research_limits") return "Within configured research limits";
  if (value === "not_applicable_no_control_target") return "Not applicable: no control target";
  if (value === "unknown" || value === "unknown_feasibility")
    return "Feasibility unknown";
  if (value.startsWith("unknown_")) {
    const parts = value.slice("unknown_".length).split("_and_").map(part => ({
      bms_battery_limits_missing: "BMS power limits missing",
      fault_indicators_unavailable: "fault indicators unavailable",
      operating_state_missing: "operating state missing",
      battery_soc_missing: "SOC missing",
      battery_temperature_missing: "battery temperature missing",
      bms_battery_limits_invalid: "BMS limits invalid",
      feasibility: "feasibility unavailable",
    }[part] || part.replaceAll("_", " ")));
    return `Feasibility unknown — ${parts.join("; ")}`;
  }
  if (value.startsWith("rejected_")) {
    return `Rejected — ${value.slice("rejected_".length).replaceAll("_", " ")}`;
  }
  if (value === "invalid_input_frame") return "Invalid input frame";
  return value.replaceAll("_", " ");
}

function humanFeasibility(value) {
  if (!value) return "—";
  if (value === "within_research_limits") return "Within research limits";
  if (value === "not_applicable_no_control_target") return "Not applicable";
  if (value === "invalid_input_frame") return "Invalid input frame";
  if (value.startsWith("unknown_") || value === "unknown" ||
      value === "unknown_feasibility") return "Feasibility unknown";
  if (value.startsWith("rejected_")) return "Rejected";
  return feasibilityDetail(value);
}

function humanComparisonStatus(value) {
  return COMPARISON_STATUS_LABELS[value] ||
    (value ? String(value).replaceAll("_", " ") : "—");
}

function formatTimestamp(value, {concise = true} = {}) {
  if (!value) return "—";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  const date = new Date(parsed);
  if (!concise) return date.toISOString();
  return `${date.toISOString().slice(0, 10)} ${date.toISOString().slice(11, 19)} UTC`;
}

function timestampTitle(value) {
  if (!value) return "";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  const date = new Date(parsed);
  const local = date.toLocaleString(undefined, {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
    fractionalSecondDigits: 3, hour12: false,
  });
  return `UTC ${date.toISOString()} · Local ${local}`;
}

function localTimestamp(value) {
  if (!value) return "—";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  const date = new Date(parsed);
  return date.toLocaleString(undefined, {
    month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hour12: false,
  });
}

function setField(node, value, {unavailable = false, title = ""} = {}) {
  if (!node) return;
  sameText(node, value);
  node.classList.toggle("unavailable", Boolean(unavailable));
  if (title && node.title !== title) node.title = title;
}

function metricBadge(value, kind, title = "") {
  return el("span", {className: "ems-badge", dataset: {kind: kind || value || "unknown"},
    title: title || value || ""}, value || "—");
}

function updateBadge(node, value, kind, title = "") {
  sameText(node, value || "—");
  const nextKind = kind || value || "unknown";
  if (node.dataset.kind !== nextKind) node.dataset.kind = nextKind;
  const nextTitle = title || value || "";
  if (node.title !== nextTitle) node.title = nextTitle;
}

function targetValue(decision, key) {
  const proposed = decision.proposed?.[key];
  const adjusted = decision.adjusted?.[key];
  if (adjusted !== null && adjusted !== undefined && adjusted !== proposed &&
      decision.constraint_status !== "rejected") {
    return `${proposed ?? "—"} → ${adjusted}`;
  }
  if (decision.constraint_status === "rejected") return proposed ?? "—";
  return proposed ?? adjusted ?? "—";
}

function metricList(fields) {
  const dl = el("dl", {className: "ems-grid"});
  const map = new Map();
  for (const [key, label] of fields) {
    const row = el("div", {className: "ems-metric"});
    row.append(el("dt", {}, label));
    const dd = el("dd", {className: "unavailable"}, "—");
    dd.dataset.emsField = key;
    row.append(dd);
    dl.append(row);
    map.set(key, dd);
  }
  return {dl, map};
}

function buildSection(name, heading) {
  const section = el("section", {className: "ems-section", dataset: {emsSection: name}});
  section.append(el("h3", {}, heading));
  return section;
}

function mountSkeleton() {
  const host = state.host;
  if (!host) return;
  host.replaceChildren();
  const authority = el("div", {className: "ems-authority"});
  authority.append(el("span", {}, "Shadow mode — no physical control"));
  const authorityNote = el("span", {id: "ems-authority-note"}, "Read-only research workspace");
  authority.append(authorityNote);
  host.append(authority);

  const statusSection = buildSection("status", "Research status");
  const latestState = el("p", {className: "ems-note", id: "ems-latest-state"},
    "Loading research status…");
  const statusList = metricList(STATUS_FIELDS);
  statusSection.append(statusList.dl, latestState);

  const conditionsSection = buildSection("conditions", "Electrical operating conditions");
  const conditionFields = new Map();
  for (const group of CONDITION_GROUPS) {
    conditionsSection.append(el("div", {className: "ems-subhead"}, group.title));
    const list = metricList(group.fields.map(([key, label]) => [key, label]));
    conditionFields.set(group.title, list.map);
    conditionsSection.append(list.dl);
  }
  const conditionsNote = el("p", {className: "ems-note"},
    "Normalized signs: PCC + import / − export; battery + charge / − discharge. " +
    "PCC phase powers are not inverter terminal powers; cancellation is descriptive " +
    "and never proves efficiency or generation.");

  const strategySection = buildSection("strategy", "Strategy comparison · hypothetical shadow targets");
  const strategyTable = el("table", {className: "ems-table", id: "ems-strategy-table"});
  const thead = el("thead");
  const headRow = el("tr");
  for (const title of ["Strategy", "Gdes (W)", "Blo (W)", "Bup (W)", "Validity",
                       "Constraint", "Feasibility", "Simulation"]) {
    headRow.append(el("th", {
      className: ["Gdes (W)", "Blo (W)", "Bup (W)"].includes(title) ? "numeric" : "",
    }, title));
  }
  thead.append(headRow);
  const tbody = el("tbody", {id: "ems-strategy-body"});
  strategyTable.append(thead, tbody);
  const strategyDetails = el("details", {className: "ems-strategy-details", id: "ems-strategy-details"});
  strategyDetails.append(el("summary", {}, "Decision reasons and limitations"));
  const strategyDetailsBody = el("div", {id: "ems-strategy-details-body"});
  strategyDetails.append(strategyDetailsBody);
  strategySection.append(
    strategyTable,
    el("p", {className: "ems-note"},
      "Targets are hypothetical and never transmitted. Simulation acceptance is " +
      "synthetic only and not proof of physical inverter acceptance or feasibility."),
    strategyDetails,
  );

  const historySection = buildSection("history", "Historical analysis · stored research frames");
  const historyState = el("p", {className: "ems-note", id: "ems-history-state"}, "Loading historical frames…");
  const historyControls = el("div", {className: "ems-controls"});
  const metricLabel = el("label", {}, "Trend view ");
  const metricSelect = el("select", {id: "ems-history-metric"});
  for (const [value, label] of [
    ["pcc", "PCC phases + aggregate"],
    ["battery", "Battery actual + proposed bounds/Gdes"],
    ["gdes", "Proposed Gdes"],
    ["cancellation", "Phase cancellation"],
    ["dcbus", "DC bus voltage"],
  ]) metricSelect.append(el("option", {value}, label));
  metricLabel.append(metricSelect);
  const rangeLabel = el("label", {}, "Range ");
  const rangeSelect = el("select", {id: "ems-history-range"});
  for (const [value, label] of [["300", "5 min"], ["900", "15 min"],
                                ["3600", "60 min"], ["21600", "6 h"]]) {
    rangeSelect.append(el("option", {value}, label));
  }
  rangeLabel.append(rangeSelect);
  const strategyLabel = el("label", {}, "Hypothetical strategy ");
  const strategySelect = el("select", {id: "ems-history-strategy"});
  for (const value of STRATEGY_ORDER) {
    strategySelect.append(el("option", {value}, humanStrategy(value)));
  }
  strategyLabel.append(strategySelect);
  historyControls.append(metricLabel, rangeLabel, strategyLabel);
  const chartWrap = el("div", {className: "ems-chart-wrap"});
  const svg = svgEl("svg", {className: "ems-chart", id: "ems-history-plot",
    viewBox: "0 0 900 230", role: "img", "aria-label": "EMS research history chart"});
  const chartData = svgEl("g", {id: "ems-chart-data"});
  const chartCursor = svgEl("g", {id: "ems-chart-cursor"});
  svg.append(chartData, chartCursor);
  chartWrap.append(svg);
  const legend = el("div", {className: "ems-legend", id: "ems-history-legend"});
  chartWrap.append(legend);
  const historyEmpty = el("p", {className: "ems-empty", id: "ems-history-empty"}, "");
  const chartHint = el("p", {className: "ems-note ems-chart-hint"},
    "Exact stored points and gaps; no interpolation. Scroll to zoom, double-click to reset. " +
    "Zoom and cursor survive background refreshes.");
  historySection.append(historyState, historyControls, chartWrap, chartHint, historyEmpty);

  const comparisonSection = buildSection("comparison", "ARI versus Labor · descriptive comparison");
  const comparisonSummary = el("div", {className: "ems-controls", id: "ems-comparison-summary"});
  const comparisonSummaryA = el("span", {}, "Device A: —");
  const comparisonSummaryB = el("span", {}, "Device B: —");
  const comparisonSummaryOverlap = el("span", {}, "Overlap: —");
  comparisonSummary.append(comparisonSummaryA, comparisonSummaryB, comparisonSummaryOverlap);
  const comparisonState = el("p", {className: "ems-note", id: "ems-comparison-state"}, "Loading comparison…");
  const comparisonTable = el("table", {className: "ems-table", id: "ems-comparison-table"});
  const compHead = el("tr");
  for (const title of ["Metric", "Device A mean", "Device B mean",
                       "Difference A − B", "Comparison status"]) {
    compHead.append(el("th", {}, title));
  }
  const compTbody = el("tbody", {id: "ems-comparison-body"});
  comparisonTable.append(compHead, compTbody);
  const comparisonNotes = el("p", {className: "ems-note", id: "ems-comparison-notes"},
    "Consistent normalized signs/units; comparisons are descriptive only, not causal.");
  comparisonSection.append(comparisonSummary, comparisonState, comparisonTable, comparisonNotes);

  const readinessSection = buildSection("readiness", "Control readiness · read-only");
  const readinessBanner = el("div", {className: "ems-readiness-banner",
    id: "ems-readiness-banner"}, "Physical control locked");
  const readinessList = metricList(READINESS_FIELDS);
  const readinessState = el("p", {className: "ems-note", id: "ems-readiness-state"},
    "Loading read-only control readiness…");
  const readinessBlockers = el("div", {className: "ems-readiness-blockers",
    id: "ems-readiness-blockers"}, "");
  const readinessDetails = el("details", {className: "ems-readiness-details",
    id: "ems-readiness-details"});
  readinessDetails.append(el("summary", {}, "Register readback, provenance and unresolved details"));
  const readinessDetailsBody = el("pre", {className: "ems-readiness-details-body",
    id: "ems-readiness-details-body"}, "No readiness evidence available.");
  readinessDetails.append(readinessDetailsBody);
  readinessSection.append(readinessBanner, readinessList.dl, readinessState,
    readinessBlockers, readinessDetails);

  const manualSection = buildSection("manual-research",
    "Manual Research Control · ARI only · authorized session");
  const manualMessage = el("p", {className: "ems-control-message",
    id: "manual-research-message", role: "status", "aria-live": "polite"}, "");
  const manualStatus = el("p", {className: "ems-note", id: "manual-research-status"},
    "Loading manual research control status…");
  const manualAuthorization = el("div", {className: "ems-note",
    id: "manual-authorization"}, "—");
  const manualBudget = el("div", {className: "ems-note", id: "manual-budget"}, "—");
  const manualAcquisition = el("div", {className: "ems-note",
    id: "manual-acquisition-status"}, "—");
  const manualSessionButtons = el("div", {className: "ems-control-buttons",
    id: "manual-session-buttons"});
  const manualSessionStart = el("button", {type: "button", id: "manual-session-start"},
    "Request authorized research session");
  const manualRestore = el("button", {type: "button", id: "manual-restore"},
    "Restore verified original configuration");
  const manualSessionEnd = el("button", {type: "button", id: "manual-session-end"},
    "End research session");
  manualSessionButtons.append(manualSessionStart, manualRestore, manualSessionEnd);
  const manualModeSelect = el("select", {id: "manual-mode-select",
    "aria-label": "Manual operating mode selection"});
  manualModeSelect.append(el("option", {value: "0"}, "0 · Self-use"),
                          el("option", {value: "3"}, "3 · Passive"));
  const manualModeApply = el("button", {type: "button", id: "manual-mode-apply"},
    "Apply mode");
  const manualModeReadback = el("span", {className: "ems-note",
    id: "manual-mode-readback"}, "—");
  const manualModeRow = el("div", {className: "ems-controls",
    id: "manual-mode-row"});
  manualModeRow.append(el("label", {for: "manual-mode-select"},
    "Manual operating mode"), manualModeSelect, manualModeApply, manualModeReadback);
  const manualBupSlider = el("input", {type: "range", id: "manual-bup-slider",
    min: "0", max: "400", step: "1", value: "0",
    "aria-label": "Manual Bup charging bound slider 0 to 400 watts"});
  const manualBupNumber = el("input", {type: "number", id: "manual-bup-number",
    min: "0", max: "400", step: "1", value: "0",
    "aria-label": "Manual Bup charging bound precise watts"});
  const manualBupApply = el("button", {type: "button", id: "manual-bup-apply"},
    "Apply Bup");
  const manualBupReadback = el("span", {className: "ems-note",
    id: "manual-bup-readback"}, "—");
  const manualBupRow = el("div", {className: "ems-controls", id: "manual-bup-row"});
  manualBupRow.append(
    el("label", {for: "manual-bup-slider"},
       "Manual Bup charging bound (Gdes=0 W, Blo=0 W · 0–400 W)"),
    manualBupSlider, manualBupNumber, el("span", {}, "W"), manualBupApply,
    manualBupReadback);
  const manualLiveFields = [
    ["battery_power_w", "Battery charging power"],
    ["pv_power_w", "PV input"],
    ["dc_bus_voltage_v", "DC bus voltage"],
    ["inverter_l1_active_power_w", "Inverter L1 active power"],
    ["inverter_l2_active_power_w", "Inverter L2 active power"],
    ["inverter_l3_active_power_w", "Inverter L3 active power"],
    ["pcc_l1_active_power_w", "PCC L1 active power"],
    ["pcc_l2_active_power_w", "PCC L2 active power"],
    ["pcc_l3_active_power_w", "PCC L3 active power"],
    ["pcc_total_w", "PCC total active power"],
    ["load_active_power_total_w", "Signed LOAD active power"],
  ];
  const manualLiveList = metricList(manualLiveFields);
  manualLiveList.dl.id = "manual-live-fields";
  const manualEnergy = el("div", {className: "ems-note", id: "manual-energy"}, "—");
  const manualGridEvaluation = el("div", {className: "ems-note",
    id: "manual-grid-evaluation"}, "—");
  const manualCriteriaInputs = {};
  const manualCriteriaRow = el("div", {className: "ems-controls",
    id: "manual-criteria-row"});
  for (const [key, label] of [
      ["total_margin_w", "Total import margin W"],
      ["phase_margin_w", "Phase import margin W"],
      ["rolling_total_margin_w", "Rolling total margin W"],
      ["rolling_phase_margin_w", "Rolling phase margin W"],
      ["energy_margin_wh", "Import energy margin Wh"]]) {
    const input = el("input", {type: "number", id: `manual-criteria-${key}`,
      step: key === "energy_margin_wh" ? "0.05" : "1"});
    manualCriteriaInputs[key] = input;
    const labelNode = el("label", {for: input.id}, label);
    manualCriteriaRow.append(labelNode, input);
  }
  const manualCriteriaSave = el("button", {type: "button",
    id: "manual-criteria-save"}, "Update grid-import criteria");
  const manualBaselineRecapture = el("button", {type: "button",
    id: "manual-baseline-recapture"}, "Recapture baseline from live PCC");
  manualCriteriaRow.append(manualCriteriaSave, manualBaselineRecapture);
  const manualRestorationState = el("div", {className: "ems-note",
    id: "manual-restoration-state"}, "—");
  manualSection.append(manualMessage, manualStatus, manualAuthorization,
    manualBudget, manualAcquisition, manualSessionButtons, manualModeRow,
    manualBupRow, el("div", {className: "ems-subhead"},
      "Live manual research measurements"), manualLiveList.dl, manualEnergy,
    el("div", {className: "ems-subhead"},
      "Grid-import experimental criteria · configurable inside session envelope"),
    manualGridEvaluation, manualCriteriaRow, manualRestorationState);

  const controlSection = buildSection("interactive-control",
    "Interactive physical control · ARI only · restricted");
  const controlBanner = el("div", {className: "ems-control-banner",
    id: "ems-control-banner"}, "Physical execution restricted — preparation/review only");
  const controlSessionState = el("p", {className: "ems-note",
    id: "ems-control-session-state"}, "Loading interactive control state…");
  const controlButtons = el("div", {className: "ems-control-buttons",
    id: "ems-control-buttons"});
  const buttonDefs = [
    ["session", "Request control session", "ems-control-session"],
    ["review", "Review proposed command", "ems-control-review"],
    ["apply", "Apply authorized settings", "ems-control-apply"],
    ["restore", "Restore original configuration", "ems-control-restore"],
    ["end", "End control session", "ems-control-end"],
  ];
  const controlButtonNodes = {};
  for (const [action, label, id] of buttonDefs) {
    const button = el("button", {type: "button", id, dataset: {controlAction: action}}, label);
    controlButtonNodes[action] = button;
    controlButtons.append(button);
  }
  const controlMessage = el("p", {className: "ems-control-message",
    id: "ems-control-message", role: "status", "aria-live": "polite"}, "");
  const controlChargingWindowSelect = el("select", {
    id: "ems-control-charging-window",
    "aria-label": "Select prepared Passive battery charging window"});
  const controlChargingWindowState = el("span", {
    className: "ems-note", id: "ems-control-charging-window-state"}, "");
  const controlChargingWindowRow = el("div", {
    className: "ems-controls", id: "ems-control-charging-window-row"});
  controlChargingWindowRow.append(
    el("label", {for: "ems-control-charging-window"},
       "Prepared Passive charging window (Gdes=0 W, Blo=0 W)"),
    controlChargingWindowSelect, controlChargingWindowState);
  const controlLiveHeading = el("div", {className: "ems-subhead"},
    "Live electrical response · normalized and raw separate · Δ vs session baseline");
  const controlLiveTable = el("table", {className: "ems-table ems-control-live-table",
    id: "ems-control-live-table"});
  const controlLiveHead = el("tr");
  for (const title of ["Measurement", "Live (normalized)", "Δ vs baseline", "Raw evidence"]) {
    controlLiveHead.append(el("th", {className: title.startsWith("Live") || title.startsWith("Δ") ? "numeric" : ""}, title));
  }
  const controlLiveBody = el("tbody", {id: "ems-control-live-body"});
  controlLiveTable.append(controlLiveHead, controlLiveBody);
  const controlParamHeading = el("div", {className: "ems-subhead"},
    "Supported inverter parameters · edit proposal only (never transmits)");
  const controlParamTable = el("table", {className: "ems-table ems-control-param-table",
    id: "ems-control-parameter-table"});
  const controlParamHead = el("tr");
  for (const title of ["Parameter / register", "Actual physical register",
                       "Proposed operator value", "Unit / sign convention",
                       "Supported range / evidence", "Command availability / restriction",
                       "Latest verified readback"]) {
    controlParamHead.append(el("th", {}, title));
  }
  const controlParamBody = el("tbody", {id: "ems-control-parameter-body"});
  controlParamTable.append(controlParamHead, controlParamBody);
  const acRegulationHeading = el("div", {className: "ems-subhead",
    id: "ems-ac-regulation-heading"},
    "AC Power Regulation · ARI / Labor actual readbacks · documented meaning and command availability");
  const acRegulationTable = el("table", {className: "ems-table ems-control-param-table ems-ac-regulation-table",
    id: "ems-ac-regulation-table"});
  const acRegulationHead = el("tr");
  for (const title of ["Setting / register", "ARI actual (raw / observed)",
                       "Labor actual (raw / observed)", "Documented meaning / range / evidence",
                       "Proposal", "Command availability / restriction"]) {
    acRegulationHead.append(el("th", {}, title));
  }
  const acRegulationBody = el("tbody", {id: "ems-ac-regulation-body"});
  acRegulationTable.append(acRegulationHead, acRegulationBody);
  const acRegulationNote = el("p", {className: "ems-note", id: "ems-ac-regulation-note"},
    "Loading AC Power Regulation evidence…");
  const controlReadinessDetails = el("details", {className: "ems-control-details",
    id: "ems-control-readiness-details"});
  controlReadinessDetails.append(el("summary", {},
    "Command-specific physical readiness matrix (mode / Passive scheduling / AC regulation / restoration)"));
  const controlReadinessBody = el("pre", {className: "ems-control-review-body",
    id: "ems-control-readiness-body"}, "Loading command-specific readiness…");
  controlReadinessDetails.append(controlReadinessBody);
  const controlReviewDetails = el("details", {className: "ems-control-details",
    id: "ems-control-review-details"});
  controlReviewDetails.append(el("summary", {}, "Proposed command review, restoration preview and live blockers"));
  const controlReviewBody = el("pre", {className: "ems-control-review-body",
    id: "ems-control-review-body"}, "No command reviewed yet.");
  controlReviewDetails.append(controlReviewBody);
  const controlRestrictionsDetails = el("details", {className: "ems-control-details",
    id: "ems-control-restrictions-details"});
  controlRestrictionsDetails.append(el("summary", {},
    "Exact unresolved restrictions grouped by category"));
  const controlRestrictionsBody = el("div", {className: "ems-control-restrictions-body",
    id: "ems-control-restrictions-body"}, "Loading restrictions…");
  controlRestrictionsDetails.append(controlRestrictionsBody);
  controlSection.append(controlBanner, controlSessionState, controlButtons,
    controlMessage, controlChargingWindowRow, controlLiveHeading,
    controlLiveTable, controlParamHeading,
    controlParamTable, acRegulationHeading, acRegulationTable, acRegulationNote,
    controlReadinessDetails, controlReviewDetails, controlRestrictionsDetails);

  host.append(statusSection, conditionsSection, readinessSection, manualSection,
              controlSection, strategySection, historySection, comparisonSection);

  state.elements = {
    authorityNote, latestState, statusFields: statusList.map,
    conditionGroups: conditionFields, conditionsNote,
    readinessBanner, readinessState, readinessBlockers,
    readinessFields: readinessList.map, readinessDetailsBody,
    manualMessage, manualStatus, manualAuthorization, manualBudget,
    manualAcquisition, manualSessionStart, manualRestore, manualSessionEnd,
    manualModeSelect, manualModeApply, manualModeReadback,
    manualBupSlider, manualBupNumber, manualBupApply, manualBupReadback,
    manualLiveFields: manualLiveList.map, manualEnergy, manualGridEvaluation,
    manualCriteriaInputs, manualCriteriaSave, manualBaselineRecapture,
    manualRestorationState,
    controlBanner, controlSessionState, controlButtons, controlButtonNodes,
    controlMessage, controlChargingWindowSelect, controlChargingWindowState,
    controlLiveBody, controlParamBody,
    acRegulationBody, acRegulationNote, controlReadinessDetails,
    controlReadinessBody,
    controlReviewDetails, controlReviewBody, controlRestrictionsDetails,
    controlRestrictionsBody,
    strategyBody: tbody, strategyDetailsBody, strategyTable,
    historyState, metricSelect, rangeSelect, strategySelect, chartSvg: svg,
    chartData, chartCursor, legend, historyEmpty,
    comparisonSummary, comparisonSummaryA, comparisonSummaryB,
    comparisonSummaryOverlap, comparisonState, comparisonBody: compTbody,
    comparisonNotes,
  };
  state.mounted = true;
  state.strategyRows.clear();
  state.comparisonRows.clear();
  state.legendKey = null;
  state.chartSignature = null;
  state.chartGeometry = null;
  state.chartNodes = null;
  state.chartMarkerCount = 0;

  metricSelect.value = state.historyMetric;
  rangeSelect.value = String(state.historyRangeSeconds);
  strategySelect.value = state.historyStrategy;
  metricSelect.addEventListener("change", () => {
    state.historyMetric = metricSelect.value;
    renderHistory();
  });
  rangeSelect.addEventListener("change", () => {
    state.historyRangeSeconds = Number(rangeSelect.value);
    state.chartZoom = null;
    state.chartCursorTime = null;
    if (state.active && state.deviceId) refreshHistory({reset: true});
    renderHistory();
  });
  strategySelect.addEventListener("change", () => {
    state.historyStrategy = strategySelect.value;
    renderHistory();
  });
  svg.addEventListener("pointermove", event => {
    const local = chartPointer(event);
    if (!local || !state.chartGeometry) return;
    const {padL, padR, width, viewMin, viewMax} = state.chartGeometry;
    if (local.x < padL || local.x > width - padR) return;
    const fraction = (local.x - padL) / Math.max(1, width - padL - padR);
    state.chartCursorTime = viewMin + fraction * (viewMax - viewMin);
    renderChartCursor();
  });
  svg.addEventListener("pointerleave", () => {
    state.chartCursorTime = null;
    renderChartCursor();
  });
  svg.addEventListener("wheel", event => {
    if (!state.chartGeometry) return;
    const local = chartPointer(event);
    if (!local) return;
    const {padL, padR, width, viewMin, viewMax, fullMin, fullMax} = state.chartGeometry;
    if (local.x < padL || local.x > width - padR) return;
    event.preventDefault();
    const fraction = Math.min(1, Math.max(0, (local.x - padL) / Math.max(1, width - padL - padR)));
    const anchor = viewMin + fraction * (viewMax - viewMin);
    const factor = event.deltaY < 0 ? 0.78 : 1.28;
    const fullSpan = Math.max(1, fullMax - fullMin);
    const nextSpan = Math.min(fullSpan, Math.max(1500, (viewMax - viewMin) * factor));
    if (nextSpan >= fullSpan * 0.999) {
      state.chartZoom = null;
    } else {
      let start = anchor - fraction * nextSpan;
      let end = start + nextSpan;
      if (start < fullMin) { start = fullMin; end = start + nextSpan; }
      if (end > fullMax) { end = fullMax; start = Math.max(fullMin, end - nextSpan); }
      state.chartZoom = {start, end};
    }
    renderChartData();
  }, {passive: false});
  svg.addEventListener("dblclick", () => {
    state.chartZoom = null;
    renderChartData();
  });
  for (const [action, button] of Object.entries(controlButtonNodes)) {
    button.addEventListener("click", () => runControlAction(action));
  }
  controlChargingWindowSelect.addEventListener(
    "change", () => submitChargingWindow(controlChargingWindowSelect.value));
  manualBupSlider.addEventListener("input", () => {
    state.manualBupDraft = Number(manualBupSlider.value);
    manualBupNumber.value = String(state.manualBupDraft);
  });
  manualBupNumber.addEventListener("input", () => {
    const value = Number(manualBupNumber.value);
    if (Number.isFinite(value)) {
      state.manualBupDraft = value;
      manualBupSlider.value = String(Math.min(400, Math.max(0, value)));
    }
  });
  manualModeSelect.addEventListener("change", () => {
    state.manualModeDraft = Number(manualModeSelect.value);
  });
  manualBupApply.addEventListener("click", () => manualApplyBup());
  manualModeApply.addEventListener("click", () => manualApplyMode());
  manualSessionStart.addEventListener("click", () => runControlAction("session"));
  manualSessionEnd.addEventListener("click", () => runControlAction("end"));
  manualRestore.addEventListener("click", () => manualRestoreOriginal());
  manualCriteriaSave.addEventListener("click", () => saveResearchEnvelope(false));
  manualBaselineRecapture.addEventListener("click", () => saveResearchEnvelope(true));
  for (const input of Object.values(manualCriteriaInputs)) {
    input.addEventListener("input", () => { state.manualCriteriaDirty = true; });
  }
}

function cancelResource(name) {
  const controller = state.controllers[name];
  if (controller) controller.abort();
  state.controllers[name] = null;
  state.inFlight[name] = false;
  if (name === "history") state.historyLoading = false;
}

function stopTimers() {
  for (const name of Object.keys(state.timers)) {
    if (state.timers[name] !== null) clearInterval(state.timers[name]);
    state.timers[name] = null;
  }
}

function startTimers() {
  stopTimers();
  state.active = true;
  state.timers.latest = setInterval(() => {
    if (state.active && !state.inFlight.latest) refreshLatest();
  }, REFRESH_LATEST_MS);
  state.timers.status = setInterval(() => {
    if (state.active && !state.inFlight.status) refreshStatus();
  }, REFRESH_STATUS_MS);
  state.timers.history = setInterval(() => {
    if (state.active && !state.inFlight.history) refreshHistory();
  }, REFRESH_HISTORY_MS);
  state.timers.comparison = setInterval(() => {
    if (state.active && !state.inFlight.comparison) refreshComparison();
  }, REFRESH_COMPARISON_MS);
  state.timers.readiness = setInterval(() => {
    if (state.active && !state.inFlight.readiness) refreshReadiness();
  }, REFRESH_READINESS_MS);
  state.timers.control = setInterval(() => {
    if (state.active && !state.inFlight.control) refreshControl();
  }, REFRESH_CONTROL_MS);
}

export function updateEmsVisibility(status) {
  const button = document.getElementById("ems-open");
  const summary = document.getElementById("ems-summary");
  if (!button) return;
  const enabled = Boolean(status?.enabled);
  button.hidden = !enabled;
  if (summary) summary.textContent = enabled
    ? (status.shadow_only ? "Shadow" : status.mode || "Research") : "Disabled";
  if (!enabled) {
    const drawer = document.querySelector('[data-drawer="ems"]');
    if (drawer) drawer.hidden = true;
    pauseEmsWorkspace();
  }
}

export async function setupEms() {
  try {
    const status = await emsStatus();
    state.status = status;
    state.statusError = false;
    updateEmsVisibility(status);
    if (status.enabled) {
      const button = document.getElementById("ems-open");
      if (button) button.title = "Energy management research workspace: shadow mode — no physical control";
    }
  } catch (error) {
    updateEmsVisibility({enabled: false});
  }
}

function renderAuthority() {
  const note = state.elements.authorityNote;
  if (!note) return;
  const status = state.status;
  const stale = state.statusError
    ? " · status refresh temporarily unavailable (showing last valid status)" : "";
  if (!status) {
    sameText(note, `Read-only research workspace${stale}`);
    return;
  }
  if (!status.enabled) {
    sameText(note, `EMS research disabled by default${stale}`);
    return;
  }
  const counts = status.database_counts || {};
  const frames = counts.ems_frames == null ? "…" : counts.ems_frames;
  sameText(note, `Read-only research workspace · ${frames} stored frames${stale}`);
}

function renderPlaceholders() {
  if (!state.mounted) return;
  const e = state.elements;
  for (const node of e.statusFields.values()) setField(node, "—", {unavailable: true});
  for (const fields of e.conditionGroups.values()) {
    for (const [key, node] of fields) setField(node, "—", {unavailable: true});
  }
  e.strategyBody.replaceChildren();
  state.strategyRows.clear();
  e.strategyDetailsBody.replaceChildren();
  e.strategyDetailsBody.dataset.text = "";
  e.comparisonBody.replaceChildren();
  state.comparisonRows.clear();
  sameText(e.comparisonSummaryA, "Device A: —");
  sameText(e.comparisonSummaryB, "Device B: —");
  sameText(e.comparisonSummaryOverlap, "Overlap: —");
  e.comparisonSummaryOverlap.title = "";
  e.chartData.replaceChildren();
  e.chartCursor.replaceChildren();
  e.legend.replaceChildren();
  state.chartNodes = null;
  sameText(e.historyEmpty, "");
  e.historyEmpty.hidden = true;
  sameText(e.latestState, "Loading research evidence…");
  e.latestState.title = "";
  sameText(e.historyState, "Loading historical frames…");
  e.historyState.title = "";
  sameText(e.comparisonState, "Loading comparison…");
  sameText(e.comparisonNotes,
    "Consistent normalized signs/units; comparisons are descriptive only, not causal.");
  if (e.readinessFields) {
    for (const node of e.readinessFields.values()) setField(node, "—", {unavailable: true});
  }
  if (e.readinessState) sameText(e.readinessState, "Loading read-only control readiness…");
  if (e.readinessBlockers) sameText(e.readinessBlockers, "");
  if (e.controlBanner) sameText(e.controlBanner, "Physical execution restricted — preparation/review only");
  if (e.controlSessionState) sameText(e.controlSessionState, "Loading interactive control state…");
  if (e.controlMessage) sameText(e.controlMessage, "");
  if (e.controlReviewBody) sameText(e.controlReviewBody, "No command reviewed yet.");
  if (e.controlReadinessBody) sameText(e.controlReadinessBody, "Loading command-specific readiness…");
  if (e.acRegulationNote) sameText(e.acRegulationNote, "Loading AC Power Regulation evidence…");
  if (e.controlRestrictionsBody) sameText(e.controlRestrictionsBody, "Loading restrictions…");
  state.control = null;
  state.controlDeviceId = null;
  state.controlUpdatedAt = null;
  state.controlError = false;
  state.controlMessage = "";
  state.controlReview = null;
  state.controlRestore = null;
  state.manualBupDraft = null;
  state.manualModeDraft = null;
  state.manualCriteriaDirty = false;
  state.legendKey = null;
  state.historyLoading = false;
  state.chartZoom = null;
  state.chartCursorTime = null;
  state.chartSignature = null;
  state.chartGeometry = null;
  state.chartMarkerCount = 0;
}

function renderLatestState() {
  const node = state.elements.latestState;
  if (!node) return;
  if (!state.latest || state.latestDeviceId !== state.deviceId) {
    if (state.latestError) sameText(node, "Temporary API failure — no data for selected device yet");
    else sameText(node, "Waiting for the first valid measurement frame…");
    return;
  }
  const updated = formatTimestamp(state.latestUpdatedAt);
  if (state.latestError) {
    sameText(node, `Temporary API failure — showing last valid data from ${updated}`);
  } else {
    sameText(node, `Live · last measurement frame ${updated}`);
  }
  node.title = timestampTitle(state.latestUpdatedAt);
}

function renderLatest() {
  if (!state.mounted) return;
  const e = state.elements;
  const payload = state.latest && state.latestDeviceId === state.deviceId ? state.latest : null;
  const conditionNodes = new Map();
  for (const fields of e.conditionGroups.values()) {
    for (const [key, node] of fields) conditionNodes.set(key, node);
  }
  if (!payload) {
    for (const node of e.statusFields.values()) setField(node, "—", {unavailable: true});
    for (const [key, node] of conditionNodes) setField(node, "—", {unavailable: true});
    e.strategyBody.replaceChildren();
    state.strategyRows.clear();
    e.strategyDetailsBody.replaceChildren();
    renderLatestState();
    return;
  }
  const frame = payload.frame || {};
  const validation = frame.validation || {};
  const frameRecord = payload.frame_record || {};
  const decisions = payload.decisions || [];
  const metrics = payload.metrics || {};
  const lastDecision = decisions.reduce((latest, item) =>
    !latest || String(item.decision_timestamp || "") > String(latest) ?
      item.decision_timestamp : latest, null);
  const operatingState = metrics.inverter_operating_state;
  const soforMode = operatingState === null || operatingState === undefined ? "—" :
    `${operatingState} · ${operatingState === 2 ? "On-grid" : operatingState === 3 ? "EPS/off-grid" : "operating state"}`;
  const storageMode = metrics.energy_management_mode;
  const storageModeText = storageMode === null || storageMode === undefined ? "—" :
    (storageMode === 0 ? "0 · self-use" : storageMode === 3 ? "3 · Passive" : `${storageMode}`);
  const validationStatus = frameRecord.validation_status || validation.status;
  const strategies = (payload.active_strategies || []).map(humanStrategy).join(", ");
  const statusValues = {
    selected_device: [payload.device_name || payload.device_id, false],
    sofor_mode: [soforMode, operatingState == null],
    storage_mode: [storageModeText, storageMode == null],
    ems_mode: [payload.enabled ? "Shadow (no physical control)" : "Disabled", !payload.enabled],
    measurement_validity: [validationStatus ? humanValidity(validationStatus) : "—",
                            !validationStatus],
    active_strategies: [strategies || "—", !(payload.active_strategies || []).length],
    decision_interval: [payload.decision_interval_s == null ? "—" :
      `${payload.decision_interval_s} s`, payload.decision_interval_s == null],
    last_decision: [lastDecision ? formatTimestamp(lastDecision) : "—", !lastDecision],
  };
  for (const [key, node] of e.statusFields) {
    const [value, unavailable] = statusValues[key] || ["—", true];
    const title = key === "last_decision" && lastDecision ? timestampTitle(lastDecision) :
      key === "measurement_validity" ? (validationStatus || "") :
      key === "active_strategies" ? (payload.active_strategies || []).join(", ") : "";
    setField(node, value, {unavailable, title});
  }
  for (const group of CONDITION_GROUPS) {
    const nodes = e.conditionGroups.get(group.title);
    for (const [key, label, name, unit, signed] of group.fields) {
      const node = nodes.get(key);
      const value = metrics[key];
      const text = display(value, name, unit, signed);
      setField(node, text, {unavailable: text === "—"});
    }
  }
  // Strategy table: existing rows are updated in place by strategy id.
  const strategyOrder = strategyId => {
    const index = STRATEGY_ORDER.indexOf(strategyId);
    return index < 0 ? STRATEGY_ORDER.length : index;
  };
  const orderedDecisions = decisions.slice().sort((left, right) =>
    strategyOrder(left.strategy_id) - strategyOrder(right.strategy_id));
  const desired = new Map();
  for (const decision of orderedDecisions) desired.set(decision.strategy_id, decision);
  const missingRows = [];
  for (const [strategyId, decision] of desired) {
    let row = state.strategyRows.get(strategyId);
    if (!row) {
      row = el("tr", {dataset: {strategy: strategyId}});
      const cells = {};
      for (const key of ["strategy", "gdes", "blo", "bup", "feasibility"]) {
        const td = el("td", key === "gdes" || key === "blo" || key === "bup"
          ? {className: "numeric"} : {});
        cells[key] = td;
        row.append(td);
      }
      for (const key of ["validity", "constraint", "simulation"]) {
        const td = el("td", {className: "badge-cell"});
        const badge = el("span", {className: "ems-badge"}, "—");
        td.append(badge);
        cells[key] = td;
        cells[`${key}Badge`] = badge;
        row.append(td);
      }
      // Column order: Strategy, Gdes, Blo, Bup, Validity, Constraint,
      // Feasibility, Simulation. Feasibility is inserted before simulation.
      row.insertBefore(cells.feasibility, cells.simulation);
      state.strategyRows.set(strategyId, {row, cells});
    }
    const {row: rowNode, cells} = state.strategyRows.get(strategyId);
    sameText(cells.strategy, humanStrategy(strategyId));
    cells.strategy.title = strategyId;
    sameText(cells.gdes, targetValue(decision, "gdes_w"));
    sameText(cells.blo, targetValue(decision, "blo_w"));
    sameText(cells.bup, targetValue(decision, "bup_w"));
    updateBadge(cells.validityBadge, humanValidity(decision.validity_status),
      decision.validity_status, decision.validity_status || "");
    updateBadge(cells.constraintBadge, humanConstraint(decision.constraint_status),
      decision.constraint_status, decision.constraint_status || "");
    const feasibilityText = humanFeasibility(decision.constraint_feasibility);
    cells.feasibility.title = feasibilityDetail(decision.constraint_feasibility);
    sameText(cells.feasibility, feasibilityText);
    updateBadge(cells.simulationBadge,
      humanSimulation(decision.simulation?.status),
      decision.simulation?.status === "accepted"
        ? "simulation_accepted"
        : (decision.simulation?.status || "not_applicable"),
      decision.simulation?.status === "accepted"
        ? "Synthetic command simulation accepted; not proof of physical inverter acceptance or authorization"
        : (decision.simulation?.status || "not_applicable"));
    if (!rowNode.isConnected) missingRows.push(rowNode);
  }
  for (const [strategyId, entry] of state.strategyRows) {
    if (!desired.has(strategyId)) {
      entry.row.remove();
      state.strategyRows.delete(strategyId);
    }
  }
  if (missingRows.length) e.strategyBody.append(...missingRows);
  const orderedRows = orderedDecisions
    .map(decision => state.strategyRows.get(decision.strategy_id).row)
    .filter(Boolean);
  orderedRows.forEach((row, index) => {
    if (e.strategyBody.children[index] !== row) {
      e.strategyBody.insertBefore(row, e.strategyBody.children[index] || null);
    }
  });
  if (!decisions.length && !e.strategyBody.querySelector("[data-empty]")) {
    const row = el("tr", {dataset: {empty: "true"}});
    row.append(el("td", {colspan: 8, className: "ems-empty"},
      "No strategy decisions stored for this device."));
    e.strategyBody.append(row);
  } else if (decisions.length) {
    for (const row of [...e.strategyBody.querySelectorAll("tr[data-empty]")]) row.remove();
  }
  // Details inspector, updated only when content changes.
  const lines = orderedDecisions.map(decision => {
    const limitations = (decision.limitations || []).map(humanLimitation).join("; ");
    return `${humanStrategy(decision.strategy_id)} — ${decision.reason || "No reason"}` +
      (limitations ? ` [${limitations}]` : "");
  });
  const detailsText = lines.join("\n");
  if (e.strategyDetailsBody.dataset.text !== detailsText) {
    e.strategyDetailsBody.dataset.text = detailsText;
    e.strategyDetailsBody.replaceChildren(...lines.map(text => el("p", {className: "ems-detail-line"}, text)));
  }
  renderLatestState();
}

function renderComparison() {
  if (!state.mounted) return;
  const e = state.elements;
  const payload = state.comparison && state.comparisonDeviceId === state.deviceId
    ? state.comparison : null;
  if (!payload || !payload.enabled) {
    sameText(e.comparisonState, payload && !payload.enabled
      ? "EMS research comparison is disabled."
      : state.comparisonError
        ? "Temporary API failure — no comparison data available yet"
        : "Loading comparison…");
    e.comparisonState.title = "";
    sameText(e.comparisonSummaryA, "Device A: —");
    sameText(e.comparisonSummaryB, "Device B: —");
    sameText(e.comparisonSummaryOverlap, "Overlap: —");
    e.comparisonSummaryOverlap.title = "";
    if (e.comparisonBody.childElementCount || state.comparisonRows.size) {
      e.comparisonBody.replaceChildren();
      state.comparisonRows.clear();
    }
    return;
  }
  sameText(e.comparisonSummaryA, `Device A: ${payload.device_a || "—"}`);
  sameText(e.comparisonSummaryB, `Device B: ${payload.device_b || "—"}`);
  const overlap = payload.overlap || {};
  sameText(e.comparisonSummaryOverlap, overlap.overlapping
    ? `Overlap: ${localTimestamp(overlap.start)} → ${localTimestamp(overlap.end)}`
    : "No overlapping measurement windows");
  e.comparisonSummaryOverlap.title = overlap.overlapping
    ? `${timestampTitle(overlap.start)} → ${timestampTitle(overlap.end)}` : "";
  if (state.comparisonError) {
    sameText(e.comparisonState, "Temporary API failure — showing last valid comparison");
  } else {
    sameText(e.comparisonState,
      `Descriptive comparison updated ${formatTimestamp(state.comparisonUpdatedAt)}`);
  }
  e.comparisonState.title = timestampTitle(state.comparisonUpdatedAt);
  const metrics = payload.metrics || {};
  const keys = COMPARISON_METRICS.filter(key => key in metrics);
  for (const key of keys) {
    const item = metrics[key];
    let cells = state.comparisonRows.get(key);
    if (!cells) {
      const row = el("tr", {dataset: {metric: key}});
      cells = {
        row,
        label: el("td", {}, METRIC_LABELS[key] || key),
        a: el("td", {className: "numeric"}),
        b: el("td", {className: "numeric"}),
        diff: el("td", {className: "numeric"}),
        status: el("td"),
      };
      row.append(cells.label, cells.a, cells.b, cells.diff, cells.status);
      state.comparisonRows.set(key, cells);
    }
    const unit = METRIC_UNITS[key] ?? (key.includes("pct") ? "%" : "W");
    const signed = !["phase_cancellation", "battery_soc_pct", "battery_temperature_c"].includes(key);
    sameText(cells.label, METRIC_LABELS[key] || key);
    cells.label.title = key;
    const textA = display(item.device_a?.mean, key, unit, signed);
    const textB = display(item.device_b?.mean, key, unit, signed);
    const textDiff = display(item.difference_a_minus_b, key, unit, signed);
    sameText(cells.a, textA);
    sameText(cells.b, textB);
    sameText(cells.diff, textDiff);
    cells.a.classList.toggle("unavailable", textA === "—");
    cells.b.classList.toggle("unavailable", textB === "—");
    cells.diff.classList.toggle("unavailable", textDiff === "—");
    sameText(cells.status, humanComparisonStatus(item.comparison_status));
    cells.status.title = item.comparison_status || "";
  }
  for (const [key, cells] of state.comparisonRows) {
    if (!keys.includes(key)) {
      cells.row.remove();
      state.comparisonRows.delete(key);
    }
  }
  for (const [index, key] of keys.entries()) {
    const row = state.comparisonRows.get(key).row;
    if (e.comparisonBody.children[index] !== row)
      e.comparisonBody.insertBefore(row, e.comparisonBody.children[index] || null);
  }
  if (!keys.length && !e.comparisonBody.querySelector("tr[data-empty]")) {
    const row = el("tr", {dataset: {empty: "true"}});
    row.append(el("td", {colspan: 5, className: "ems-empty"},
      (payload.limitations || []).map(humanLimitation).join(", ") || "No comparison data available."));
    e.comparisonBody.append(row);
  } else if (keys.length) {
    for (const row of [...e.comparisonBody.querySelectorAll("tr[data-empty]")]) row.remove();
  }
  const limitations = (payload.limitations || []).map(humanLimitation);
  sameText(e.comparisonNotes, limitations.length
    ? `Limitations: ${limitations.join(", ")}. Comparisons are descriptive only; no causation is inferred.`
    : "Consistent normalized signs and units. Comparisons are descriptive only; no causation is inferred.");
}

function seriesValue(point, series) {
  if (series.metric) return point.metrics?.[series.metric] ?? null;
  if (series.decisionField) {
    const decision = (point.decisions || []).find(item =>
      item.strategy_id === state.historyStrategy) ||
      (point.decisions || []).find(item => item.proposed || item.adjusted);
    if (!decision) return null;
    const target = decision.adjusted || decision.proposed;
    return target ? (target[series.decisionField] ?? null) : null;
  }
  return null;
}

function seriesForMetric() {
  if (state.historyMetric === "pcc") {
    return [
      {key: "l1", label: "PCC L1", metric: "pcc_l1_active_power_w", cls: "ems-series-l1", legend: "l1"},
      {key: "l2", label: "PCC L2", metric: "pcc_l2_active_power_w", cls: "ems-series-l2", legend: "l2"},
      {key: "l3", label: "PCC L3", metric: "pcc_l3_active_power_w", cls: "ems-series-l3", legend: "l3"},
      {key: "total", label: "Aggregate PCC", metric: "pcc_total_w", cls: "ems-series-total", legend: "total"},
    ];
  }
  if (state.historyMetric === "battery") {
    return [
      {key: "actual", label: "Actual battery", metric: "battery_power_w", cls: "ems-series-battery", legend: "battery"},
      {key: "blo", label: "Proposed Blo", decisionField: "blo_w", cls: "ems-series-blo", legend: "blo"},
      {key: "bup", label: "Proposed Bup", decisionField: "bup_w", cls: "ems-series-bup", legend: "bup"},
      {key: "gdes", label: "Proposed Gdes", decisionField: "gdes_w", cls: "ems-series-gdes", legend: "gdes"},
    ];
  }
  if (state.historyMetric === "gdes") {
    return [{key: "gdes", label: "Proposed Gdes", decisionField: "gdes_w", cls: "ems-series-gdes", legend: "gdes"}];
  }
  if (state.historyMetric === "cancellation") {
    return [{key: "cancel", label: "Phase cancellation", metric: "phase_cancellation", cls: "ems-series-cancel", legend: "cancel"}];
  }
  return [{key: "dcbus", label: "DC bus voltage", metric: "dc_bus_voltage_v", cls: "ems-series-dcbus", legend: "dcbus"}];
}

function seriesUnit(series) {
  if (series.decisionField) return "W";
  const metric = series.metric || "";
  if (metric === "phase_cancellation") return "";
  if (metric === "battery_soc_pct") return "%";
  if (metric === "battery_temperature_c") return "°C";
  if (metric === "dc_bus_voltage_v") return "V";
  return "W";
}

function renderChartCursor() {
  if (!state.mounted) return;
  const e = state.elements;
  const group = e.chartCursor;
  const geometry = state.chartGeometry;
  if (!group) return;
  if (!geometry || state.chartCursorTime == null || !geometry.viewMax ||
      !Number.isFinite(state.chartCursorTime)) {
    if (group.childElementCount) group.replaceChildren();
    return;
  }
  const points = state.historyPoints || [];
  let nearest = null;
  let nearestDelta = Infinity;
  for (const point of points) {
    const time = Date.parse(point.timestamp);
    if (!Number.isFinite(time) || time < geometry.viewMin || time > geometry.viewMax) continue;
    const delta = Math.abs(time - state.chartCursorTime);
    if (delta < nearestDelta) { nearest = point; nearestDelta = delta; }
  }
  if (!nearest) {
    if (group.childElementCount) group.replaceChildren();
    return;
  }
  const time = Date.parse(nearest.timestamp);
  const x = geometry.xScale(time);
  const nodes = [];
  nodes.push(svgEl("line", {className: "ems-cursor-line", x1: x, x2: x,
    y1: geometry.padT, y2: geometry.height - geometry.padB}));
  const lines = [formatTimestamp(nearest.timestamp)];
  for (const item of geometry.seriesPoints) {
    const rawValue = seriesValue(nearest, item.series);
    if (rawValue === null || rawValue === undefined ||
        !Number.isFinite(Number(rawValue))) continue;
    const value = Number(rawValue);
    const y = geometry.yScale(value);
    nodes.push(svgEl("circle", {className: `ems-cursor-point ${item.series.cls}`,
      cx: x.toFixed(2), cy: y.toFixed(2), r: 3, stroke: "none", fill: "currentColor"}));
    lines.push(`${item.series.label}: ${display(value, "", seriesUnit(item.series), true)}`);
  }
  const boxWidth = 205;
  const boxHeight = 13 + lines.length * 12;
  const left = x < geometry.width * 0.62 ? x + 9 : x - boxWidth - 9;
  const top = geometry.padT + 2;
  nodes.push(svgEl("rect", {className: "ems-cursor-box", x: left, y: top,
    width: boxWidth, height: boxHeight}));
  lines.forEach((text, index) => {
    const label = svgEl("text", {className: "ems-cursor-text", x: left + 5,
      y: top + 12 + index * 12});
    label.textContent = text;
    nodes.push(label);
  });
  group.replaceChildren(...nodes);
}

function decimatePreservingExtrema(points, maxPoints, gapThreshold) {
  if (points.length <= maxPoints) return {points, changed: false};
  const segments = [];
  let segment = [points[0]];
  for (let index = 1; index < points.length; index++) {
    if (points[index].time - points[index - 1].time > gapThreshold) {
      segments.push(segment);
      segment = [];
    }
    segment.push(points[index]);
  }
  segments.push(segment);
  const total = points.length;
  const output = [];
  for (const part of segments) {
    if (part.length <= 2) {
      output.push(...part);
      continue;
    }
    const share = Math.max(2, Math.floor(maxPoints * part.length / total));
    if (part.length <= share) {
      output.push(...part);
      continue;
    }
    const buckets = Math.max(1, Math.floor(share / 2));
    const t0 = part[0].time;
    const t1 = part[part.length - 1].time;
    const span = Math.max(1, t1 - t0);
    const grouped = new Map();
    for (const entry of part) {
      const bucket = Math.min(buckets - 1,
        Math.floor((entry.time - t0) / span * buckets));
      if (!grouped.has(bucket)) grouped.set(bucket, []);
      grouped.get(bucket).push(entry);
    }
    for (const group of grouped.values()) {
      let minimum = group[0];
      let maximum = group[0];
      for (const entry of group) {
        if (entry.value < minimum.value) minimum = entry;
        if (entry.value > maximum.value) maximum = entry;
      }
      if (minimum === maximum) output.push(minimum);
      else if (minimum.time <= maximum.time) output.push(minimum, maximum);
      else output.push(maximum, minimum);
    }
  }
  return {points: output, changed: true};
}

function ensureChartNodes(series) {
  const e = state.elements;
  const key = series.map(item => item.key).join("|");
  if (state.chartNodes && state.chartNodes.key === key &&
      e.chartData.childElementCount) {
    return state.chartNodes;
  }
  const data = e.chartData;
  data.replaceChildren();
  const grid = svgEl("g");
  const gridLines = [];
  const gridLabels = [];
  for (let index = 0; index < 5; index++) {
    const line = svgEl("line", {className: "ems-grid-line"});
    const label = svgEl("text", {fill: "var(--muted)", "font-size": "10",
      "font-family": "monospace"});
    grid.append(line, label);
    gridLines.push(line);
    gridLabels.push(label);
  }
  const zero = svgEl("line", {className: "ems-zero"});
  const axisVertical = svgEl("line", {className: "ems-axis"});
  const axisHorizontal = svgEl("line", {className: "ems-axis"});
  const startLabel = svgEl("text", {fill: "var(--muted)", "font-size": "9",
    "font-family": "monospace"});
  const endLabel = svgEl("text", {fill: "var(--muted)", "font-size": "9",
    "font-family": "monospace", "text-anchor": "end"});
  data.append(grid, zero, axisVertical, axisHorizontal, startLabel, endLabel);
  const seriesNodes = [];
  for (const item of series) {
    const path = svgEl("path", {className: `ems-series ${item.cls}`,
      "data-series": item.key});
    const markers = svgEl("g", {className: "ems-chart-markers"});
    data.append(path, markers);
    seriesNodes.push({item, path, markers});
  }
  state.chartNodes = {key, gridLines, gridLabels, zero, axisVertical,
    axisHorizontal, startLabel, endLabel, seriesNodes};
  return state.chartNodes;
}

function renderChartData() {
  if (!state.mounted) return;
  const e = state.elements;
  const series = seriesForMetric();
  const legendKey = `${state.historyMetric}|${state.historyStrategy}`;
  if (state.legendKey !== legendKey) {
    state.legendKey = legendKey;
    e.legend.replaceChildren(...series.map(item => {
      const span = el("span", {});
      span.append(el("i", {className: item.legend}), document.createTextNode(item.label));
      return span;
    }));
  }
  const data = e.chartData;
  const points = state.historyPoints || [];
  const timestamps = points.map(point => Date.parse(point.timestamp)).filter(Number.isFinite);
  if (!points.length || !timestamps.length) {
    state.chartSignature = null;
    state.chartGeometry = null;
    state.chartNodes = null;
    state.chartMarkerCount = 0;
    state.chartDecimated = false;
    if (data.childElementCount) data.replaceChildren();
    if (e.chartCursor.childElementCount) e.chartCursor.replaceChildren();
    sameText(e.historyEmpty, "No stored EMS research frames in the selected historical range. " +
      "Offline replay or shadow mode is required to populate this view.");
    e.historyEmpty.hidden = false;
    return;
  }
  const fullMin = Math.min(...timestamps);
  const fullMax = Math.max(...timestamps);
  let viewMin = fullMin;
  let viewMax = fullMax;
  if (state.chartZoom) {
    const zStart = Number(state.chartZoom.start);
    const zEnd = Number(state.chartZoom.end);
    if (Number.isFinite(zStart) && Number.isFinite(zEnd) && zEnd > zStart &&
        zEnd >= fullMin && zStart <= fullMax) {
      viewMin = Math.max(fullMin, zStart);
      viewMax = Math.min(fullMax, zEnd);
      if (viewMax - viewMin < 500) {
        viewMin = fullMin;
        viewMax = fullMax;
        state.chartZoom = null;
      }
    } else {
      state.chartZoom = null;
    }
  }
  const signature = [
    state.historyMetric, state.historyStrategy,
    viewMin.toFixed(3), viewMax.toFixed(3),
    ...points.map(point => `${point.frame_id}:${point.timestamp}`),
  ].join("|");
  if (state.chartSignature === signature && data.childElementCount) {
    renderChartCursor();
    return;
  }
  state.chartSignature = signature;
  state.chartMarkerCount = 0;
  state.chartDecimated = false;
  const intervals = [];
  for (let index = 1; index < timestamps.length; index++)
    intervals.push(timestamps[index] - timestamps[index - 1]);
  const sortedIntervals = intervals.filter(value => value > 0).sort((a, b) => a - b);
  const medianInterval = sortedIntervals.length
    ? sortedIntervals[Math.floor(sortedIntervals.length / 2)] : 1000;
  const gapThreshold = Math.max(5000, medianInterval * 3);
  const width = 900, height = 230, padL = 56, padR = 12, padT = 10, padB = 22;
  const allValues = [];
  const seriesPoints = series.map(item => {
    const values = [];
    for (const point of points) {
      const time = Date.parse(point.timestamp);
      if (!Number.isFinite(time) || time < viewMin || time > viewMax) continue;
      const value = seriesValue(point, item);
      if (value === null || value === undefined || !Number.isFinite(Number(value))) continue;
      const entry = {time, value: Number(value), point};
      values.push(entry);
      allValues.push(entry.value);
    }
    const decimated = decimatePreservingExtrema(values, 240, gapThreshold);
    if (decimated.changed) state.chartDecimated = true;
    return {series: item, points: decimated.points, originalCount: values.length};
  });
  if (!allValues.length) {
    state.chartGeometry = null;
    state.chartNodes = null;
    state.chartDecimated = false;
    if (data.childElementCount) data.replaceChildren();
    if (e.chartCursor.childElementCount) e.chartCursor.replaceChildren();
    sameText(e.historyEmpty, state.chartZoom
      ? "No stored values for the selected series in the current zoom window."
      : "The selected chart series has no available stored values in this range. " +
        "Missing values are preserved as gaps, never zero.");
    e.historyEmpty.hidden = false;
    return;
  }
  e.historyEmpty.hidden = true;
  sameText(e.historyEmpty, "");
  let yMin = Math.min(...allValues, 0), yMax = Math.max(...allValues, 0);
  if (yMin === yMax) { yMin -= 1; yMax += 1; }
  const span = yMax - yMin;
  yMin -= span * 0.05; yMax += span * 0.05;
  const xScale = time => viewMax === viewMin ? padL + (width - padL - padR) / 2 :
    padL + ((time - viewMin) / (viewMax - viewMin)) * (width - padL - padR);
  const yScale = value => padT + ((yMax - value) / (yMax - yMin)) * (height - padT - padB);
  const chart = ensureChartNodes(series);
  const fractions = [0, 0.25, 0.5, 0.75, 1];
  fractions.forEach((fraction, index) => {
    const value = yMin + fraction * (yMax - yMin);
    const y = yScale(value);
    const line = chart.gridLines[index];
    line.setAttribute("x1", padL);
    line.setAttribute("x2", width - padR);
    line.setAttribute("y1", y);
    line.setAttribute("y2", y);
    const label = chart.gridLabels[index];
    label.setAttribute("x", 4);
    label.setAttribute("y", y + 3);
    sameText(label, value.toFixed(Math.abs(value) < 10 ? 2 : 0));
  });
  const showZero = yMin <= 0 && yMax >= 0;
  chart.zero.setAttribute("x1", padL);
  chart.zero.setAttribute("x2", width - padR);
  chart.zero.setAttribute("y1", showZero ? yScale(0) : 0);
  chart.zero.setAttribute("y2", showZero ? yScale(0) : 0);
  chart.zero.setAttribute("opacity", showZero ? "1" : "0");
  chart.axisVertical.setAttribute("x1", padL);
  chart.axisVertical.setAttribute("x2", padL);
  chart.axisVertical.setAttribute("y1", padT);
  chart.axisVertical.setAttribute("y2", height - padB);
  chart.axisHorizontal.setAttribute("x1", padL);
  chart.axisHorizontal.setAttribute("x2", width - padR);
  chart.axisHorizontal.setAttribute("y1", height - padB);
  chart.axisHorizontal.setAttribute("y2", height - padB);
  chart.startLabel.setAttribute("x", padL);
  chart.startLabel.setAttribute("y", height - 6);
  sameText(chart.startLabel, new Date(viewMin).toISOString().slice(11, 19) + "Z");
  chart.endLabel.setAttribute("x", width - padR);
  chart.endLabel.setAttribute("y", height - 6);
  sameText(chart.endLabel, new Date(viewMax).toISOString().slice(11, 19) + "Z");
  const totalPoints = seriesPoints.reduce((count, item) => count + item.originalCount, 0);
  // Dense time-series paths retain every stored point; only point marker
  // circles are omitted to keep SVG rendering responsive. No decimation or
  // interpolation is applied. Existing SVG nodes are updated in place so
  // periodic refreshes do not rebuild the chart DOM.
  const showMarkers = totalPoints <= 240;
  chart.seriesNodes.forEach((node, index) => {
    const item = seriesPoints[index];
    let path = "";
    let previousTime = null;
    const markers = [];
    for (const entry of item.points) {
      if (previousTime !== null && entry.time - previousTime > gapThreshold) path += " M ";
      else if (previousTime !== null) path += " L ";
      else path += "M ";
      const x = xScale(entry.time).toFixed(2);
      const y = yScale(entry.value).toFixed(2);
      path += `${x} ${y} `;
      previousTime = entry.time;
      if (showMarkers) {
        markers.push(svgEl("circle", {
          className: `ems-point ${item.series.cls}`, cx: x, cy: y,
          r: 2.2, stroke: "none", fill: "currentColor",
        }));
        state.chartMarkerCount++;
      }
    }
    if (path) node.path.setAttribute("d", path.trim());
    else node.path.removeAttribute("d");
    if (showMarkers) node.markers.replaceChildren(...markers);
    else if (node.markers.childElementCount) node.markers.replaceChildren();
  });
  state.chartGeometry = {
    width, height, padL, padR, padT, padB, viewMin, viewMax, fullMin, fullMax,
    xScale, yScale, seriesPoints,
  };
  renderChartCursor();
}

function renderHistory() {
  if (!state.mounted) return;
  const e = state.elements;
  if (e.metricSelect.value !== state.historyMetric) e.metricSelect.value = state.historyMetric;
  if (e.rangeSelect.value !== String(state.historyRangeSeconds))
    e.rangeSelect.value = String(state.historyRangeSeconds);
  if (e.strategySelect.value !== state.historyStrategy)
    e.strategySelect.value = state.historyStrategy;
  const points = state.historyPoints || [];
  const updated = state.historyUpdatedAt ? formatTimestamp(state.historyUpdatedAt) : "—";
  const synced = state.historySyncedAt ? formatTimestamp(state.historySyncedAt) : "—";
  const zoomNote = state.chartZoom ? " · zoomed view (double-click chart to reset)" : "";
  const decimationNote = state.chartDecimated
    ? " · display-decimated for rendering (min/max extrema preserved; stored points unchanged)" : "";
  let text;
  if (state.historyError) {
    text = points.length
      ? `Temporary API failure — showing last valid history (${points.length} stored frames, updated ${updated})`
      : "Historical request failed — no stored frames displayed yet";
  } else if (state.historyLoading && !points.length) {
    text = "Loading historical frames…";
  } else if (state.historyLoading || state.historyPending) {
    text = "Updating historical range — showing last valid frames…";
  } else if (!points.length) {
    text = "No stored frames loaded yet for this range.";
  } else {
    text = `Exact stored frames: ${points.length} · sync ${synced} · latest frame ${updated}` +
      (state.historyLimitReached ? " · most recent limit reached (display truncated, nothing altered)" : "") +
      (state.chartMarkerCount === 0 ? " · dense view omits point markers" : "");
  }
  text += zoomNote + decimationNote;
  sameText(e.historyState, text);
  e.historyState.title = timestampTitle(state.historyUpdatedAt);
  renderChartData();
}

function readinessHuman(value) {
  return READINESS_STATUS_LABELS[value] ||
    (value ? String(value).replaceAll("_", " ") : "—");
}

function statusWord(value) {
  if (value === null || value === undefined || value === "") return "—";
  const text = String(value).replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function limitText(item) {
  if (!item) return "—";
  if (item.usable_for_control && item.value_w != null)
    return `${formatValue(Number(item.value_w), "power", "W", false)} W`;
  const status = statusWord(item.status);
  const candidate = item.derived_candidate?.conservative_power_limit_w;
  if (candidate != null) return `${status} · research candidate ${formatValue(Number(candidate), "power", "W", false)} W (not manufacturer-confirmed)`;
  return status;
}

function currentLimitText(item) {
  if (!item || item.value_a == null) return "—";
  const value = `${formatValue(Number(item.value_a), "battery_current", "A", false)} A`;
  const freshness = item.freshness && item.freshness !== "control_usable"
    ? ` (${statusWord(item.freshness)})` : "";
  return value + freshness;
}

function configuredLimitText(item) {
  if (!item || item.value_a == null) return "—";
  return `${formatValue(Number(item.value_a), "battery_current", "A", false)} A`;
}

function watchdogConfigurationText(payload) {
  const config = payload.watchdog?.configuration || payload.configuration_readback || {};
  const timeout = config.passive_timeout?.value;
  const action = config.passive_timeout_action?.value;
  if (timeout == null && action == null) return "—";
  const timeoutText = timeout == null ? "timeout —" : `timeout ${timeout} s`;
  const actionText = action == null ? "fallback —" :
    action === 0 ? "fallback force standby" :
    action === 1 ? "fallback restore previous mode" : `fallback code ${action}`;
  return `${timeoutText} · ${actionText}`;
}

function readinessDetailsText(payload) {
  const lines = [];
  const capability = payload.register_capability_evidence || {};
  lines.push("Capability masks (read-only):");
  for (const [key, label] of [["remote1_mask", "Remote1"], ["remote3_mask", "Remote3"]]) {
    const item = capability[key] || {};
    lines.push(`  ${label}: status=${item.status || "unknown"} words=${JSON.stringify(item.words)} ` +
      `self_bits_valid=${item.self_bits_valid} freshness=${item.freshness || "unknown"} ` +
      `observed_at=${item.observed_at || "—"} age_s=${item.age_s ?? "—"}`);
  }
  const config = payload.configuration_readback || {};
  const configKeys = Object.keys(config);
  lines.push("", "Persisted configuration readback:");
  if (configKeys.length) {
    for (const key of configKeys) {
      const entry = config[key] || {};
      lines.push(`  ${key}: value=${JSON.stringify(entry.value)} raw_words=${JSON.stringify(entry.raw_words)} ` +
        `observed_at=${entry.observed_at || "—"} kind=${entry.kind || "—"}`);
    }
  } else {
    lines.push("  (none acquired yet)");
  }
  const bms = payload.bms || {};
  lines.push("", "BMS permission and limit evidence:");
  lines.push(`  charge permission: ${JSON.stringify(bms.charge_permission || {})}`);
  lines.push(`  discharge permission: ${JSON.stringify(bms.discharge_permission || {})}`);
  lines.push(`  charge current limit: ${JSON.stringify(bms.charge_limit?.current_limit || null)}`);
  lines.push(`  discharge current limit: ${JSON.stringify(bms.discharge_limit?.current_limit || null)}`);
  lines.push(`  charge configured context: ${JSON.stringify(bms.charge_limit?.configured_context || null)}`);
  lines.push(`  discharge configured context: ${JSON.stringify(bms.discharge_limit?.configured_context || null)}`);
  lines.push(`  charge derived candidate: ${JSON.stringify(bms.charge_limit?.derived_candidate || null)}`);
  lines.push(`  discharge derived candidate: ${JSON.stringify(bms.discharge_limit?.derived_candidate || null)}`);
  const alarm = payload.bms_alarm_status || {};
  lines.push("", "BMS alarm/protection (raw words, bit meanings unresolved):");
  lines.push(`  ${JSON.stringify(alarm)}`);
  const faults = payload.fault_status || {};
  lines.push("", "Fault evidence:");
  lines.push(`  ${JSON.stringify(faults)}`);
  lines.push("", "Measurement freshness:");
  for (const [name, item] of Object.entries(payload.measurement_freshness || {})) {
    lines.push(`  ${name}: ${item.classification} age_s=${item.age_s ?? "—"} ` +
      `observed_at=${item.observed_at || "—"} reason=${item.reason || "—"}`);
  }
  lines.push("", "Unresolved manufacturer semantics remain explicit; live values do not verify them.");
  return lines.join("\n");
}

function renderReadiness() {
  if (!state.mounted) return;
  const e = state.elements;
  if (!e.readinessFields) return;
  const payload = state.readiness && state.readinessDeviceId === state.deviceId
    ? state.readiness : null;
  if (!payload) {
    for (const node of e.readinessFields.values()) setField(node, "—", {unavailable: true});
    sameText(e.readinessState, state.readinessError
      ? "Control-readiness request failed — no readiness data for selected device yet"
      : "Loading read-only control readiness…");
    e.readinessState.title = "";
    sameText(e.readinessBlockers, "");
    e.readinessBlockers.title = "";
    if (e.readinessDetailsBody) sameText(e.readinessDetailsBody, "No readiness evidence available.");
    return;
  }
  const capability = payload.register_capability_evidence || {};
  const capabilityParts = [];
  for (const [key, label] of [["remote1_mask", "Remote1"],
                              ["remote3_mask", "Remote3"]]) {
    const item = capability[key] || {};
    capabilityParts.push(`${label}: ${item.status || "unknown"}` +
      (item.all_required_supported ? " (required registers supported)" : ""));
  }
  const freshness = payload.measurement_freshness || {};
  const counts = { control_usable: 0, stale: 0, unknown: 0, unsupported: 0, research_usable: 0, display_usable: 0 };
  for (const item of Object.values(freshness)) {
    const key = item.classification;
    if (key in counts) counts[key] += 1;
  }
  const mode = payload.operating_mode || {};
  const stateInfo = payload.operating_state || {};
  const modeText = mode.value == null ? "—" :
    `${mode.value} · ${statusWord(mode.mode_name || mode.status)}` +
    (mode.freshness && mode.freshness !== "control_usable" ? ` (${statusWord(mode.freshness)})` : "");
  const stateTextValue = stateInfo.value == null ? "—" :
    `${stateInfo.value} · ${statusWord(stateInfo.state_name || stateInfo.status)}` +
    (stateInfo.freshness && stateInfo.freshness !== "control_usable"
      ? ` (${statusWord(stateInfo.freshness)})` : "");
  const bms = payload.bms || {};
  const configuredCharge = bms.charge_limit?.configured_context;
  const configuredDischarge = bms.discharge_limit?.configured_context;
  const configuredText = (configuredCharge?.value_a == null && configuredDischarge?.value_a == null)
    ? "—" : `Charge ${configuredLimitText(configuredCharge)} · Discharge ${configuredLimitText(configuredDischarge)}`;
  const packCharge = bms.charge_limit?.current_limit;
  const packDischarge = bms.discharge_limit?.current_limit;
  const packText = (!packCharge || packCharge.value_a == null) &&
    (!packDischarge || packDischarge.value_a == null)
    ? "—" : `Charge ${currentLimitText(packCharge)} · Discharge ${currentLimitText(packDischarge)}`;
  const watchdogConfigText = watchdogConfigurationText(payload);
  const values = {
    overall_status: [readinessHuman(payload.overall_status), false],
    selected_inverter: [payload.device_name || payload.device_id || "—", false],
    control_authority: ["Read-only monitoring · physical control locked", false],
    operating_mode: [modeText, mode.value == null],
    operating_state: [stateTextValue, stateInfo.value == null],
    bms_charge_permission: [statusWord(bms.charge_permission?.status), bms.charge_permission?.status !== "permitted"],
    bms_discharge_permission: [statusWord(bms.discharge_permission?.status), bms.discharge_permission?.status !== "permitted"],
    bms_communication_status: [statusWord(bms.communication_status?.status), bms.communication_status?.status !== "confirmed_ok"],
    configured_battery_limits: [configuredText, configuredText === "—"],
    pack_current_limits: [packText, packText === "—"],
    dynamic_charge_limit: [limitText(payload.dynamic_power_limits?.charge), !(payload.dynamic_power_limits?.charge?.usable_for_control)],
    dynamic_discharge_limit: [limitText(payload.dynamic_power_limits?.discharge), !(payload.dynamic_power_limits?.discharge?.usable_for_control)],
    fault_status: [FAULT_STATUS_LABELS[payload.fault_status?.status] || statusWord(payload.fault_status?.status), payload.fault_status?.status !== "confirmed_fault_free"],
    bms_alarm_status: [BMS_ALARM_LABELS[payload.bms_alarm_status?.status] || statusWord(payload.bms_alarm_status?.status), payload.bms_alarm_status?.status !== "confirmed_clear"],
    measurement_freshness: [`${counts.control_usable} control-fresh · ${counts.stale} stale · ${counts.unknown} unknown · ${counts.unsupported} unsupported`, counts.control_usable === 0],
    communication_ownership: [statusWord(payload.control_ownership?.status), !payload.control_ownership?.exclusive_control_ownership],
    register_capabilities: [capabilityParts.join(" · ") || "—", !(capability.remote1_mask?.all_required_supported && capability.remote3_mask?.all_required_supported)],
    watchdog: [statusWord(payload.watchdog?.status), payload.watchdog?.status !== "verified"],
    watchdog_configuration: [watchdogConfigText, watchdogConfigText === "—"],
    restoration_plan: [statusWord(payload.restoration_plan?.status), payload.restoration_plan?.status !== "verified"],
    write_authorization: ["Not granted — physical control locked", true],
  };
  for (const [key, node] of e.readinessFields) {
    const [text, unavailable] = values[key] || ["—", true];
    let title = "";
    if (key === "dynamic_charge_limit" || key === "dynamic_discharge_limit") {
      const item = key === "dynamic_charge_limit"
        ? payload.dynamic_power_limits?.charge : payload.dynamic_power_limits?.discharge;
      title = [...(item?.reasons || []), item?.derived_candidate?.validation_status || ""]
        .filter(Boolean).join(" · ");
    } else if (key === "overall_status") {
      title = (payload.readiness_reasons || []).join(", ");
    } else if (key === "measurement_freshness") {
      title = `Control max-age policy: ${counts.control_usable} usable; ${counts.stale} stale; ${counts.unknown} unknown; ${counts.unsupported} unsupported`;
    }
    setField(node, text, {unavailable, title});
    if (key === "overall_status") {
      const kind = payload.overall_status === "READY" ? "valid" :
        String(payload.overall_status || "unknown").toLowerCase();
      if (node.dataset.kind !== kind) node.dataset.kind = kind;
    }
  }
  const blockers = payload.blockers || [];
  const blockerText = blockers.length
    ? "Blockers: " + blockers.map(item => `${item.code} (${item.status})`).join(" · ")
    : "No technical control-readiness blockers reported (physical control remains locked).";
  sameText(e.readinessBlockers, blockerText);
  e.readinessBlockers.title = blockers.map(item => `${item.code}: ${item.detail}`).join("\n");
  if (e.readinessDetailsBody) sameText(e.readinessDetailsBody, readinessDetailsText(payload));
  const updated = state.readinessUpdatedAt ? formatTimestamp(state.readinessUpdatedAt) : "—";
  sameText(e.readinessState, state.readinessError
    ? `Temporary API failure — showing last valid control readiness from ${updated}`
    : `Read-only readiness from persisted evidence · ${updated} · technical readiness is not write authorization`);
  e.readinessState.title = timestampTitle(state.readinessUpdatedAt);
}

async function refreshReadiness() {
  if (!state.active || !state.deviceId || state.inFlight.readiness) return;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight.readiness = true;
  const controller = new AbortController();
  state.controllers.readiness = controller;
  try {
    const data = await controlReadiness(deviceId, controller.signal);
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    if (!data || data.device_id !== deviceId ||
        typeof data.overall_status !== "string") {
      throw new Error("Invalid or mismatched control readiness response");
    }
    state.readiness = data;
    state.readinessDeviceId = deviceId;
    state.readinessUpdatedAt = new Date().toISOString();
    state.readinessError = false;
    renderReadiness();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.readinessError = true;
    renderReadiness();
  } finally {
    if (state.controllers.readiness === controller) {
      state.inFlight.readiness = false;
      state.controllers.readiness = null;
    }
  }
}


function controlMetricValue(payload, key) {
  const computed = payload?.live?.computed || {};
  if (computed[key] !== null && computed[key] !== undefined) return computed[key];
  const normalized = payload?.live?.normalized?.[key];
  return normalized?.value ?? null;
}

function controlRawText(payload, key) {
  const raw = payload?.live?.raw?.[key];
  if (!raw) return "derived / unavailable";
  const words = Array.isArray(raw.raw_words) ? raw.raw_words.join(", ") : "—";
  const address = raw.raw_address != null ? `0x${Number(raw.raw_address).toString(16).toUpperCase()}` : "—";
  const observed = raw.observed_at ? formatTimestamp(raw.observed_at) : "—";
  return `raw ${words} @ ${address} · ${observed}`;
}

function ensureControlLiveRows() {
  const body = state.elements.controlLiveBody;
  if (!body) return;
  for (const [key, labelText, unit] of CONTROL_LIVE_FIELDS) {
    let entry = state.controlLiveRows.get(key);
    if (!entry) {
      const row = el("tr", {dataset: {controlLive: key}});
      const label = el("td", {}, labelText);
      const live = el("td", {className: "numeric"});
      const delta = el("td", {className: "numeric"});
      const raw = el("td", {className: "ems-control-raw-cell"});
      row.append(label, live, delta, raw);
      body.append(row);
      entry = {row, label, live, delta, raw};
      state.controlLiveRows.set(key, entry);
    }
    sameText(entry.label, labelText);
    entry.unit = unit;
  }
}

function renderControlLive(payload) {
  ensureControlLiveRows();
  if (!payload) return;
  const baseline = payload.session?.baseline_metrics || {};
  for (const [key, labelText, unit] of CONTROL_LIVE_FIELDS) {
    const entry = state.controlLiveRows.get(key);
    if (!entry) continue;
    const value = controlMetricValue(payload, key);
    const numeric = value !== null && value !== undefined && Number.isFinite(Number(value));
    const text = numeric ? `${display(Number(value), key, unit, true)}` : "—";
    sameText(entry.live, text);
    entry.live.classList.toggle("unavailable", !numeric);
    const base = baseline[key];
    let deltaText = "—";
    if (numeric && base !== null && base !== undefined && Number.isFinite(Number(base))) {
      const delta = Number(value) - Number(base);
      deltaText = `${delta >= 0 ? "+" : ""}${display(delta, key, unit, true)}`;
    }
    sameText(entry.delta, deltaText);
    entry.delta.classList.toggle("unavailable", deltaText === "—");
    const rawText = controlRawText(payload, key);
    sameText(entry.raw, rawText);
    entry.raw.title = rawText;
    entry.live.title = `${text} · ${unit} · observed ${payload.live?.timestamp || "—"}`;
  }
}

function controlInputForParameter(spec, value) {
  if (!spec.proposal_editable) return el("span", {className: "ems-control-readonly"}, "Read-only");
  if (spec.proposal_kind === "select") {
    const select = el("select", {});
    for (const choice of spec.choices || []) {
      select.append(el("option", {value: String(choice.value)}, choice.label));
    }
    select.value = value === null || value === undefined ? "" : String(value);
    return select;
  }
  const input = el("input", {type: "number", step: "1", inputmode: "numeric"});
  input.value = value === null || value === undefined ? "" : String(value);
  return input;
}

async function submitControlProposal(key, rawValue) {
  if (state.updatingControlInputs || !state.deviceId) return;
  const text = String(rawValue ?? "").trim();
  const value = Number(text);
  if (!text || !Number.isInteger(value)) {
    state.controlMessage = `Proposal rejected: ${key} must be an integer`;
    renderControl();
    return;
  }
  state.controlBusy = true;
  renderControl();
  try {
    const result = await interactiveControlPropose(state.deviceId, {[key]: value});
    if (result.state) {
      state.control = result.state;
      state.controlDeviceId = state.deviceId;
      state.controlUpdatedAt = new Date().toISOString();
      state.controlError = false;
    }
    state.controlMessage = result.request_status === "success"
      ? "Proposal updated — no physical command transmitted."
      : `Proposal rejected: ${result.error_message || result.error_category}`;
  } catch (error) {
    state.controlMessage = `Proposal failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    renderControl();
  }
}

async function submitChargingWindow(rawValue) {
  if (state.updatingControlInputs || state.controlBusy || !state.deviceId) return;
  const value = Number(String(rawValue ?? "").trim());
  if (!Number.isInteger(value) || value <= 0) {
    state.controlMessage = "Proposal rejected: select a prepared charging window";
    renderControl();
    return;
  }
  state.controlBusy = true;
  renderControl();
  try {
    const result = await interactiveControlPropose(
      state.deviceId, {gdes_w: 0, blo_w: 0, bup_w: value});
    if (result.state) {
      state.control = result.state;
      state.controlDeviceId = state.deviceId;
      state.controlUpdatedAt = new Date().toISOString();
      state.controlError = false;
    }
    state.controlMessage = result.request_status === "success"
      ? `Proposal updated: 0/0/${value} W — no physical command transmitted.`
      : `Proposal rejected: ${result.error_message || result.error_category}`;
  } catch (error) {
    state.controlMessage = `Proposal failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    renderControl();
  }
}

function renderChargingWindow(payload, active, busy) {
  const select = state.elements.controlChargingWindowSelect;
  const status = state.elements.controlChargingWindowState;
  if (!select || !status) return;
  const config = payload.passive_charging_windows || {};
  const windows = Array.isArray(config.windows) ? config.windows : [];
  const signature = JSON.stringify(windows);
  if (state.controlChargingSignature !== signature) {
    select.replaceChildren();
    select.append(el("option", {value: ""}, "Custom / not a prepared window"));
    for (const window of windows) {
      select.append(el("option", {value: String(window.bup_w)},
        window.label || `0/0/${window.bup_w} W`));
    }
    state.controlChargingSignature = signature;
  }
  const proposed = payload.session?.proposed_values || {};
  const match = windows.find(window =>
    proposed.gdes_w === window.gdes_w &&
    proposed.blo_w === window.blo_w &&
    proposed.bup_w === window.bup_w);
  select.value = match ? String(match.bup_w) : "";
  select.disabled = !active || busy;
  const range = `${config.reviewed_bup_min_w ?? 0}..${config.reviewed_bup_max_w ?? 400} W`;
  sameText(status, match
    ? `Selected ${match.label} · reviewed Bup ${range} · proposal only`
    : `Select a prepared window · reviewed Bup ${range} · proposal only`);
  status.title = config.note || "";
  select.title = config.note || "";
}

function applyControlResultState(result, deviceId) {
  if (result?.state) {
    state.control = result.state;
    state.controlDeviceId = deviceId;
    state.controlUpdatedAt = new Date().toISOString();
    state.controlError = false;
  }
}

function formatRemainingSeconds(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const seconds = Math.max(0, Math.round(Number(value)));
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${String(seconds % 60).padStart(2, "0")}s`;
}

function formatReadbackSummary(result) {
  const readback = result?.readback || {};
  const value = readback.decoded !== undefined ? readback.decoded : readback.value;
  return `0x${Number(readback.register_address || 0).toString(16).toUpperCase()} ` +
    `readback=${value === undefined ? "—" : (typeof value === "object" ? JSON.stringify(value) : value)} ` +
    `match=${readback.match} · ${readback.observed_at || "—"}`;
}

async function runManualPhysicalSequence(values, label) {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const deviceId = state.deviceId;
  state.controlBusy = true;
  state.controlMessage = `Manual ${label}: proposing and reviewing…`;
  renderControl();
  try {
    const proposed = await interactiveControlPropose(deviceId, values);
    applyControlResultState(proposed, deviceId);
    if (proposed.request_status !== "success") {
      state.controlMessage = `Manual ${label} proposal refused: ` +
        `${proposed.error_message || proposed.error_category || "validation failed"}`;
      return;
    }
    const reviewed = await interactiveControlReview(deviceId);
    applyControlResultState(reviewed, deviceId);
    if (reviewed.review?.executable !== true) {
      state.controlMessage = `Manual ${label} review not executable: ` +
        `${reviewed.review?.status || "review only"}`;
      return;
    }
    const applied = await interactiveControlApply(deviceId);
    applyControlResultState(applied, deviceId);
    if (applied.request_status === "success" && applied.physical_transmission === true) {
      state.manualBupDraft = null;
      state.manualModeDraft = null;
      state.controlMessage = `Manual ${label} verified: ${formatReadbackSummary(applied)}`;
    } else {
      const blockers = (applied.blockers || []).map(item => item.code).filter(Boolean);
      state.controlMessage = `Manual ${label} not applied: ` +
        `${applied.status || applied.error_category || "restricted"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
    }
  } catch (error) {
    state.controlMessage = `Manual ${label} failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    if (state.active && state.deviceId === deviceId) renderControl();
  }
}

async function manualApplyBup() {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const raw = state.manualBupDraft !== null
    ? state.manualBupDraft : Number(state.elements.manualBupNumber?.value ?? 0);
  if (!Number.isInteger(raw) || raw < 0 || raw > 400) {
    state.controlMessage = "Manual Bup rejected: enter an integer within 0–400 W";
    renderControl();
    return;
  }
  await runManualPhysicalSequence({gdes_w: 0, blo_w: 0, bup_w: raw},
    `Bup ${raw} W`);
}

async function manualApplyMode() {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const raw = state.manualModeDraft !== null
    ? state.manualModeDraft : Number(state.elements.manualModeSelect?.value ?? 0);
  if (![0, 3].includes(raw)) {
    state.controlMessage = "Manual mode rejected: select Self-use 0 or Passive 3";
    renderControl();
    return;
  }
  await runManualPhysicalSequence({energy_storage_mode: raw},
    raw === 3 ? "Mode 3 · Passive" : "Mode 0 · Self-use");
}

async function manualRestoreOriginal() {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const deviceId = state.deviceId;
  state.controlBusy = true;
  state.controlMessage = "Manual restore: restoring original schedule and mode…";
  renderControl();
  try {
    const result = await interactiveControlRestore(deviceId);
    applyControlResultState(result, deviceId);
    if (result.request_status === "success") {
      state.controlMessage = `Restoration ${result.status || "verified"}` +
        (result.restoration_verified ? " · complete restoration verified" : "") +
        (result.readback ? ` · ${formatReadbackSummary(result)}` : "");
      state.manualBupDraft = null;
      state.manualModeDraft = null;
    } else {
      const blockers = (result.blockers || []).map(item => item.code).filter(Boolean);
      state.controlMessage = `Manual restore refused: ` +
        `${result.status || result.error_category || "failure"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
    }
  } catch (error) {
    state.controlMessage = `Manual restore failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    if (state.active && state.deviceId === deviceId) renderControl();
  }
}

async function saveResearchEnvelope(recaptureBaseline) {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const deviceId = state.deviceId;
  const payload = {};
  for (const [key, input] of Object.entries(state.elements.manualCriteriaInputs || {})) {
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      state.controlMessage = "Grid-import criteria rejected: " +
        `${key} must be a finite number`;
      renderControl();
      return;
    }
    payload[key] = value;
  }
  if (recaptureBaseline) payload.recapture_baseline = true;
  state.controlBusy = true;
  state.controlMessage = recaptureBaseline
    ? "Updating criteria and recapturing live PCC baseline…"
    : "Updating bounded grid-import criteria…";
  renderControl();
  try {
    const result = await interactiveControlResearchEnvelope(deviceId, payload);
    applyControlResultState(result, deviceId);
    if (result.request_status === "success") {
      state.manualCriteriaDirty = false;
      state.controlMessage = recaptureBaseline
        ? "Baseline recaptured and bounded grid-import criteria updated."
        : "Bounded grid-import criteria updated inside session envelope.";
    } else {
      state.controlMessage = `Criteria update refused: ` +
        `${result.error_message || result.error_category || "invalid request"}`;
    }
  } catch (error) {
    state.controlMessage = `Criteria update failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    if (state.active && state.deviceId === deviceId) renderControl();
  }
}

function renderManualResearch(payload, session, active, busy) {
  const e = state.elements;
  if (!e.manualStatus) return;
  const manual = payload?.manual_research || null;
  const authorization = manual?.authorization || {};
  const canSession = Boolean(payload?.control_allowed);
  if (!session) {
    state.manualBupDraft = null;
    state.manualModeDraft = null;
    state.manualCriteriaDirty = false;
  }
  const authorized = Boolean(manual?.physical_write_authorized &&
    authorization.session_authorization_bound !== false);
  const canControl = Boolean(payload && active && authorized && !busy);
  sameText(e.manualMessage, state.controlMessage || "");
  if (!manual) {
    sameText(e.manualStatus, "No manual research state available.");
    sameText(e.manualAuthorization, "—");
    sameText(e.manualBudget, "—");
    sameText(e.manualAcquisition, "—");
    sameText(e.manualEnergy, "—");
    sameText(e.manualGridEvaluation, "—");
    sameText(e.manualRestorationState, "—");
    for (const key of ["manualSessionStart", "manualRestore", "manualSessionEnd",
                       "manualModeSelect", "manualModeApply", "manualBupSlider",
                       "manualBupNumber", "manualBupApply", "manualCriteriaSave",
                       "manualBaselineRecapture"]) {
      if (e[key]) e[key].disabled = true;
    }
    return;
  }
  sameText(e.manualStatus, payload.session
    ? `Research session active · ${payload.session.operator || "operator"} · ` +
      `${payload.session.experiment_id || "experiment"}`
    : "No active research session — request an authorized session to enable manual control.");
  if (authorization.granted) {
    sameText(e.manualAuthorization,
      `Physical authorization ACTIVE · ID ${authorization.authorization_id || "—"} · ` +
      `remaining ${formatRemainingSeconds(authorization.remaining_s)} · ` +
      `expires ${formatTimestamp(authorization.expires_at)}`);
    sameText(e.manualBudget,
      `Command budget ${authorization.commands_used}/${authorization.max_commands} used · ` +
      `${authorization.commands_remaining} remaining (including restoration) · ` +
      `session remaining ${formatRemainingSeconds(authorization.session_remaining_s)} / ` +
      `${authorization.session_duration_limit_s || "—"} s`);
  } else {
    sameText(e.manualAuthorization, authorization.error ||
      "No short-lived owner-only physical authorization file present — apply actions disabled.");
    sameText(e.manualBudget, "No physical command budget available without authorization.");
  }
  const hold = manual.continuous_acquisition || {};
  sameText(e.manualAcquisition, hold.active
    ? `Continuous deadline-aware acquisition ACTIVE · remaining ` +
      `${formatRemainingSeconds(hold.remaining_s)} · reason ${hold.reason || "research_session"}`
    : `Continuous deadline-aware acquisition INACTIVE` +
      (hold.available ? " · will start with authorized session" : " · acquisition worker unavailable"));
  e.manualAcquisition.dataset.active = String(Boolean(hold.active));
  if (session) {
    sameText(e.manualSessionStart, "Session active");
  } else {
    sameText(e.manualSessionStart, "Request authorized research session");
  }
  e.manualSessionStart.disabled = busy || active || !canSession;
  e.manualSessionEnd.disabled = busy || !active;
  const restoration = manual.restoration || {};
  e.manualRestore.disabled = busy || !active || !authorized ||
    !restoration.restore_available;
  const mode = manual.mode_control || {};
  const modeValue = state.manualModeDraft !== null ? state.manualModeDraft
    : (mode.current_verified_mode ?? 0);
  for (const option of e.manualModeSelect.options || []) {
    if (["0", "3"].includes(option.value)) option.disabled = false;
  }
  e.manualModeSelect.value = String([0, 3].includes(Number(modeValue)) ? Number(modeValue) : 0);
  e.manualModeSelect.disabled = !canControl;
  e.manualModeApply.disabled = !canControl;
  const actualMode = manual.live?.values?.energy_management_mode;
  sameText(e.manualModeReadback,
    `Physical mode ${actualMode ?? "—"} · verified setting ` +
    `${mode.current_verified_mode ?? "—"} · options 0 Self-use / 3 Passive`);
  const bup = manual.bup_control || {};
  const maxBup = Number.isFinite(Number(bup.max_w)) ? Number(bup.max_w) : 400;
  e.manualBupSlider.min = "0";
  e.manualBupSlider.max = String(maxBup);
  e.manualBupNumber.min = "0";
  e.manualBupNumber.max = String(maxBup);
  const draft = state.manualBupDraft !== null ? state.manualBupDraft
    : (bup.current_verified_bup_w ?? 0);
  const clamped = Math.min(maxBup, Math.max(0, Number(draft) || 0));
  state.updatingControlInputs = true;
  e.manualBupSlider.value = String(Math.round(clamped));
  e.manualBupNumber.value = String(clamped);
  state.updatingControlInputs = false;
  e.manualBupSlider.disabled = !canControl;
  e.manualBupNumber.disabled = !canControl;
  e.manualBupApply.disabled = !canControl;
  const lastApply = session?.last_apply || {};
  sameText(e.manualBupReadback,
    `Verified Bup ${bup.current_verified_bup_w ?? "—"} W · ` +
    (lastApply.readback ? formatReadbackSummary(lastApply) : "no applied readback yet"));
  const liveValues = manual.live?.values || {};
  const units = {dc_bus_voltage_v: "V"};
  for (const key of (e.manualLiveFields?.keys?.() || [])) {
    const node = e.manualLiveFields.get(key);
    if (!node) continue;
    const value = liveValues[key];
    const unit = key.endsWith("_w") ? "W" : (units[key] || "");
    sameText(node, display(value, key, unit, true));
    node.classList.toggle("unavailable", value === null || value === undefined);
  }
  const energy = manual.integrated_energy || {};
  const energyText = (item) => {
    if (!item) return "—";
    const wh = item.energy_wh || {};
    const fmt = value => value === null || value === undefined
      ? "—" : `${Number(value).toFixed(4)} Wh`;
    return `duration ${item.duration_s || 0}s (${item.sample_count || 0} samples): ` +
      `battery charge ${fmt(wh.battery_charge_power_w)}, ` +
      `PV ${fmt(wh.pv_power_w)}, grid import ${fmt(wh.grid_import_power_w)}, ` +
      `export ${fmt(wh.grid_export_power_w)}, ` +
      `inverter AC ${fmt(wh.inverter_ac_power_w)}, load ${fmt(wh.load_power_w)}`;
  };
  sameText(e.manualEnergy,
    `Session integrated — ${energyText(energy.session)}\n` +
    `Current setting integrated — ${energyText(energy.current_setting)}`);
  const criteria = manual.grid_import_criteria || {};
  const envelope = criteria.envelope || {};
  const evaluation = criteria.evaluation || {};
  if (!state.manualCriteriaDirty) {
    state.updatingControlInputs = true;
    for (const [key, input] of Object.entries(e.manualCriteriaInputs || {})) {
      if (envelope[key] !== undefined) input.value = String(envelope[key]);
      const limits = envelope.hard_limits?.[key] || {};
      if (limits.min !== undefined) input.min = String(limits.min);
      if (limits.max !== undefined) input.max = String(limits.max);
      input.title = `Bounded session envelope: ${limits.min ?? "—"}..${limits.max ?? "—"} ${limits.unit || ""}`;
    }
    state.updatingControlInputs = false;
  }
  e.manualCriteriaSave.disabled = !active || busy;
  e.manualBaselineRecapture.disabled = !active || busy;
  if (evaluation.thresholds) {
    const thresholds = evaluation.thresholds;
    const current = evaluation.current || {};
    sameText(e.manualGridEvaluation,
      `Grid-import criteria: ${evaluation.breach ? "BREACH — STOP/ABORT" : "OK"} · ` +
      `limits total ≤ ${thresholds.total_import_w} W, phases ≤ ` +
      `${JSON.stringify(thresholds.phase_import_w)} W, rolling total ≤ ` +
      `${thresholds.rolling_total_import_w} W, rolling phases ≤ ` +
      `${JSON.stringify(thresholds.rolling_phase_import_w)} W, window import ≤ ` +
      `${thresholds.window_import_energy_wh} Wh · current total ${current.pcc_total_w ?? "—"} W, ` +
      `phases ${JSON.stringify(current.pcc_phase_w || [])} W, window import ` +
      `${current.window_grid_import_wh} Wh` +
      (evaluation.breaches?.length ? ` · ${evaluation.breaches.map(b => b.detail).join("; ")}` : ""));
    e.manualGridEvaluation.dataset.breach = String(Boolean(evaluation.breach));
  } else {
    sameText(e.manualGridEvaluation, criteria.note || "No active criteria evaluation.");
  }
  const breachBlockedIncrease = Boolean(
    manual.grid_import_criteria?.evaluation?.breach &&
    Number(draft) > Number(bup.current_verified_bup_w ?? 0));
  e.manualBupApply.disabled = !canControl || breachBlockedIncrease;
  e.manualBupApply.title = breachBlockedIncrease
    ? "Grid-import abort criteria breached: reduce Bup or restore original configuration"
    : "";
  sameText(e.manualRestorationState,
    restoration.required
      ? `Restoration required · differences ${JSON.stringify(restoration.differences)}` +
        (restoration.last_restore_status ? ` · last restore ${restoration.last_restore_status}` : "")
      : `Original configuration verified restored` +
        (restoration.last_restore_status ? ` · last restore ${restoration.last_restore_status}` : ""));
}

function ensureControlParameterRows(payload) {
  const body = state.elements.controlParamBody;
  if (!body || !payload) return;
  for (const spec of payload.parameters || []) {
    let entry = state.controlRows.get(spec.key);
    if (!entry) {
      const row = el("tr", {dataset: {controlParameter: spec.key}});
      const name = el("td", {});
      const actual = el("td", {});
      const proposedCell = el("td", {});
      const control = controlInputForParameter(spec, spec.proposed_value);
      const unit = el("td", {});
      const range = el("td", {});
      const availability = el("td", {});
      const badge = el("span", {className: "ems-badge"}, "—");
      const restriction = el("div", {className: "ems-control-restriction"});
      availability.append(badge, restriction);
      const readback = el("td", {});
      proposedCell.append(control);
      row.append(name, actual, proposedCell, unit, range, availability, readback);
      body.append(row);
      entry = {row, name, actual, proposedCell, control, unit, range,
               availability, badge, restriction, readback, key: spec.key};
      if (spec.proposal_editable) {
        const handler = () => submitControlProposal(spec.key, control.value);
        control.addEventListener("change", handler);
      }
      state.controlRows.set(spec.key, entry);
    }
    const active = Boolean(payload.session_active);
    sameText(entry.name, `${spec.label} · ${spec.register}`);
    entry.name.title = `${spec.data_type} · ${spec.evidence_source}`;
    const actualValue = spec.actual_physical_value;
    const actualText = actualValue === null || actualValue === undefined
      ? "—" : `${actualValue} ${spec.unit}`;
    sameText(entry.actual, actualText);
    entry.actual.title = `raw ${JSON.stringify(spec.actual_raw_words)} (${(spec.actual_raw_hex || []).join(" ") || "—"}) · observed ${spec.actual_observed_at || "—"} · ${spec.actual_source || "—"} · ${spec.actual_semantic_status || "—"}`;
    entry.actual.classList.toggle("unavailable", actualText === "—");
    sameText(entry.unit, `${spec.unit} · ${spec.sign_convention}`);
    entry.unit.title = spec.sign_convention;
    const dRange = spec.documented_range || {};
    sameText(entry.range, `${dRange.min ?? "—"} … ${dRange.max ?? "—"} · ${spec.range_evidence}`);
    entry.range.title = `${spec.evidence_source} · ${spec.range_evidence}`;
    const availability = spec.command_availability || {};
    const badgeText = spec.read_only ? "Read-only" : "Restricted · prep only";
    updateBadge(entry.badge, badgeText, spec.read_only ? "unavailable" : "analysis_only",
      spec.restriction || "");
    sameText(entry.restriction, spec.restriction || "—");
    entry.restriction.title = spec.restriction || "";
    const rb = spec.latest_verified_readback || {};
    const rbText = rb.value === null || rb.value === undefined
      ? "—" : `${rb.value} ${spec.unit} · ${formatTimestamp(rb.observed_at)}`;
    sameText(entry.readback, rbText);
    entry.readback.title = `raw ${JSON.stringify(rb.raw_words)} (${(rb.raw_hex || []).join(" ") || "—"}) · ${rb.source || "—"} · ${rb.freshness_note || ""}`;
    entry.readback.classList.toggle("unavailable", rbText === "—");
    if (spec.proposal_editable) {
      const control = entry.control;
      const disabled = !active || state.controlBusy;
      if ("disabled" in control) control.disabled = disabled;
      control.title = spec.restriction || "";
      state.updatingControlInputs = true;
      const desired = spec.proposed_value === null || spec.proposed_value === undefined
        ? "" : String(spec.proposed_value);
      if (control.value !== desired) control.value = desired;
      if (control.tagName === "INPUT") {
        const pRange = spec.proposal_bounds || {};
        control.min = String(pRange.min ?? dRange.min ?? "");
        control.max = String(pRange.max ?? dRange.max ?? "");
      }
      state.updatingControlInputs = false;
    }
  }
}

function acActualText(value, unit, rawHex, observedAt) {
  if (value === null || value === undefined) return "—";
  const raw = Array.isArray(rawHex) && rawHex.length ? ` · raw ${rawHex.join(" ")}` : "";
  const observed = observedAt ? ` · ${formatTimestamp(observedAt)}` : "";
  return `${value} ${unit || ""}${raw}${observed}`.trim();
}

function acAvailabilityLabel(spec) {
  const status = spec.command_availability?.status || "read_only";
  if (status === "restricted_preparation_only") return "Restricted · prep only";
  if (status === "read_only_missing_readback_or_mask_unsupported") return "Read-only · unavailable";
  return "Read-only";
}

function renderAcPowerRegulation(payload) {
  const body = state.elements.acRegulationBody;
  if (!body || !payload) return;
  const active = Boolean(payload.session_active);
  const busy = Boolean(state.controlBusy);
  for (const spec of payload.ac_power_regulation || []) {
    let entry = state.controlAcRows.get(spec.key);
    if (!entry) {
      const row = el("tr", {dataset: {acParameter: spec.key}});
      const name = el("td", {});
      const ari = el("td", {className: "ems-control-ac-actual"});
      const labor = el("td", {className: "ems-control-ac-actual"});
      const meaning = el("td", {className: "ems-control-meaning"});
      const proposalCell = el("td", {});
      const availability = el("td", {});
      const badge = el("span", {className: "ems-badge"}, "—");
      const restriction = el("div", {className: "ems-control-restriction"});
      availability.append(badge, restriction);
      row.append(name, ari, labor, meaning, proposalCell, availability);
      body.append(row);
      entry = {row, name, ari, labor, meaning, proposalCell, availability,
               badge, restriction, control: null, key: spec.key,
               proposalEditable: Boolean(spec.proposal_editable)};
      state.controlAcRows.set(spec.key, entry);
    }
    sameText(entry.name, `${spec.label} · ${spec.register}`);
    entry.name.title = `${spec.data_type} · ${spec.evidence_source}`;
    const ariText = acActualText(spec.ari_actual_physical_value, spec.unit,
      spec.ari_actual_raw_hex, spec.ari_actual_observed_at);
    sameText(entry.ari, ariText);
    entry.ari.classList.toggle("unavailable", ariText === "—");
    entry.ari.title = `ARI actual: ${ariText} · ${spec.firmware_applicability}`;
    const laborText = acActualText(spec.labor_actual_physical_value, spec.unit,
      spec.labor_actual_raw_hex, spec.labor_actual_observed_at);
    sameText(entry.labor, laborText);
    entry.labor.classList.toggle("unavailable", laborText === "—");
    entry.labor.title = `Labor actual: ${laborText} · reference only`;
    const range = spec.documented_range || {};
    const rangeText = `${range.min ?? "—"} … ${range.max ?? "—"} ${spec.unit || ""}`.trim();
    const mask = spec.capability_mask || {};
    const maskText = mask.name
      ? `${mask.name}@${mask.address_hex}: ${mask.status}${mask.supported === true ? " (supported)" : ""}`
      : "no register / no mask";
    const meaningText = `${spec.documented_meaning} | Range: ${rangeText} | Evidence: ${spec.evidence_source} | Mask: ${maskText} | Firmware: ${spec.firmware_applicability}`;
    sameText(entry.meaning, meaningText);
    entry.meaning.title = meaningText;

    const editable = Boolean(spec.proposal_editable);
    if (!editable) {
      sameText(entry.proposalCell, "Read-only");
      entry.proposalCell.className = "ems-control-readonly";
    } else {
      if (!entry.control) {
        entry.control = controlInputForParameter(spec, spec.proposed_value);
        if (spec.proposal_kind === "integer") {
          entry.control.step = String(spec.proposal_bounds?.step ?? 1);
        }
        const handler = () => submitControlProposal(spec.key, entry.control.value);
        entry.control.addEventListener("change", handler);
        entry.proposalCell.append(entry.control);
      }
      const bounds = spec.proposal_bounds || {};
      state.updatingControlInputs = true;
      const desired = spec.proposed_value === null || spec.proposed_value === undefined
        ? "" : String(spec.proposed_value);
      if (entry.control.value !== desired) entry.control.value = desired;
      if (entry.control.tagName === "INPUT") {
        entry.control.min = String(bounds.min ?? "");
        entry.control.max = String(bounds.max ?? "");
        entry.control.step = String(bounds.step ?? 1);
      }
      state.updatingControlInputs = false;
      const disabled = !active || busy;
      if ("disabled" in entry.control) entry.control.disabled = disabled;
      entry.control.title = `${spec.restriction} | ${bounds.note || ""}`;
      entry.proposalCell.className = "";
    }
    updateBadge(entry.badge, acAvailabilityLabel(spec),
      editable ? "analysis_only" : "unavailable",
      spec.restriction || "");
    sameText(entry.restriction, spec.restriction || "—");
    entry.restriction.title = spec.restriction || "";
  }
  sameText(state.elements.acRegulationNote, payload.ac_power_regulation_note || "");
}

function renderCommandReadiness(payload) {
  const node = state.elements.controlReadinessBody;
  if (!node) return;
  if (!payload) {
    sameText(node, "Loading command-specific readiness…");
    return;
  }
  const lines = ["Command-specific physical commissioning readiness (all physical execution disabled):"];
  for (const category of payload.command_readiness || []) {
    lines.push("", `${category.label} [${category.category}] · status=${category.status} · physical_executable=${category.physical_executable}`);
    lines.push(`  registers: ${(category.registers || []).join("; ")}`);
    lines.push(`  applicable blockers: ${(category.applicable_blocker_codes || []).join(", ") || "(none)"}`);
    for (const item of category.conditional_blockers || [])
      lines.push(`  conditional blocker: ${item.code} — ${item.when}`);
    for (const item of category.resolved_prerequisites || [])
      lines.push(`  resolved/known: ${item}`);
    for (const item of category.missing_evidence || [])
      lines.push(`  missing evidence: ${item}`);
    if (category.notes) lines.push(`  note: ${category.notes}`);
  }
  sameText(node, lines.join("\n"));
}

function renderControl() {
  if (!state.mounted) return;
  const e = state.elements;
  if (!e.controlBanner) return;
  const payload = state.control && state.controlDeviceId === state.deviceId
    ? state.control : null;
  if (!payload) {
    sameText(e.controlBanner, state.controlError
      ? "Interactive control state temporarily unavailable — showing last valid state"
      : "Physical execution restricted — preparation/review only");
    sameText(e.controlSessionState, state.controlError
      ? "Temporary API failure — no interactive control state for selected device yet"
      : "Loading interactive control state…");
    sameText(e.controlMessage, state.controlMessage || "");
    sameText(e.controlReviewBody, "No command reviewed yet.");
    sameText(e.controlRestrictionsBody, "Loading restrictions…");
    if (e.acRegulationNote) sameText(e.acRegulationNote, "Loading AC Power Regulation evidence…");
    renderCommandReadiness(null);
    for (const button of Object.values(e.controlButtonNodes || {})) button.disabled = true;
    if (e.controlChargingWindowSelect) e.controlChargingWindowSelect.disabled = true;
    renderManualResearch(null, null, false, true);
    return;
  }
  const allowed = Boolean(payload.control_allowed);
  const active = Boolean(payload.session_active);
  const session = payload.session;
  const physicalAuthorized = Boolean(payload.physical_write_authorized);
  const allowedCommand = payload.physical_command?.allowed_command || {};
  const authorizedScopes = payload.physical_command?.authorization?.allowed_commands || [];
  const authorizedLabel = authorizedScopes.length > 1
    ? `Exact ${authorizedScopes.length} reviewed physical command scopes`
    : (allowedCommand.register_hex
      ? `Exact ${allowedCommand.register_hex}/${allowedCommand.width || 1} FC16` +
        (allowedCommand.allowed_values?.length
          ? ` {${allowedCommand.allowed_values.join(",")}}` : " authorized")
      : "Exact authorized command");
  sameText(e.controlBanner, !allowed
    ? "Labor reference — physical control forbidden"
    : physicalAuthorized
      ? `${authorizedLabel} owner-authorized — command-specific preflight required; all other commands refused`
      : "Physical execution restricted — preparation/review only (exact blockers below)");
  e.controlBanner.title = payload.control_forbidden_reason ||
    (physicalAuthorized
      ? `Only ${authorizedLabel} can execute; other commands remain prepared-only/refused.`
      : "No physical Modbus write is available; session, proposal, review and audit preparation work.");
  e.controlBanner.dataset.allowed = String(allowed);
  const sessionText = session
    ? `Active session ${session.session_id.slice(0, 8)}… · ${session.status} · operator ${session.operator} · ` +
      `experiment ${session.experiment_id} · snapshot ${session.snapshot_complete ? "captured" : "incomplete"}` +
      (session.snapshot_integrity_sha256 ? ` · sha256 ${session.snapshot_integrity_sha256.slice(0, 12)}…` : "") +
      ` · baseline ${formatTimestamp(session.baseline?.captured_at || session.baseline?.timestamp)}`
    : (allowed ? "No active control session — request a control session to edit proposals."
              : payload.control_forbidden_reason || "Physical control unavailable");
  sameText(e.controlSessionState, sessionText + (state.controlError
    ? " · temporary API failure, showing last valid state" : ""));
  e.controlSessionState.title = session?.audit_session_id
    ? `Audit session ${session.audit_session_id}` : "";
  const busy = state.controlBusy;
  if (e.controlButtonNodes) {
    e.controlButtonNodes.session.disabled = !allowed || active || busy;
    e.controlButtonNodes.review.disabled = !active || busy;
    e.controlButtonNodes.apply.disabled = !active || busy;
    e.controlButtonNodes.restore.disabled = !active || busy;
    e.controlButtonNodes.end.disabled = !active || busy;
  }
  sameText(e.controlMessage, state.controlMessage || (allowed
    ? "Review and apply are preparation/audit only while physical execution is restricted."
    : payload.control_forbidden_reason || ""));
  renderControlLive(payload);
  renderChargingWindow(payload, active, busy);
  renderManualResearch(payload, session, active, busy);
  ensureControlParameterRows(payload);
  renderAcPowerRegulation(payload);
  renderCommandReadiness(payload);
  const lines = [];
  if (session) {
    lines.push(`Session: ${session.session_id} · ${session.status}`);
    lines.push(`Original values: ${JSON.stringify(session.original_values)}`);
    lines.push(`Current verified values: ${JSON.stringify(session.current_verified_values || session.original_values)}`);
    lines.push(`Proposed values: ${JSON.stringify(session.proposed_values)}`);
    lines.push(`Ownership: ${JSON.stringify(session.ownership)}`);
    lines.push(`Authorization: ${JSON.stringify(session.authorization)}`);
    let review = session.last_review;
    if (review) {
      lines.push("", `Review: ${review.status} · ${review.reviewed_at} · commands ${review.command_count} · executable ${review.executable}`);
      if (review.changes && Object.keys(review.changes).length)
        lines.push(`Changes: ${JSON.stringify(review.changes)}`);
      for (const command of review.commands || []) {
        lines.push(`  [${command.width_candidate || "n/a"}] ${command.command_type || "unknown"} ` +
          `0x${Number(command.register_address || 0).toString(16).toUpperCase()}/${command.register_width} ` +
          `raw=${JSON.stringify(command.raw_encoded_words)} ` +
          `firmware_write_applicability=${command.firmware_write_applicability || "unverified"} ` +
          `executable=${command.executable}`);
        if (command.restrictions?.length)
          lines.push(`    restrictions: ${command.restrictions.join(", ")}`);
      }
    } else {
      lines.push("", "Review: not yet requested for this session.");
    }
    if (session.last_apply) {
      lines.push("", `Last apply: ${session.last_apply.status} · executed=${session.last_apply.executed} · physical_transmission=${session.last_apply.physical_transmission}`);
      lines.push(`Message: ${session.last_apply.message || ""}`);
      if (session.last_apply.blockers?.length)
        lines.push(`Blockers: ${session.last_apply.blockers.map(item => item.code).join(", ")}`);
    }
    if (session.last_restore) {
      lines.push("", `Last restore preview: ${session.last_restore.status} · executed=${session.last_restore.executed} · physical_transmission=${session.last_restore.physical_transmission}`);
      if (session.last_restore.message) lines.push(`Message: ${session.last_restore.message}`);
      if (session.last_restore.readback) lines.push(`Readback: ${JSON.stringify(session.last_restore.readback)}`);
      if (session.last_restore.restoration_steps?.length)
        lines.push(`Restoration steps: ${JSON.stringify(session.last_restore.restoration_steps.map(step => ({kind: step.kind, status: step.status, readback: step.readback})))}`);
      if (session.last_restore.recovery_wait)
        lines.push(`Recovery wait: ${JSON.stringify(session.last_restore.recovery_wait)}`);
      lines.push(`Restoration plan: ${JSON.stringify(session.last_restore.restoration_plan)}`);
    } else if (session.restoration_plan_preview) {
      lines.push("", `Restoration plan preview: ${JSON.stringify(session.restoration_plan_preview)}`);
    }
    const notes = payload.confirmations || {};
    if (notes.delta_capacitors)
      lines.push("", `Delta capacitors: ${notes.delta_capacitors}`);
    if (notes.unbalanced_support_0x1038)
      lines.push(`Unbalanced Support: ${notes.unbalanced_support_0x1038}`);
    if (notes.passive_schedule_0x1187)
      lines.push(`Passive scheduling: ${notes.passive_schedule_0x1187}`);
    lines.push(`${notes.battery_charging_while_alarm_bit28_set_note || ""}`);
    if (notes.energy_origin_note) lines.push(`Energy-origin rule: ${notes.energy_origin_note}`);
    if (notes.confirmed_electrical_restrictions?.length)
      lines.push(`Confirmed electrical restrictions: ${notes.confirmed_electrical_restrictions.join(" · ")}`);
  } else {
    lines.push("No active session. Request a control session to capture an immutable original snapshot and begin proposal review.");
  }
  const restrictionLines = ["Restrictions (exact unresolved prerequisites):"];
  for (const item of payload.restrictions || []) {
    const label = (payload.categories || []).find(cat => cat.key === item.category)?.label || item.category;
    restrictionLines.push(`[${label}] ${item.code}: ${item.detail}`);
  }
  if (restrictionLines.length === 1) restrictionLines.push("(none reported)");
  sameText(e.controlRestrictionsBody, restrictionLines.join("\n"));
  sameText(e.controlReviewBody, lines.join("\n"));
}

async function refreshControl() {
  if (!state.active || !state.deviceId || state.inFlight.control) return;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight.control = true;
  const controller = new AbortController();
  state.controllers.control = controller;
  try {
    const data = await interactiveControlState(deviceId, controller.signal);
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    if (!data || data.contract !== "interactive_physical_control_v1" ||
        data.device_id !== deviceId || !Array.isArray(data.parameters)) {
      throw new Error("Invalid or mismatched interactive control response");
    }
    state.control = data;
    state.controlDeviceId = deviceId;
    state.controlUpdatedAt = new Date().toISOString();
    state.controlError = false;
    renderControl();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.controlError = true;
    renderControl();
  } finally {
    if (state.controllers.control === controller) {
      state.inFlight.control = false;
      state.controllers.control = null;
    }
  }
}

async function runControlAction(action) {
  if (!state.active || !state.deviceId || state.controlBusy) return;
  const deviceId = state.deviceId;
  state.controlBusy = true;
  state.controlMessage = `Control action: ${action}…`;
  renderControl();
  try {
    let result;
    if (action === "session") result = await interactiveControlSession(deviceId);
    else if (action === "review") result = await interactiveControlReview(deviceId);
    else if (action === "apply") result = await interactiveControlApply(deviceId);
    else if (action === "restore") result = await interactiveControlRestore(deviceId);
    else if (action === "end") result = await interactiveControlEnd(deviceId);
    if (result?.state) {
      state.control = result.state;
      state.controlDeviceId = deviceId;
      state.controlUpdatedAt = new Date().toISOString();
      state.controlError = false;
    }
    if (result?.request_status === "success" && action === "end") {
      state.manualBupDraft = null;
      state.manualModeDraft = null;
      state.manualCriteriaDirty = false;
    }
    if (result?.request_status === "success") {
      state.controlMessage = action === "session"
        ? "Control session requested — continuous acquisition hold started; no physical command transmitted."
        : action === "review"
          ? `Command reviewed (${result.review?.status || "reviewed"}) — no physical command transmitted.`
          : action === "end"
            ? "Control session ended; continuous acquisition hold stopped."
            : result?.physical_transmission
              ? `${result.status || `Action ${action} completed`} — ` +
                `${result.readback?.register_address != null ? "0x" + Number(result.readback.register_address).toString(16).toUpperCase() : "register"} ` +
                `readback ${result.readback?.decoded ? JSON.stringify(result.readback.decoded) : result.readback?.value} (match=${result.readback?.match}).`
              : `Action ${action} completed.`;
    } else {
      const blockers = (result?.blockers || []).map(item => item.code).filter(Boolean);
      state.controlMessage = `${result?.error_category || "restricted"}: ` +
        `${result?.status ? result.status + " — " : ""}` +
        `${result?.message || result?.error_message || "action not executed"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
    }
  } catch (error) {
    state.controlMessage = `Control action failed: ${error?.message || error}`;
  } finally {
    state.controlBusy = false;
    if (state.active && state.deviceId === deviceId) renderControl();
  }
}

async function loadDevices(signal = undefined) {
  if (state.devices) return state.devices;
  const result = await registry(signal);
  state.devices = result.devices || [];
  return state.devices;
}

async function refreshStatus() {
  if (!state.active || state.inFlight.status) return;
  const generation = state.generation;
  state.inFlight.status = true;
  const controller = new AbortController();
  state.controllers.status = controller;
  try {
    const status = await emsStatus(controller.signal);
    if (generation !== state.generation) return;
    if (!status || typeof status.enabled !== "boolean") throw new Error("Invalid EMS status response");
    state.status = status;
    state.statusError = false;
    updateEmsVisibility(status);
    renderAuthority();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation) return;
    // Retain previous status and workspace contents, marked stale.
    state.statusError = true;
    renderAuthority();
  } finally {
    if (state.controllers.status === controller) {
      state.inFlight.status = false;
      state.controllers.status = null;
    }
  }
}

async function refreshLatest() {
  if (!state.active || !state.deviceId || state.inFlight.latest) return;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight.latest = true;
  const controller = new AbortController();
  state.controllers.latest = controller;
  try {
    const data = await emsLatest(deviceId, controller.signal, {compact: true});
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    if (!data || data.device_id !== deviceId ||
        !Array.isArray(data.decisions) || !data.metrics) {
      throw new Error("Invalid or mismatched EMS latest response");
    }
    state.latest = data;
    state.latestDeviceId = deviceId;
    state.latestUpdatedAt = data.frame_record?.reference_time || null;
    state.latestError = false;
    renderLatest();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.latestError = true;
    renderLatest();
  } finally {
    if (state.controllers.latest === controller) {
      state.inFlight.latest = false;
      state.controllers.latest = null;
    }
  }
}

async function refreshHistory({reset = false} = {}) {
  if (!state.active || !state.deviceId) return;
  if (state.inFlight.history) {
    state.historyPending = {reset: Boolean(reset || state.historyPending?.reset)};
    renderHistory();
    return;
  }
  const generation = state.generation;
  const deviceId = state.deviceId;
  const rangeSeconds = state.historyRangeSeconds;
  const incremental = !reset && state.historyDeviceId === deviceId &&
    state.historyLastFrameId !== null;
  const end = new Date();
  const start = new Date(end.getTime() - rangeSeconds * 1000);
  const limit = rangeSeconds <= 300 ? 500 : rangeSeconds <= 900 ? 1000 : 2000;
  state.inFlight.history = true;
  const controller = new AbortController();
  state.controllers.history = controller;
  state.historyPending = null;
  state.historyLoading = true;
  renderHistory();
  try {
    const data = await emsHistory(deviceId, start.toISOString(), end.toISOString(), {
      limit, signal: controller.signal,
      afterFrameId: incremental ? state.historyLastFrameId : null,
    });
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    const points = Array.isArray(data?.points) ? data.points : null;
    if (!data || data.device_id !== deviceId || !points) {
      throw new Error("Invalid or mismatched EMS history response");
    }
    if (incremental) {
      const existing = new Map(state.historyPoints.map(point => [point.frame_id, point]));
      for (const point of points) existing.set(point.frame_id, point);
      const startMs = start.getTime();
      state.historyPoints = [...existing.values()]
        .filter(point => Number.isFinite(Date.parse(point.timestamp)) &&
          Date.parse(point.timestamp) >= startMs)
        .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp) ||
          a.frame_id - b.frame_id);
    } else {
      state.historyPoints = points.slice().sort((a, b) =>
        Date.parse(a.timestamp) - Date.parse(b.timestamp) || a.frame_id - b.frame_id);
      state.historyDeviceId = deviceId;
    }
    const frameIds = state.historyPoints.map(point => point.frame_id)
      .filter(Number.isFinite);
    const nextLast = data.last_frame_id ?? (frameIds.length ? Math.max(...frameIds) : null);
    if (incremental && nextLast !== null) state.historyLastFrameId = nextLast;
    else if (nextLast !== null) state.historyLastFrameId = nextLast;
    state.historyLimitReached = Boolean(data.limit_reached);
    if (state.historyPoints.length) {
      const lastPoint = state.historyPoints[state.historyPoints.length - 1];
      state.historyUpdatedAt = lastPoint.timestamp || null;
    }
    state.historySyncedAt = new Date().toISOString();
    state.historyError = false;
    state.historyLoading = false;
    renderHistory();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.historyError = true;
    state.historyLoading = false;
    renderHistory();
  } finally {
    if (state.controllers.history === controller) {
      state.inFlight.history = false;
      state.controllers.history = null;
      if (state.historyPending && state.active && generation === state.generation) {
        const pending = state.historyPending;
        state.historyPending = null;
        refreshHistory(pending);
      }
    }
  }
}

async function refreshComparison() {
  if (!state.active || !state.deviceId || state.inFlight.comparison) return;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight.comparison = true;
  const controller = new AbortController();
  state.controllers.comparison = controller;
  try {
    const devices = await loadDevices(controller.signal);
    if (generation !== state.generation || deviceId !== state.deviceId) return;
    const other = devices.find(device => device.id !== deviceId) ||
      devices.find(device => device.id === deviceId);
    if (!other) {
      state.comparison = {enabled: true, device_a: deviceId, device_b: null,
        metrics: {}, limitations: ["second_device_not_configured"]};
      state.comparisonDeviceId = deviceId;
      state.comparisonError = false;
      state.comparisonUpdatedAt = new Date().toISOString();
      renderComparison();
      return;
    }
    const end = new Date();
    const start = new Date(end.getTime() - Math.max(state.historyRangeSeconds, 900) * 1000);
    const data = await emsComparison(deviceId, other.id,
      start.toISOString(), end.toISOString(), controller.signal);
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    if (!data || data.device_a !== deviceId) {
      throw new Error("Invalid or mismatched EMS comparison response");
    }
    state.comparison = data;
    state.comparisonDeviceId = deviceId;
    state.comparisonError = false;
    state.comparisonUpdatedAt = new Date().toISOString();
    renderComparison();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.comparisonError = true;
    renderComparison();
  } finally {
    if (state.controllers.comparison === controller) {
      state.inFlight.comparison = false;
      state.controllers.comparison = null;
    }
  }
}

function switchDevice(deviceId) {
  for (const name of ["latest", "status", "history", "comparison", "readiness", "control"])
    cancelResource(name);
  state.generation++;
  state.deviceId = deviceId;
  state.deviceName = state.devices?.find(device => device.id === deviceId)?.name || deviceId;
  state.latest = null;
  state.latestDeviceId = null;
  state.latestUpdatedAt = null;
  state.latestError = false;
  state.historyPoints = [];
  state.historyDeviceId = null;
  state.historyLastFrameId = null;
  state.historyUpdatedAt = null;
  state.historySyncedAt = null;
  state.historyError = false;
  state.historyLoading = false;
  state.historyLimitReached = false;
  state.historyPending = null;
  state.comparison = null;
  state.comparisonDeviceId = null;
  state.comparisonError = false;
  state.comparisonUpdatedAt = null;
  state.readiness = null;
  state.readinessDeviceId = null;
  state.readinessUpdatedAt = null;
  state.readinessError = false;
  state.control = null;
  state.controlDeviceId = null;
  state.controlUpdatedAt = null;
  state.controlError = false;
  state.controlMessage = "";
  state.controlReview = null;
  state.controlRestore = null;
  state.manualBupDraft = null;
  state.manualModeDraft = null;
  state.manualCriteriaDirty = false;
  renderPlaceholders();
}

function ensureMounted() {
  const host = document.getElementById("ems-body");
  if (!host) return false;
  state.host = host;
  if (!state.mounted || !host.querySelector('[data-ems-section="status"]')) mountSkeleton();
  return true;
}

export async function loadEmsWorkspace(deviceId) {
  const wasActive = state.active;
  if (!ensureMounted()) return;
  const changed = state.deviceId !== deviceId;
  if (changed) switchDevice(deviceId);
  state.active = true;
  const refreshNow = !wasActive || changed;
  if (refreshNow) startTimers();
  if (!changed) {
    // Stale-while-revalidate on reopen/same device: keep existing populated
    // DOM visible and refresh resources independently.
    renderAuthority();
    renderLatest();
    renderReadiness();
    renderControl();
    renderHistory();
    renderComparison();
  }
  if (refreshNow) {
    refreshStatus();
    refreshLatest();
    refreshReadiness();
    refreshControl();
    refreshHistory({reset: changed || state.historyDeviceId !== deviceId});
    refreshComparison();
  }
}

export function pauseEmsWorkspace() {
  if (!state.active && !Object.values(state.timers).some(timer => timer !== null) &&
      !Object.values(state.controllers).some(controller => controller)) return;
  state.active = false;
  stopTimers();
  for (const name of Object.keys(state.controllers)) cancelResource(name);
  state.historyLoading = false;
  state.historyPending = null;
  state.generation++;
}
