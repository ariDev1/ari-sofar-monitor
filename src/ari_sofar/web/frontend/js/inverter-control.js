// Dedicated Inverter Control workspace: bounded authorized manual operation.
// Reuses the existing interactive-control backend; no new write path exists.
import {
  interactiveControlState, interactiveControlAuthorization,
  interactiveControlAuthorizationRevoke, interactiveControlSession,
  interactiveControlPropose, interactiveControlReview, interactiveControlApply,
  interactiveControlRestore, interactiveControlEnd,
  interactiveControlResearchEnvelope,
  interactiveControlRestorationAuthorization, interactiveControlReconcile,
  interactiveControlEmsTransferPreview, interactiveControlEmsTransfer,
  emsControllerAction,
} from "./api.js";
import {baselineForField, getBaselineState} from "./baseline.js";
import {createRefreshScheduler} from "./refresh-scheduler.js";
import {bindExpandable, setExpandableDevice} from "./expandable-state.js";
import {interactiveControlSummary, clearConditionalCache} from "./api.js";
import {
  mountUnifiedControl, refreshUnifiedControl, setUnifiedControlActive,
  setUnifiedControlDevice, pauseUnifiedControl, setUnifiedRefreshTrigger,
  updateUnifiedManualState, emsManualTransferAvailability,
  authoritativeScheduleReadback, requestControlConfirmation,
  bindControlModalKeyboard, focusControlModal,
  applyMessageSeverity, normalizeMessageSeverity,
} from "./ems-controller.js";
import {ELECTRICAL_CLASSES, electricalPresentation, applyElectricalValue}
  from "./color-semantics.js";
import {
  loadResponseWorkspace, mountResponseCard, pauseResponseWorkspace,
} from "./control-response.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 5000;
let refreshScheduler = null;
const MAX_SAMPLES = 240;
const PASSIVE_REQUIRED_MESSAGE = "Requires verified Passive mode.";
const POLICY_STRICT = "battery_charging_no_additional_grid_import";
const POLICY_CHARACTERIZATION = "inverter_characterization";
const BACKEND_AUTHORIZATION_CONTRACT = "interactive_authorization_v2";

function scopeOptionSelected(element) {
  return Boolean(element && element.getAttribute("aria-pressed") === "true");
}

function setScopeOptionSelected(element, selected) {
  if (!element) return;
  const value = selected === true;
  element.setAttribute("aria-pressed", String(value));
  element.dataset.selected = String(value);
}

const DEFAULT_POLICY = POLICY_CHARACTERIZATION;
const DEFAULT_SESSION_WARNING_S = 600;
const FALLBACK_POLICIES = {
  [POLICY_STRICT]: {
    id: POLICY_STRICT,
    label: "Battery charging without additional grid consumption",
    short_label: "No additional grid consumption",
    purpose: "Strict baseline-relative acceptance test for the primary ARI research hypothesis.",
    criteria_mode: "strict_baseline_relative_acceptance",
    strict_grid_import_acceptance: true,
    blocks_increases_on_breach: true,
    criteria_are_abort_criteria: true,
    description: "Strict baseline-relative grid-import acceptance criteria apply. " +
      "Measured exposures are recorded and increases in Gdes/Blo/Bup are blocked while a " +
      "criterion is breached. Acceptance criteria are experimental, not electrical protections.",
    limits_summary: "Instantaneous total <= baseline + 60 W; each phase <= baseline + 40 W; " +
      "3-sample rolling total <= baseline + 30 W; rolling phase <= baseline + 20 W; " +
      "additional imported energy <= 0.25 Wh (editable within reviewed max 200 W / 2 Wh).",
  },
  [POLICY_CHARACTERIZATION]: {
    id: POLICY_CHARACTERIZATION,
    label: "Inverter characterization",
    short_label: "Inverter characterization",
    purpose: "Understand inverter regulation, response and intentional grid import/export changes.",
    criteria_mode: "observational_non_blocking",
    strict_grid_import_acceptance: false,
    blocks_increases_on_breach: false,
    criteria_are_abort_criteria: false,
    description: "All power and energy flows are measured and recorded. Strict baseline-relative " +
      "grid-import criteria remain quantitative research observations and never block changes. " +
      "Physical command bounds, session limits, physical preflight and mandatory " +
      "electrical/BMS/freshness protections remain enforced.",
    limits_summary: "Observational grid-import/export reference only; no baseline-relative " +
      "acceptance abort or change block. Reviewed physical command bounds and session limits " +
      "remain unchanged.",
  },
};

const LIVE_FIELDS = [
  ["battery_power_w", "Battery power", "W"],
  ["battery_charge_power_w", "Battery charge", "W"],
  ["pv_power_w", "DC input power", "W"],
  ["dc_bus_voltage_v", "DC bus voltage", "V"],
  ["inverter_operating_state", "Operating state", ""],
  ["energy_management_mode", "Actual mode", ""],
  ["battery_soc_pct", "Battery SOC", "%"],
  ["battery_voltage_v", "Battery voltage", "V"],
  ["battery_current_a", "Battery current", "A"],
  ["inverter_l1_active_power_w", "Inverter P L1", "W"],
  ["inverter_l2_active_power_w", "Inverter P L2", "W"],
  ["inverter_l3_active_power_w", "Inverter P L3", "W"],
  ["inverter_active_power_total_w", "Inverter P total", "W"],
  ["inverter_reactive_power_total_var", "Inverter Q total", "var"],
  ["inverter_estimated_reactive_power_l1_var", "Inverter |Q| L1 est", "var"],
  ["inverter_estimated_reactive_power_l2_var", "Inverter |Q| L2 est", "var"],
  ["inverter_estimated_reactive_power_l3_var", "Inverter |Q| L3 est", "var"],
  ["pcc_l1_active_power_w", "PCC P L1", "W"],
  ["pcc_l2_active_power_w", "PCC P L2", "W"],
  ["pcc_l3_active_power_w", "PCC P L3", "W"],
  ["pcc_total_w", "PCC P total", "W"],
  ["pcc_reactive_power_total_var", "PCC Q total", "var"],
  ["pcc_estimated_reactive_power_l1_var", "PCC |Q| L1 est", "var"],
  ["pcc_estimated_reactive_power_l2_var", "PCC |Q| L2 est", "var"],
  ["pcc_estimated_reactive_power_l3_var", "PCC |Q| L3 est", "var"],
  ["load_active_power_total_w", "Signed LOAD total", "W"],
  ["load_l1_active_power_w", "Signed LOAD L1", "W"],
  ["load_l2_active_power_w", "Signed LOAD L2", "W"],
  ["load_l3_active_power_w", "Signed LOAD L3", "W"],
];

const POWER_SERIES = [
  ["battery_power_w", "Battery", "battery"],
  ["pv_power_w", "DC input", "pv"],
  ["pcc_total_w", "PCC total", "pcc"],
  ["inverter_active_power_total_w", "Inverter AC", "inverter"],
];
const PHASE_SERIES = [
  ["pcc_l1_active_power_w", "PCC L1", "l1"],
  ["pcc_l2_active_power_w", "PCC L2", "l2"],
  ["pcc_l3_active_power_w", "PCC L3", "l3"],
  ["pcc_total_w", "PCC total", "total"],
];
const SCHEDULE_FIELDS = [
  {key: "gdes_w", short: "gdes", title: "Grid power target", symbol: "Gdes",
   semantics: "positive import / negative export",
   tooltip: "Grid power target (Gdes, 0x1187/2, atomic 0x1187/6 block): " +
     "+ grid import / − grid export (manufacturer-documented command input " +
     "convention; distinct from measured SOFAR PCC telemetry sign)"},
  {key: "blo_w", short: "blo", title: "Battery minimum", symbol: "Blo",
   semantics: "positive charge / negative discharge",
   tooltip: "Battery minimum (Blo, 0x1189/2, atomic 0x1187/6 block): " +
     "+ charging / − discharging"},
  {key: "bup_w", short: "bup", title: "Maximum battery charging power", symbol: "Bup",
   semantics: "maximum charging power",
   tooltip: "Maximum battery charging power (Bup, 0x118B/2, atomic 0x1187/6 block): " +
     "maximum charging power; Battery minimum <= Maximum battery charging power"},
];
const EXTENDED_SCHEDULE_FIELDS = [
  {key: "allowed_feed_in_w", short: "allowed-feed-in", title: "Allowed feed-in power",
   semantics: "sign conflict unresolved"},
  {key: "allowed_grid_import_w", short: "allowed-grid-import", title: "Allowed grid import power",
   semantics: "sign conflict unresolved"},
];
const PEAK_SHAVING_FIELDS = [
  {key: "peak_shaving_threshold_1_w", short: "peak-threshold-1",
   title: "Import limit",
   tooltip: "Import limit (0x1130/2): grid import/purchase (buy) limit; " +
     "excess import starts battery discharge.",
   register: "0x1130/2"},
  {key: "peak_shaving_threshold_2_w", short: "peak-threshold-2",
   title: "Export limit",
   tooltip: "Export limit (0x1132/2): grid export/sell limit; " +
     "excess export starts battery charge.",
   register: "0x1132/2"},
];
const CRITERIA_SPECS = [
  ["total_margin_w", "Total margin", "W", "0.1"],
  ["phase_margin_w", "Phase margin", "W", "0.1"],
  ["rolling_total_margin_w", "Rolling total margin", "W", "0.1"],
  ["rolling_phase_margin_w", "Rolling phase margin", "W", "0.1"],
  ["energy_margin_wh", "Window energy margin", "Wh", "0.01"],
];
const CRITICAL_BLOCKER_CODES = new Set([
  "confirmed_fault_active", "bms_protection_active", "bms_communication_fault",
]);

const state = {
  host: null,
  mounted: false,
  active: false,
  deviceId: null,
  deviceName: null,
  generation: 0,
  control: null,
  controlDeviceId: null,
  error: false,
  localBusy: false,
  reconciling: false,
  fullLoaded: false,
  forceFullRefresh: false,
  get busy() {
    return this.reconciling || this.localBusy ||
      Boolean(activeProgress()) || this.emsWorkflowBusy;
  },
  set busy(value) { this.localBusy = value; },
  emsWorkflowBusy: false,
  _message: "",
  _messageSeverity: "info",
  get message() { return this._message; },
  set message(value) {
    this._message = value === null || value === undefined ? "" : String(value);
    this._messageSeverity = "info";
  },
  get messageSeverity() { return this._messageSeverity; },
  set messageSeverity(value) { this._messageSeverity = normalizeMessageSeverity(value); },
  scheduleDrafts: {gdes_w: null, blo_w: null, bup_w: null},
  extendedDrafts: {allowed_feed_in_w: null, allowed_grid_import_w: null},
  peakShavingDrafts: {peak_shaving_threshold_1_w: null,
                      peak_shaving_threshold_2_w: null},
  modeDraft: null,
  lastKnownMode: null,
  remoteDraftMode: "reactive_q",
  remoteDraftValue: null,
  remoteModeDirty: false,
  remoteInputsInitialized: false,
  commissioningRemoteMode: "power_factor",
  commissioningRemoteDraftValue: null,
  feedInDraftMode: null,
  feedInDraftPower: null,
  remoteOnOffDraft: null,
  criteriaDirty: false,
  lastBreach: null,
  authFormInitialized: false,
  authDialogOpen: false,
  authDialogDismissed: false,
  samples: [],
  lastSampleKey: null,
  eventSignature: null,
  chartSignature: null,
  timers: {refresh: null, measurement: null},
  inFlight: false,
  controller: null,
  emsTransfer: {
    open: false, loading: false, busy: false, preview: null,
    result: null, error: "",
  },
  elements: {},
  liveNodes: new Map(),
  parameterRows: new Map(),
  acRows: new Map(),
};

let renderFrame = null;
let renderQueued = false;

function queueRender() {
  renderQueued = true;
  if (renderFrame !== null) return;
  renderFrame = requestAnimationFrame(() => {
    renderFrame = null;
    if (!renderQueued) return;
    renderQueued = false;
    render();
  });
}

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

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.setAttribute("class", value);
    else node.setAttribute(key, String(value));
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function sameText(node, text) {
  if (!node) return;
  const next = text === null || text === undefined ? "" : String(text);
  if (node.textContent !== next) node.textContent = next;
}

function setControlMessage(text, tone = "info") {
  state.message = text;
  state.messageSeverity = normalizeMessageSeverity(tone);
}

function formatRemaining(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const seconds = Math.max(0, Number(value));
  if (seconds === 0) return "0 min";
  const totalMinutes = Math.ceil(seconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours > 0) return minutes ? `${hours} h ${minutes} min` : `${hours} h`;
  return `${totalMinutes} min`;
}

function formatTimestamp(value) {
  if (!value) return "—";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  return new Date(parsed).toISOString().replace("T", " ").slice(0, 19) + " UTC";
}

function formatNumber(value, unit = "") {
  if (value === null || value === undefined) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  let digits = 2;
  if (unit === "W" || unit === "%") digits = 0;
  else if (unit === "V" || unit === "°C") digits = 1;
  else if (unit === "A" || unit === "Hz") digits = 2;
  const text = number.toFixed(digits);
  return unit ? `${text} ${unit}` : text;
}

function formatWh(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${Number(value).toFixed(4)} Wh`;
}

function formatSeconds(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${Number(value).toFixed(1)} s`;
}

function formatSigned(value, unit = "") {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const number = Number(value);
  return `${number > 0 ? "+" : ""}${formatNumber(number, unit)}`;
}

function finiteNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

// The instrument keeps the original signed SOFAR telemetry. The EMS normalizer
// inverts PCC telemetry to an internal import-positive convention; the original
// decoded value is preserved separately in normalized[].raw_value. Use it here
// so the operator interface matches the instrument without inverting or
// overwriting measurements. Direction remains explicitly unvalidated.
function pccSignedTelemetry(manual, normalizedName = "pcc_active_power_total_w") {
  const record = manual?.live?.normalized?.[normalizedName];
  if (!record || typeof record !== "object") {
    return {raw: null, normalized: null, unit: "W", signStatus: null,
      signConversion: null};
  }
  return {
    raw: finiteNumber(record.raw_value),
    normalized: finiteNumber(record.value),
    unit: record.unit || "W",
    signStatus: record.sign_status || null,
    signConversion: record.sign_conversion || null,
  };
}

function describeReadbackValue(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "object") return String(value);
  if (Object.prototype.hasOwnProperty.call(value, "gdes_w")) {
    return `Grid power target ${value.gdes_w} W, Battery minimum ${value.blo_w} W, ` +
      `Maximum battery charging power ${value.bup_w} W`;
  }
  if (Object.prototype.hasOwnProperty.call(value, "peak_shaving_threshold_1_w")) {
    return `Import limit ${value.peak_shaving_threshold_1_w} W, ` +
      `Export limit ${value.peak_shaving_threshold_2_w} W`;
  }
  if (Object.prototype.hasOwnProperty.call(value, "reactive_power_setpoint_raw")) {
    const flags = value.power_control_flags;
    const parts = [`flags ${flags} (0x${(Number(flags) & 0xFFFF).toString(16).toUpperCase().padStart(4, "0")})`];
    if (Number.isInteger(value.reactive_power_setpoint_raw)) {
      parts.push(`reactive Q raw ${value.reactive_power_setpoint_raw} ` +
        `(${Number((value.reactive_power_setpoint_raw * 0.1).toFixed(4))} %)`);
    }
    if (Number.isInteger(value.power_factor_setpoint_raw)) {
      parts.push(`PF raw ${value.power_factor_setpoint_raw} ` +
        `(${Number((value.power_factor_setpoint_raw * 0.01).toFixed(4))} p.u.)`);
    }
    if (Number.isInteger(value.active_export_limit_raw)) {
      parts.push(`export ${Number((value.active_export_limit_raw * 0.1).toFixed(1))} %`);
    }
    if (Number.isInteger(value.active_import_limit_raw)) {
      parts.push(`import ${Number((value.active_import_limit_raw * 0.1).toFixed(1))} %`);
    }
    return parts.join(", ");
  }
  return Object.entries(value).map(([key, item]) => `${key} ${item}`).join(", ");
}

function peakRestorationLabel(restoration) {
  const code = String(restoration?.classification || "");
  if (code.startsWith("A_")) {
    return "A — exact mode and thresholds restorable if the original mode is restored first";
  }
  if (code.startsWith("B_")) {
    return "B — original mode restorable; configured persistent thresholds retained by accepted decision";
  }
  if (code === "C_original_threshold_readback_missing") {
    return "C — original threshold readback missing; exact restoration is not established";
  }
  if (code.startsWith("C_")) {
    return "C — exact restoration is not established (observed original is outside the writable range)";
  }
  return "restoration class not established";
}

function parameterByKey(payload, key) {
  return (payload?.parameters || []).find(item => item.key === key) || {};
}

function verifiedActualMode(payload, manual) {
  const verified = manual?.mode_control?.current_verified_mode;
  if (verified !== null && verified !== undefined &&
      Number.isFinite(Number(verified))) return Number(verified);
  const actualPhysical = manual?.mode_control?.actual_physical_mode;
  if (actualPhysical !== null && actualPhysical !== undefined &&
      Number.isFinite(Number(actualPhysical))) return Number(actualPhysical);
  const parameter = parameterByKey(payload, "energy_storage_mode");
  if (parameter?.actual_physical_value !== null &&
      parameter?.actual_physical_value !== undefined &&
      Number.isFinite(Number(parameter.actual_physical_value))) {
    return Number(parameter.actual_physical_value);
  }
  const liveMode = manual?.live?.values?.energy_management_mode;
  if (liveMode !== null && liveMode !== undefined &&
      Number.isFinite(Number(liveMode))) return Number(liveMode);
  return null;
}

function modeLabel(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "Unverified";
  const number = Number(value);
  if (number === 3) return "Passive";
  if (number === 4) return "Peak Shaving";
  if (number === 0) return "Self-use";
  return `Unknown (${number})`;
}

function modeOperatorLabel(value) {
  if (value === null || value === undefined || value === "" ||
      !Number.isFinite(Number(value))) return "Unverified";
  const numeric = Number(value);
  if ([0, 3, 4].includes(numeric)) return `${modeLabel(numeric)} (${numeric})`;
  return modeLabel(numeric);
}

const MODE_FUNCTION_LABELS = {
  applicable: "Applicable",
  not_applicable: "Not applicable",
  applicability_not_verified: "Applicability not verified",
  awaiting_physical_commissioning: "Awaiting physical commissioning",
  unsupported: "Unsupported",
};

const REMOTE_MODE_FUNCTIONS = [
  ["reactive_q", "reactive_power_target"],
  ["power_factor", "power_factor_target"],
  ["export_limit", "active_output_limit"],
  ["import_limit", "active_input_limit"],
];

const FUNCTION_DESCRIPTIONS = {
  reactive_power_target: {
    text: "Inverter AC reactive Q target (Q/PF mutually exclusive).",
    title: "Inverter AC reactive Q target · register 0x1108, five-word 0x1105/5 block",
  },
  power_factor_target: {
    text: "Inverter AC power factor target (Q/PF mutually exclusive).",
    title: "Inverter AC power factor target · register 0x1109, five-word 0x1105/5 block",
  },
  active_output_limit: {
    text: "Inverter AC maximum active power export.",
    title: "Inverter AC active output limit · register 0x1106, five-word 0x1105/5 block",
  },
  active_input_limit: {
    text: "Inverter AC maximum active power import.",
    title: "Inverter AC active input limit · register 0x1107, five-word 0x1105/5 block",
  },
  feed_in_limit: {
    text: "Grid (PCC) exported-power limitation; ARI Passive is an explicitly qualified experimental control with readback/restore verified but electrical effectiveness unverified.",
    title: "Grid (PCC) feed-in limitation · registers 0x1023/2 · mode-specific commissioning",
  },
  gdes: {
    text: "Grid (PCC) Passive grid power target.",
    title: "Grid power target (Gdes) · register 0x1187/2, atomic 0x1187/6 block",
  },
  blo: {
    text: "Battery Passive lower charging bound.",
    title: "Battery minimum (Blo) · register 0x1189/2, atomic 0x1187/6 block",
  },
  bup: {
    text: "Battery Passive upper charging bound.",
    title: "Maximum battery charging power (Bup) · register 0x118B/2, atomic 0x1187/6 block",
  },
  unbalanced_support: {
    text: "Inverter phase compensation using PCC feedback; commissioning restricted.",
    title: "Unbalanced Support · register 0x1038/1 · commissioning restrictions remain",
  },
  remote_on_off: {
    text: "Operational start/stop at the inverter AC output; not electrical isolation.",
    title: "Remote on/off · register 0x1104/1 · expected RemoteShutdown fault 162 only while intentionally stopped",
  },
  extended_passive_schedule: {
    text: "Extended Grid (PCC) feed-in/import limits; unsupported/withheld for installed firmware profiles (sign/scope unresolved, gateway rule not deployed).",
    title: "Extended Passive scheduling · 0x1187/10 block · unsupported/withheld",
  },
};

function operatingCompatibility(payload) {
  const capabilities = payload?.control_capabilities || payload?.capabilities || {};
  return capabilities.operating_mode_compatibility || {};
}

function compatibilityFunction(payload, functionId) {
  const compatibility = operatingCompatibility(payload);
  return (compatibility.functions || []).find(item => item.id === functionId) || null;
}

function capabilityFunction(payload, functionId) {
  const functions = (payload?.control_capabilities || payload?.capabilities || {}).functions || [];
  return functions.find(item => item.id === functionId) || compatibilityFunction(payload, functionId);
}

function gatewaySupportUnavailable(item) {
  return item && item.software_implemented !== false &&
    item.gateway_capability_available === false;
}

function functionOperatingStatus(payload, functionId) {
  const item = compatibilityFunction(payload, functionId);
  if (item?.status) return item.status;
  // Conservative fallback for an older backend: only the already-verified
  // Self-use/Passive controls are inferred from the verified mode.
  const mode = verifiedActualMode(payload, payload?.manual_research || {});
  if (["gdes", "blo", "bup"].includes(functionId))
    return mode === 3 ? "applicable" : mode === 0 ? "not_applicable" : "applicability_not_verified";
  if (functionId === "reactive_power_target")
    return mode === 0 ? "applicable" : "applicability_not_verified";
  return "applicability_not_verified";
}

function functionOperatingLabel(status) {
  return MODE_FUNCTION_LABELS[status] || "Applicability not verified";
}

function peakThresholdSetup(payload) {
  return payload?.manual_research?.authorization_setup?.peak_shaving_thresholds || {};
}

function peakThresholdUnavailableReason(payload) {
  const setup = peakThresholdSetup(payload);
  if (setup.available !== false) return "";
  const reason = String(setup.reason || "");
  if (reason.includes("pending_operator_decision")) {
    return "Peak Shaving threshold configuration is unavailable on this device " +
      "pending a separate operator decision; mode 4 cannot be entered here.";
  }
  return reason
    ? `Peak Shaving threshold configuration is unavailable (${reason.replaceAll("_", " ")}).`
    : "Peak Shaving threshold configuration is unavailable on this device.";
}

const BLOCKER_REASON_TEXT = {
  peak_shaving_mode_4_requires_configured_thresholds:
    "apply threshold settings first",
  peak_shaving_thresholds_require_self_use_mode_order:
    "verified Self-use mode is required before changing Peak Shaving thresholds",
  peak_shaving_thresholds_retained_class_b:
    "restoration retains configured persistent Peak Shaving thresholds",
  peak_shaving_thresholds_proposed_outside_authorized_bounds:
    "thresholds are outside the authorized bounds",
  energy_management_mode_conflicting_evidence:
    "mode readback conflicts with the verified value; fresh confirmation required",
  energy_management_mode_evidence_superseded:
    "fresh mode confirmation is required before the next command",
  required_measurement_not_control_fresh: "fresh control telemetry is required",
  physical_authorization_scope_mismatch:
    "the authorization scope does not cover this command",
};

function blockerReasonText(blockers) {
  for (const item of blockers || []) {
    const code = typeof item === "string" ? item : item?.code;
    if (code && BLOCKER_REASON_TEXT[code]) return BLOCKER_REASON_TEXT[code];
  }
  return "";
}

function reviewRefusalReason(result) {
  const review = result?.review || {};
  const reasons = Array.isArray(review.non_executable_reasons)
    ? review.non_executable_reasons
      .map(item => String(item || "").trim()).filter(Boolean) : [];
  if (reasons.length) return reasons.join(" ");
  const statusReason = typeof review.status_reason === "string"
    ? review.status_reason.trim() : "";
  if (statusReason) return statusReason;
  const applicable = Array.isArray(review.applicable_blockers)
    ? review.applicable_blockers : [];
  const first = applicable.find(item => item && (item.detail || item.code));
  if (first) return String(first.detail || first.code).trim();
  return String(result?.error_message || result?.error_category ||
    review.status || "prerequisites not met");
}

function conciseRefusal(label, result) {
  const status = String(result?.status || result?.error_category || "");
  const blockerCodes = new Set((result?.blockers || [])
    .map(item => item?.code).filter(Boolean));
  const shortLabel = label.startsWith("Feed-in limit") ? "Feed-in limit"
    : label.startsWith("Remote power") ? "Remote on/off"
    : label.startsWith("Operating mode ")
      ? label.replace(/^Operating mode /, "") + " operating mode"
    : label.startsWith("Extended schedule") ? "Extended schedule"
    : label;
  if (status === "REFUSED_PREWRITE_READBACK_FAILED" ||
      blockerCodes.has("prewrite_readback_failed") ||
      blockerCodes.has("prewrite_readback_invalid")) {
    return `${shortLabel} not applied — current setting could not be verified. No write sent.`;
  }
  if (status === "REFUSED_PREWRITE_READBACK_MISMATCH" ||
      blockerCodes.has("prewrite_readback_mismatch")) {
    return `${shortLabel} not applied — current setting differs from the verified value. No write sent.`;
  }
  if (blockerCodes.has("operating_mode_applicability_not_verified")) {
    return `${shortLabel} not applied — not verified in the current operating mode. No write sent.`;
  }
  if (blockerCodes.has("passive_mode_required_for_schedule_write")) {
    return `${shortLabel} not applied — requires verified Passive mode. No write sent.`;
  }
  if (blockerCodes.has("operating_mode_outside_command_scope")) {
    return `${shortLabel} not applied — not applicable in the current operating mode. No write sent.`;
  }
  const specific = blockerReasonText(result?.blockers);
  if (specific) {
    return `${shortLabel} not applied — ${specific}. No write sent.`;
  }
  if (status === "REFUSED_AUTHORIZATION_INVALID" || result?.error_category === "physical_authorization_rejected") {
    return `${shortLabel} not applied — authorization is not valid for this command. No write sent.`;
  }
  if (status === "REFUSED_SESSION_DURATION_EXCEEDED") {
    return `${shortLabel} not applied — session duration reached. No write sent.`;
  }
  if (status === "REFUSED_COMMAND_BUDGET_EXHAUSTED" || status === "REFUSED_RESTORATION_BUDGET_RESERVED") {
    return `${shortLabel} not applied — command budget reserved for restoration. No write sent.`;
  }
  if (status === "REFUSED_PRECONDITIONS_NOT_SATISFIED" || result?.error_category === "physical_execution_restricted") {
    return `${shortLabel} not applied — safety or readiness preconditions not met. No write sent.`;
  }
  if (result?.physical_transmission !== true && result?.executed !== true) {
    return `${shortLabel} not applied — command refused before any write. No write sent.`;
  }
  return `${shortLabel} failed — verify readback and restore if required. No automatic retry.`;
}

function clearScheduleDrafts() {
  state.scheduleDrafts = {gdes_w: null, blo_w: null, bup_w: null};
  state.extendedDrafts = {allowed_feed_in_w: null, allowed_grid_import_w: null};
}

function clearPeakDrafts() {
  state.peakShavingDrafts = {peak_shaving_threshold_1_w: null,
                             peak_shaving_threshold_2_w: null};
}

function clearAdvancedDrafts() {
  state.remoteDraftValue = null;
  state.remoteModeDirty = false;
  state.remoteInputsInitialized = false;
  state.feedInDraftMode = null;
  state.feedInDraftPower = null;
  state.remoteOnOffDraft = null;
  state.commissioningRemoteDraftValue = null;
}

function clearAllDrafts() {
  clearScheduleDrafts();
  clearPeakDrafts();
  clearAdvancedDrafts();
  state.modeDraft = null;
  state.operatorSelectedMode = null;
  state.operatorModePending = false;
  state.criteriaDirty = false;
}

function clearUnselectedModeDrafts(selectedMode) {
  if (selectedMode !== 3) clearScheduleDrafts();
  if (selectedMode !== 4) clearPeakDrafts();
}

function parseStrictInteger(raw) {
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (trimmed === "") return null;
    if (!/^[+-]?\d+$/.test(trimmed)) return null;
    return Number(trimmed);
  }
  if (typeof raw !== "number" || !Number.isFinite(raw) || !Number.isInteger(raw)) {
    return null;
  }
  return raw;
}

function parseStrictNumber(raw) {
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (trimmed === "") return null;
    const value = Number(trimmed);
    return Number.isFinite(value) ? value : null;
  }
  if (typeof raw !== "number" || !Number.isFinite(raw)) return null;
  return raw;
}

function i32HighLow(value) {
  const number = Number(value);
  const unsigned = number < 0 ? number + 0x100000000 : number;
  return [Math.floor(unsigned / 0x10000) & 0xFFFF, unsigned & 0xFFFF];
}

function passiveScheduleWords(values) {
  return [
    ...i32HighLow(Number(values.gdes_w)),
    ...i32HighLow(Number(values.blo_w)),
    ...i32HighLow(Number(values.bup_w)),
  ];
}

function modeStep(mode, prefix = "") {
  const numeric = Number(mode);
  return {
    kind: "operating_mode",
    label: `${prefix}Operating mode ${modeOperatorLabel(numeric)}`,
    summary: `Switch to ${modeOperatorLabel(numeric)}`,
    values: {energy_storage_mode: numeric},
    address: 0x1110, width: 1, rawWords: [numeric],
  };
}

const PROPOSAL_RESET_KEYS = Object.freeze([
  "energy_storage_mode", "gdes_w", "blo_w", "bup_w",
  "allowed_feed_in_w", "allowed_grid_import_w",
  "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w",
  "power_control_flags", "active_export_limit_raw", "active_import_limit_raw",
  "reactive_power_setpoint_raw", "power_factor_setpoint_raw",
  "feed_in_limitation_mode", "feed_in_power_limit_w",
  "remote_on_off", "unbalanced_support",
]);

function stepProposalValues(payload, step, verifiedOverride = null) {
  // Backend proposals retain every previously proposed parameter. Reset all
  // unrelated UI-controlled parameters to their current verified values so a
  // reviewed command contains only this step's values (and clears stale
  // hidden proposals from another mode). Use the sequential apply snapshot
  // when available so an asynchronous browser refresh cannot roll back the
  // verified mode between commands.
  const current = verifiedOverride ||
    payload?.session?.current_verified_values ||
    payload?.session?.original_values || {};
  const values = {};
  for (const key of PROPOSAL_RESET_KEYS) {
    const value = current[key];
    if (value === null || value === undefined || !Number.isFinite(Number(value)) ||
        !Number.isInteger(Number(value))) continue;
    const numeric = Number(value);
    if ((key === "peak_shaving_threshold_1_w" ||
         key === "peak_shaving_threshold_2_w") &&
        (numeric < 100 || numeric > 65535)) {
      // Observed persisted zeros are readable evidence, not writable/resettable
      // proposal values; never send them through a proposal validation path.
      continue;
    }
    values[key] = numeric;
  }
  Object.assign(values, step.values || {});
  return values;
}

function authorizationCompatibility(payload) {
  const setup = payload?.manual_research?.authorization_setup || {};
  const contract = typeof setup.authorization_contract === "string" &&
    setup.authorization_contract ? setup.authorization_contract : null;
  const requestFields = Array.isArray(setup.request_fields)
    ? setup.request_fields : [];
  const legacyBackend = contract === null;
  const contractMatches = contract === BACKEND_AUTHORIZATION_CONTRACT;
  const incompatible = !legacyBackend && !contractMatches;
  const supportsExtendedField = Boolean(contractMatches &&
    requestFields.includes("extended_passive_schedule"));
  const capability = setup.extended_passive_schedule &&
    typeof setup.extended_passive_schedule === "object"
    ? setup.extended_passive_schedule : {};
  const extendedAvailable = Boolean(supportsExtendedField &&
    capability.field_supported !== false &&
    capability.explicit_opt_in !== false &&
    capability.available === true &&
    capability.offered !== false);
  let note = "";
  if (legacyBackend) {
    note = "Backend/frontend authorization contract mismatch: legacy backend does not " +
      `advertise ${BACKEND_AUTHORIZATION_CONTRACT}. Extended ten-word scope is disabled; ` +
      "six-word authorization remains compatible.";
  } else if (incompatible) {
    note = `Backend/frontend authorization contract mismatch: backend ${contract} is not ` +
      `${BACKEND_AUTHORIZATION_CONTRACT}. Authorization is disabled until versions match.`;
  } else if (!extendedAvailable) {
    note = "Extended ten-word 0x1187/10 scope unavailable: " +
      `${capability.reason || "gateway/physical capability not verified"}. ` +
      "Six-word 0x1187/6 scheduling remains available.";
  } else {
    note = `Frontend/backend authorization contract matched (${BACKEND_AUTHORIZATION_CONTRACT}). ` +
      "Ten-word extended scope is explicitly opt-in (default six-word only).";
  }
  return {setup, contract, legacyBackend, contractMatches, incompatible,
    supportsExtendedField, capability, extendedAvailable, note};
}

function policyCatalog(payload) {
  const setup = payload?.manual_research?.authorization_setup || {};
  const catalog = {...FALLBACK_POLICIES};
  for (const item of setup.experimental_policies || []) {
    if (item?.id) catalog[item.id] = {...(catalog[item.id] || {}), ...item};
  }
  return catalog;
}

function activePolicyId(payload, manual = null, session = null) {
  const manualData = manual || payload?.manual_research || {};
  const activeSession = session === null ? payload?.session : session;
  const candidates = [
    activeSession?.experimental_policy,
    manualData.experimental_policy,
    manualData.grid_import_criteria?.evaluation?.policy,
    manualData.grid_import_criteria?.envelope?.policy,
    manualData.authorization?.experimental_policy,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate) return candidate;
  }
  return null;
}

function selectedPolicyId(payload, manual = null, session = null) {
  const manualData = manual || payload?.manual_research || {};
  const activeSession = session === null ? payload?.session : session;
  if (activeSession?.experimental_policy) return activeSession.experimental_policy;
  const auth = manualData.authorization || {};
  if (auth.granted && auth.experimental_policy) return auth.experimental_policy;
  const active = activePolicyId(payload, manualData, activeSession);
  if (active) return active;
  const setup = manualData.authorization_setup || {};
  return setup.default_experimental_policy || DEFAULT_POLICY;
}

function policyMeta(payload, policyId) {
  const catalog = policyCatalog(payload);
  return catalog[policyId] || catalog[DEFAULT_POLICY] || FALLBACK_POLICIES[DEFAULT_POLICY];
}

function policyIsStrict(payload, manual = null, session = null) {
  return selectedPolicyId(payload, manual, session) === POLICY_STRICT;
}

function scheduleBoundsFromSetup(setup) {
  const scope = (setup?.scopes || []).find(item => item.kind === "passive_schedule");
  const bounds = scope?.bounds || {};
  return {
    gdes_w: bounds.gdes_w || [-500, 400],
    blo_w: bounds.blo_w || [-200, 400],
    bup_w: bounds.bup_w || [0, 400],
  };
}

function scheduleBoundsText(bounds) {
  return `Gdes ${bounds.gdes_w[0]}..${bounds.gdes_w[1]} W, ` +
    `Blo ${bounds.blo_w[0]}..${bounds.blo_w[1]} W, ` +
    `Bup ${bounds.bup_w[0]}..${bounds.bup_w[1]} W, Blo<=Bup`;
}

function scheduleProposalBounds(payload, manual, key) {
  const parameter = parameterByKey(payload, key);
  const fromParameter = parameter?.proposal_bounds;
  if (fromParameter && Number.isFinite(Number(fromParameter.min)) &&
      Number.isFinite(Number(fromParameter.max))) {
    return [Number(fromParameter.min), Number(fromParameter.max)];
  }
  const fromControl = manual?.schedule_control?.bounds?.[key];
  if (Array.isArray(fromControl) && fromControl.length === 2) {
    return [Number(fromControl[0]), Number(fromControl[1])];
  }
  return {gdes_w: [-500, 400], blo_w: [-200, 400], bup_w: [0, 400]}[key];
}

function scheduleVerifiedValues(payload, manual, session) {
  return authoritativeScheduleReadback(payload, manual, session).values;
}

function scheduleVerifiedReadback(payload, manual, session) {
  return authoritativeScheduleReadback(payload, manual, session);
}

function scheduleControlValues(payload, manual, session, {clamp = false} = {}) {
  const verified = scheduleVerifiedValues(payload, manual, session);
  const values = {};
  for (const {key} of SCHEDULE_FIELDS) {
    const parameter = parameterByKey(payload, key);
    const [min, max] = scheduleProposalBounds(payload, manual, key);
    const hasDraft = state.scheduleDrafts[key] !== null &&
      state.scheduleDrafts[key] !== undefined;
    let value = hasDraft ? state.scheduleDrafts[key] : verified[key];
    if (value === null || value === undefined) value = parameter.proposed_value;
    if (value === null || value === undefined) value = parameter.actual_physical_value;
    if (value === null || value === undefined) value = 0;
    if (hasDraft && value === "") {
      values[key] = "";
      continue;
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      values[key] = value;
      continue;
    }
    values[key] = clamp ? Math.min(max, Math.max(min, number)) : number;
  }
  return values;
}

function selectedDeviceDisplayName(deviceId) {
  if (!deviceId) return "Selected inverter";
  const select = document.getElementById("device-select");
  const option = select ? [...select.options].find(item => item.value === deviceId) : null;
  return option ? option.textContent.split(" · ")[0] : deviceId;
}

function controlCapabilityNote(payload) {
  if (!payload) return "";
  if (!payload.control_allowed) {
    return payload.control_forbidden_reason || "Control is disabled for this inverter.";
  }
  const capabilities = payload.control_capabilities || payload.capabilities || {};
  const writePath = capabilities.write_path || capabilities.transport || {};
  if (!writePath.available) {
    const reason = String(writePath.reason || "");
    if (reason.includes("solarman_v5")) {
      return "Physical writes unavailable: SOLARMAN V5 is read-only for control; " +
        "a dedicated RS485 gateway is required.";
    }
    return `Physical writes unavailable: ${reason.replaceAll("_", " ") || "no verified write transport"}.`;
  }
  if (!(capabilities.available_commands || []).length) {
    const profile = capabilities.firmware_profile || {};
    return `Physical writes unavailable: no command is commissioned for ` +
      `${capabilities.firmware || "unknown firmware"}/${capabilities.protocol_version || "unknown protocol"}` +
      (profile.command_profile_supported === false ? " (firmware command profile unverified)." : ".");
  }
  return "";
}

function controlUnavailableReason(payload, fallback = "Control unavailable for this device.") {
  if (!payload) return fallback;
  if (!payload.control_allowed) return payload.control_forbidden_reason || fallback;
  const note = controlCapabilityNote(payload);
  return note || fallback;
}

function updateControlDeviceLabels(deviceId, payload = null) {
  const name = payload?.device_name || selectedDeviceDisplayName(deviceId);
  const summary = document.getElementById("control-summary");
  const subtitle = document.getElementById("control-panel-subtitle");
  const capabilities = payload?.control_capabilities || payload?.capabilities || {};
  if (summary) {
    if (!payload) {
      summary.textContent = `${name} · manual`;
    } else if (!payload.control_allowed) {
      summary.textContent = `${name} · locked`;
    } else if (!(capabilities.write_path || capabilities.transport || {}).available) {
      summary.textContent = `${name} · unavailable`;
    } else {
      summary.textContent = `${name} · operator control`;
    }
  }
  if (subtitle) {
    subtitle.textContent = payload ? `${name} · operator control` : name;
  }
}

function backendApplyPermission(manual) {
  const permission = manual?.command_permission?.apply;
  return permission && typeof permission === "object" ? permission : null;
}

function definitiveApplyBlock(payload, manual) {
  if (!payload?.control_allowed) {
    return payload?.control_forbidden_reason || "Control unavailable for this device.";
  }
  const permission = backendApplyPermission(manual);
  if (permission?.blocked === true) {
    return permission.reason || "Experimental Apply is blocked by the backend.";
  }
  return "";
}

function scheduleApplyReason(payload, manual, session, values,
                             {requireVerifiedPassive = true} = {}) {
  if (!payload?.control_allowed) {
    return payload?.control_forbidden_reason || "Control forbidden for this device.";
  }
  if (payload && !(payload.control_capabilities?.write_path?.available ?? true)) {
    return controlCapabilityNote(payload) || "Physical writes unavailable for this device.";
  }
  const handoverReason = emsHandoverReason(manual);
  if (handoverReason) {
    return `${handoverReason} Take over manual control first.`;
  }
  if (!session) return "No active session — start an authorized session to enable Apply controls.";
  const auth = manual?.authorization || {};
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  if (!authorized) {
    return "Physical authorization missing, expired or not bound to this session — Apply disabled.";
  }
  if (state.busy) return progressLabel() || "Control request in progress";
  const permissionBlock = definitiveApplyBlock(payload, manual);
  if (permissionBlock) return permissionBlock;
  if (requireVerifiedPassive && verifiedActualMode(payload, manual) !== 3) {
    return PASSIVE_REQUIRED_MESSAGE;
  }
  for (const spec of SCHEDULE_FIELDS) {
    const value = values[spec.key];
    const [min, max] = scheduleProposalBounds(payload, manual, spec.key);
    if (!Number.isInteger(value) || value < min || value > max) {
      return `${spec.title} must be an integer within ${min}..${max} W.`;
    }
    const active = manual?.schedule_control?.authorized_bounds?.[spec.key];
    if (Array.isArray(active) && active.length === 2 &&
        (value < Number(active[0]) || value > Number(active[1]))) {
      return `${spec.title} ${value} W is outside the active authorization bounds ` +
        `${active[0]}..${active[1]} W.`;
    }
  }
  if (values.blo_w > values.bup_w) {
    return `Battery minimum ${values.blo_w} W must be <= ` +
      `Maximum battery charging power ${values.bup_w} W.`;
  }
  const evaluation = manual?.grid_import_criteria?.evaluation || {};
  if (policyIsStrict(payload, manual, session) && evaluation.breach) {
    const current = scheduleVerifiedValues(payload, manual, session);
    const increased = SCHEDULE_FIELDS.filter(spec =>
      current[spec.key] !== null && values[spec.key] > current[spec.key]);
    if (increased.length) {
      const names = increased.map(spec =>
        `${spec.title} ${values[spec.key]} > ${current[spec.key]} W`).join(", ");
      const details = (evaluation.breaches || []).map(item => item.detail)
        .filter(Boolean).join("; ");
      return `Grid-import criteria BREACH — increase blocked (${names})` +
        `${details ? `: ${details}` : ""}. Reduce requested values or restore original configuration.`;
    }
  }
  return "";
}

function scheduleChangeLabel(values, current) {
  const changed = SCHEDULE_FIELDS.filter(spec =>
    current[spec.key] === null || values[spec.key] !== current[spec.key]);
  const chosen = changed.length ? changed : SCHEDULE_FIELDS;
  if (chosen.length === 1) {
    return `${chosen[0].title} ${values[chosen[0].key]} W`;
  }
  return chosen.map(spec => `${spec.title} ${values[spec.key]} W`).join(", ");
}

function remotePowerField(payload, key) {
  return (payload?.remote_power_control?.fields || []).find(item => item.key === key) || {};
}

function remoteRawValue(payload, key) {
  const field = remotePowerField(payload, key);
  const value = field.current_verified_raw ?? field.actual_raw;
  return Number.isInteger(value) ? value : null;
}

function remoteEngineeringValue(payload, key) {
  const field = remotePowerField(payload, key);
  const raw = remoteRawValue(payload, key);
  if (raw === null) return null;
  const scale = Number(field.scale || 1);
  return key === "power_control_flags" ? raw : Number((raw * scale).toFixed(4));
}

const REMOTE_MODES = {
  reactive_q: {
    key: "reactive_power_setpoint_raw", title: "Reactive Q target",
    short: "Q", kpiLabel: "Q target", unit: "%", scale: 0.1,
    step: 0.1, digits: 1, defaultBounds: [-1000, 1000],
    applyLabel: "Apply reactive Q",
    description: "Reactive power target at the inverter AC terminals " +
      "(% of rated apparent power); Q/PF targets are mutually exclusive.",
    tooltip: "Inverter AC reactive Q target (0x1108, five-word 0x1105/5 block, " +
      "raw ×0.1 %); command sign convention provisional.",
  },
  power_factor: {
    key: "power_factor_setpoint_raw", title: "Power factor target",
    short: "PF", kpiLabel: "PF target", unit: "p.u.", scale: 0.01,
    step: 0.01, digits: 2, defaultBounds: [-100, 100],
    applyLabel: "Apply power factor",
    description: "Power factor target at the inverter AC terminals; " +
      "Q/PF targets are mutually exclusive.",
    tooltip: "Inverter AC power factor target (0x1109, five-word 0x1105/5 block, " +
      "raw ×0.01 p.u.).",
  },
  export_limit: {
    key: "active_export_limit_raw", title: "Active output limit",
    short: "output", kpiLabel: "output limit", unit: "%", scale: 0.1,
    step: 0.1, digits: 1, defaultBounds: [0, 1000],
    applyLabel: "Apply active output",
    description: "Maximum active power exported at the inverter AC terminals " +
      "(% of rated active power).",
    tooltip: "Inverter AC active output limit (0x1106, five-word 0x1105/5 block, " +
      "raw ×0.1 %).",
  },
  import_limit: {
    key: "active_import_limit_raw", title: "Active input limit",
    short: "import", kpiLabel: "import limit", unit: "%", scale: 0.1,
    step: 0.1, digits: 1, defaultBounds: [0, 1000],
    applyLabel: "Apply active input",
    description: "Maximum active power drawn into the inverter AC terminals " +
      "(% of rated active power).",
    tooltip: "Inverter AC active input limit (0x1107, five-word 0x1105/5 block, " +
      "raw ×0.1 %).",
  },
};

function validRemoteMode(mode) {
  return Object.prototype.hasOwnProperty.call(REMOTE_MODES, mode)
    ? mode : "reactive_q";
}

function remoteModeSpec(payload, mode) {
  const normalized = validRemoteMode(mode);
  const def = REMOTE_MODES[normalized];
  const field = remotePowerField(payload, def.key);
  const bounds = Array.isArray(field.bounds_raw) && field.bounds_raw.length === 2
    ? field.bounds_raw : def.defaultBounds;
  return {
    ...def,
    mode: normalized,
    boundsRaw: [Number(bounds[0]), Number(bounds[1])],
    min: Number(bounds[0]) * def.scale,
    max: Number(bounds[1]) * def.scale,
  };
}

function formatRemoteTargetValue(spec, value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) {
    return "—";
  }
  const number = Number(value);
  if (spec.mode === "reactive_q") {
    return `Q ${Number(number.toFixed(1))} ${spec.unit}`;
  }
  if (spec.mode === "power_factor") {
    return `PF ${number.toFixed(2)} ${spec.unit}`;
  }
  const prefix = spec.mode === "export_limit" ? "Output" : "Import";
  return `${prefix} ${Number(number.toFixed(1))} ${spec.unit}`;
}

function buildRemoteProposal(payload, mode, engineeringValue) {
  const baseline = {
    power_control_flags: remoteRawValue(payload, "power_control_flags"),
    active_export_limit_raw: remoteRawValue(payload, "active_export_limit_raw"),
    active_import_limit_raw: remoteRawValue(payload, "active_import_limit_raw"),
    reactive_power_setpoint_raw: remoteRawValue(payload, "reactive_power_setpoint_raw"),
    power_factor_setpoint_raw: remoteRawValue(payload, "power_factor_setpoint_raw"),
  };
  if (Object.values(baseline).some(value => value === null)) return null;
  const normalized = validRemoteMode(mode);
  const spec = remoteModeSpec(payload, normalized);
  const raw = Math.round(Number(engineeringValue) / spec.scale);
  if (!Number.isFinite(raw)) return null;
  const next = {...baseline};
  const baseFlags = Number(baseline.power_control_flags) & 0x0007;
  if (normalized === "reactive_q") {
    // Preserve any active-limit enable bit; select reactive Q mode.
    next.power_control_flags = (baseFlags & 0x0001) | 0x0002;
    next.reactive_power_setpoint_raw = raw;
  } else if (normalized === "power_factor") {
    // Preserve active-limit enable; bit1 enables reactive, bit2 selects PF.
    next.power_control_flags = (baseFlags & 0x0001) | 0x0006;
    next.power_factor_setpoint_raw = raw;
  } else {
    // Preserve unrelated reactive/PF mode bits while enabling active limits.
    next.power_control_flags = (baseFlags & 0x0006) | 0x0001;
    if (normalized === "export_limit") next.active_export_limit_raw = raw;
    else next.active_import_limit_raw = raw;
  }
  return next;
}

function formatRemoteRaw(raw) {
  if (raw === null || raw === undefined) return "—";
  return `0x${(Number(raw) & 0xFFFF).toString(16).toUpperCase().padStart(4, "0")}`;
}

function metricCard(key, label, unit) {
  const card = el("div", {className: "control-metric", dataset: {controlLive: key}});
  card.append(el("span", {className: "control-metric-label"}, label));
  const value = el("strong", {className: "control-metric-value"}, "—");
  card.append(value);
  if (unit) card.append(el("span", {className: "control-metric-unit"}, unit));
  state.liveNodes.set(key, value);
  return card;
}

function readbackText(parameter) {
  const readback = parameter?.latest_verified_readback || {};
  if (readback.value === null || readback.value === undefined) return "no readback";
  const raw = Array.isArray(readback.raw_hex) && readback.raw_hex.length
    ? ` raw ${readback.raw_hex.join(" ")}` : "";
  return `${readback.value} ${parameter.unit || ""}${raw} · ${formatTimestamp(readback.observed_at)}`;
}

function mountSkeleton() {
  const host = state.host;
  host.replaceChildren();
  const shell = el("div", {className: "control-shell control-inline"});

  const statusBand = el("section", {className: "control-status-band control-operator-bar",
    id: "control-operator-bar", "aria-label": "Operator status and command bar"});
  const statusTop = el("div", {className: "control-toolbar-row control-toolbar-row1"});
  const toolbarTitle = el("strong", {className: "control-toolbar-title"}, "Inverter Control");
  const statusText = el("span", {className: "control-status-text", id: "control-status-text"}, "Loading inverter control…");
  const verifiedMode = el("span", {className: "control-verified-mode", id: "control-verified-mode"}, "Operating mode —");
  const statusActions = el("div", {className: "control-operator-actions"});
  const authOpen = el("button", {type: "button", className: "control-auth-open",
    id: "control-authorize-open", "aria-expanded": "false",
    hidden: "hidden"}, "Authorize manual control");
  const emsTransferOpen = el("button", {type: "button", className: "control-auth-open",
    id: "ems-transfer-to-ems",
    title: "Save fresh verified inverter settings into the stored EMS profile (no inverter write, no EMS activation, no authority change; pending drafts are not copied)"},
    "Save current settings to EMS");
  const operatorDetails = el("details", {className: "control-operator-details",
    id: "control-operator-details"});
  const operatorDetailsSummary = el("summary", {}, "Details");
  const operatorPopover = el("div", {className: "control-operator-popover",
    id: "control-operator-popover", role: "region", "aria-label": "Operator technical details"});
  const operatorTechnical = el("div", {className: "control-operator-technical",
    id: "control-operator-technical"});
  const extensionsOpen = el("button", {type: "button",
    id: "control-extensions-open",
    title: "Open control capability maturity, configuration profiles and EMS advisory inspection"},
    "Capabilities, profiles & EMS advisory");
  operatorPopover.append(operatorTechnical, extensionsOpen);
  operatorDetails.append(operatorDetailsSummary, operatorPopover);
  statusActions.append(operatorDetails);
  const closeButton = document.getElementById("control-close");
  statusTop.append(toolbarTitle, statusText, verifiedMode, statusActions);

  const stateGrid = el("div", {className: "control-state-strip", id: "control-state-strip",
    "aria-label": "Control states"});
  const toolbarItem = (label, valueTag, valueId, text, {
    className = "", itemId = null, valueClass = "",
  } = {}) => {
    const item = el("span", {
      className: `control-toolbar-item ${className}`.trim(),
      id: itemId || undefined});
    const value = el(valueTag, {
      className: `control-state-value ${valueClass}`.trim(),
      id: valueId}, text);
    item.append(el("span", {className: "control-state-label"}, label), value);
    return {item, value};
  };

  const row2 = el("div", {className: "control-toolbar-row control-toolbar-row2"});
  const statusBadge = el("span", {className: "control-status-badge", id: "control-status-badge"}, "Loading");
  const sessionItem = toolbarItem(
    "Session", "strong", "control-session-state", "Inactive",
    {className: "control-state-item"});
  const authorizationItem = toolbarItem(
    "Authorization", "strong", "control-authorization-state", "None",
    {className: "control-state-item"});
  const experimentItem = toolbarItem(
    "Available commands", "strong", "control-budget-state", "—",
    {className: "control-toolbar-budget-item"});
  const reserveItem = toolbarItem(
    "Reserved for restoration", "strong", "control-restoration-reserve", "—",
    {className: "control-toolbar-budget-item"});
  const commandItem = el("span", {
    className: "control-toolbar-item control-state-item",
    id: "control-command-state"});
  const operatorState = el("strong", {className: "control-state-value",
    id: "control-operator-state"}, "Loading");
  const operatorStateDetail = el("span", {className: "control-state-sub",
    id: "control-operator-state-detail"}, "");
  commandItem.append(
    el("span", {className: "control-state-label"}, "Permission"),
    operatorState, operatorStateDetail);
  row2.append(statusBadge, sessionItem.item, authorizationItem.item,
    experimentItem.item, reserveItem.item, commandItem);

  const row3 = el("div", {className: "control-toolbar-row control-toolbar-row3"});
  const readinessItem = toolbarItem(
    "Readiness", "strong", "control-readiness-state", "Checking…",
    {className: "control-state-item"});
  const restorationItem = toolbarItem(
    "Manual session restoration", "strong", "control-restoration-state", "No manual session obligation",
    {className: "control-state-item", valueClass: "control-restoration-note"});
  const latestItem = toolbarItem(
    "Latest command", "strong", "control-last-command-state", "No command yet");
  const latestDetail = el("span", {className: "control-state-sub",
    id: "control-last-command-state-detail"}, "");
  latestItem.item.append(latestDetail);
  row3.append(readinessItem.item, restorationItem.item, latestItem.item);
  stateGrid.append(row2, row3);

  const budgetState = experimentItem.value;
  const restorationReserve = reserveItem.value;
  const authorizationState = authorizationItem.value;
  const sessionState = sessionItem.value;
  const readinessState = readinessItem.value;
  const restorationState = restorationItem.value;
  const latestCommandState = latestItem.value;

  const criticalAlerts = el("div", {className: "control-critical-alerts",
    id: "control-critical-alerts", role: "alert", "aria-live": "assertive"});
  const warningBanner = el("p", {className: "control-warning-banner",
    id: "control-warning-banner", role: "status", "aria-live": "polite"}, "");
  const message = el("p", {className: "control-message", id: "control-message",
    role: "status", "aria-live": "polite"}, "");
  const gridBreach = el("p", {className: "control-breach", id: "control-grid-breach"}, "");
  const energySession = el("span", {className: "control-energy-compact", id: "control-energy-session"}, "");
  const energyWindow = el("span", {className: "control-energy-compact", id: "control-energy-window"}, "");
  const energyRow = el("div", {className: "control-energy-row"});
  energyRow.append(energySession, energyWindow);
  statusBand.append(statusTop, stateGrid);

  // Session authorization stays a compact dialog opened only when needed.
  const authModal = el("div", {
    className: "control-auth-modal control-modal-standard",
    id: "control-auth-modal",
  });
  const authCard = el("section", {
    className: "control-card control-auth-dialog control-modal-card " +
      "control-modal-primary",
    id: "control-authorization-card", role: "dialog", "aria-modal": "true",
    "aria-labelledby": "control-auth-title", tabindex: "-1",
  });
  const authDialogHead = el("div", {
    className: "control-auth-dialog-head control-modal-head",
  });
  const authHeading = el("div", {className: "control-modal-heading"});
  authHeading.append(
    el("span", {className: "control-modal-eyebrow"},
      "Manual control authorization"),
    el("h3", {id: "control-auth-title"}, "Session authorization"));
  const authClose = el("button", {
    type: "button", id: "control-auth-close", className: "control-modal-close",
    "aria-label": "Close authorization dialog",
  }, "Close");
  authDialogHead.append(authHeading, authClose);
  authCard.append(authDialogHead);
  const authBody = el("div", {
    className: "control-modal-body", id: "control-auth-body",
  });
  const authSummary = el("p", {className: "control-note", id: "control-authorization-summary"}, "—");
  authBody.append(authSummary);
  const authForm = el("div", {className: "control-auth-form", id: "control-auth-form"});
  const authStandardControls = el("div", {className: "control-auth-standard-controls",
    id: "control-auth-standard-controls"});
  const authStandardTitle = el("p", {className: "control-auth-section-title",
    id: "control-auth-standard-title"}, "Included standard controls");
  const authStandardList = el("ul", {className: "control-auth-standard-list",
    id: "control-auth-standard-list"});
  authStandardControls.append(authStandardTitle, authStandardList);
  const authSetupNote = el("p", {className: "control-note", id: "control-auth-setup-note"}, "—");
  const authScopeSummary = el("div", {className: "control-auth-scope-summary",
    id: "control-auth-scope-summary"});
  const authCompatibilityNote = el("p", {className: "control-note",
    id: "control-auth-compatibility-note"}, "");
  const authFields = el("div", {className: "control-form-grid"});
  const operatorInput = el("input", {type: "text", id: "control-auth-operator", maxlength: "200",
    autocomplete: "off", readonly: "readonly"});
  const experimentInput = el("input", {type: "text", id: "control-auth-experiment", maxlength: "200", autocomplete: "off"});
  const maxCommandsInput = el("input", {type: "number", id: "control-auth-max-commands", min: "1", max: "30", step: "1"});
  const durationInput = el("input", {type: "number", id: "control-auth-duration", min: "1", max: "180", step: "1"});
  for (const [label, input] of [
    ["Experiment name", experimentInput],
    ["Duration (min)", durationInput],
    ["Command budget", maxCommandsInput],
  ]) {
    const wrap = el("label", {className: "control-field", for: input.id});
    wrap.append(el("span", {}, label), input);
    authFields.append(wrap);
  }
  const authOptional = el("div", {className: "control-auth-optional",
    id: "control-auth-optional-permissions"});
  const authAdvanced = el("details", {className: "control-auth-advanced",
    id: "control-auth-advanced-permissions"});
  const authAdvancedSummary = el("summary", {
    id: "control-auth-advanced-summary"}, "Advanced permissions");
  const authScopeCount = el("span", {className: "control-scope-count",
    id: "control-auth-scope-count", "aria-live": "polite"}, "0 selected");
  authAdvancedSummary.append(authScopeCount);
  const authScopeSelector = el("div", {className: "control-scope-selector",
    id: "control-auth-scope-selector", role: "group",
    "aria-label": "Optional command permissions"});
  const scopeOption = (id, wrapId, label, title = "") => {
    const wrap = el("div", {className: "control-scope-option-wrap",
      id: wrapId});
    const button = el("button", {type: "button", className: "control-scope-option",
      id, "aria-pressed": "false", dataset: {selected: "false"},
      title: title || label}, label);
    wrap.append(button);
    authScopeSelector.append(wrap);
    return {button, wrap};
  };
  const extendedScope = scopeOption("control-auth-extended",
    "control-auth-extended-wrap", "Extended Passive schedule");
  const extendedScopeInput = extendedScope.button;
  const extendedScopeWrap = extendedScope.wrap;
  const feedInScope = scopeOption("control-auth-feed-in",
    "control-auth-feed-in-wrap", "Feed-in limitation",
    "Self-use commissioning; ARI Passive is an explicitly qualified experimental control: command/readback/restore verified, electrical effectiveness unverified, not proven curtailment.");
  const feedInScopeInput = feedInScope.button;
  const feedInScopeWrap = feedInScope.wrap;
  const remoteOnOffScope = scopeOption("control-auth-remote-on-off",
    "control-auth-remote-on-off-wrap", "Remote start/stop");
  const remoteOnOffScopeInput = remoteOnOffScope.button;
  const remoteOnOffScopeWrap = remoteOnOffScope.wrap;
  const peakShavingModeScope = scopeOption("control-auth-peak-shaving-mode",
    "control-auth-peak-shaving-mode-wrap", "Peak Shaving mode 4",
    "Supervised Peak Shaving mode 4 (0x1110=4) selection and exact " +
      "restoration. Does not authorize persistent 0x1130/4 threshold modification.");
  const peakShavingModeScopeInput = peakShavingModeScope.button;
  const peakShavingModeScopeWrap = peakShavingModeScope.wrap;
  const peakShavingScope = scopeOption("control-auth-peak-shaving",
    "control-auth-peak-shaving-wrap", "Persistent thresholds",
    "Persistent Peak Shaving 0x1130/4 thresholds modification " +
      "(NVM-persistent; accepted classification B retains configured " +
      "thresholds when returning to the original mode). Does not authorize " +
      "Peak Shaving mode selection/restoration.");
  const peakShavingScopeInput = peakShavingScope.button;
  const peakShavingScopeWrap = peakShavingScope.wrap;
  authAdvanced.append(authAdvancedSummary, authScopeSelector);
  authOptional.append(authAdvanced);
  const authorizeAck = el("input", {type: "checkbox", id: "control-authorize-ack"});
  const authorizeAckText = el("span", {id: "control-authorize-ack-text"}, "");
  const authorizeAckLabel = el("label", {className: "control-check", for: "control-authorize-ack"});
  authorizeAckLabel.append(authorizeAck, authorizeAckText);
  const authButtons = el("div", {
    className: "control-button-row control-modal-footer",
    id: "control-auth-footer",
  });
  const authorizeStart = el("button", {type: "button", className: "control-primary", id: "control-authorize-start"}, "Authorize & start session");
  const authorizeRestore = el("button", {type: "button", className: "control-primary",
    id: "control-authorize-restore"}, "Authorize restoration & finish");
  const startSession = el("button", {type: "button", className: "control-primary", id: "control-start-session"}, "Start session");
  const cancelAuth = el("button", {type: "button", id: "control-cancel-auth"}, "Cancel authorization");
  authButtons.append(authorizeStart, authorizeRestore, startSession, cancelAuth);
  const authTechnical = el("details", {className: "control-technical-details",
    id: "control-auth-technical"});
  authTechnical.append(el("summary", {}, "Technical authorization details"));
  const authTechnicalBody = el("div", {className: "control-technical-body",
    id: "control-auth-technical-body"});
  const authTechnicalGrid = el("div", {className: "control-form-grid"});
  const operatorWrap = el("label", {className: "control-field", for: operatorInput.id});
  operatorWrap.append(el("span", {}, "Operator identity (existing workstation identity)"), operatorInput);
  authTechnicalGrid.append(operatorWrap);
  const authPolicyDescription = el("p", {className: "control-note control-policy-description",
    id: "control-policy-description"}, "");
  const authPolicyLimits = el("p", {className: "control-note control-policy-limits",
    id: "control-policy-limits"}, "");
  const authValidityDetail = el("p", {className: "control-note", id: "control-auth-validity-detail"}, "");
  authTechnicalBody.append(authTechnicalGrid, authStandardControls, authSetupNote,
    authScopeSummary, authCompatibilityNote, authPolicyDescription,
    authPolicyLimits, authValidityDetail);
  authTechnical.append(authTechnicalBody);
  authForm.append(authFields, authOptional, authorizeAckLabel, authTechnical);
  const authStatusDetail = el("p", {className: "control-note", id: "control-auth-status-detail"}, "");
  authBody.append(authForm, authStatusDetail);
  authCard.append(authBody, authButtons);
  authModal.append(authCard);
  authModal.hidden = true;

  // Compact verified manual -> EMS shadow reference transfer dialog.
  const emsTransferModal = el("div", {
    className: "control-auth-modal control-modal-standard",
    id: "control-ems-transfer-modal",
  });
  emsTransferModal.hidden = true;
  const emsTransferCard = el("section", {
    className: "control-card control-auth-dialog control-ems-transfer-dialog " +
      "control-modal-card control-modal-primary",
    id: "control-ems-transfer-card", role: "dialog", "aria-modal": "true",
    "aria-labelledby": "control-ems-transfer-title", tabindex: "-1",
  });
  const emsTransferHead = el("div", {
    className: "control-auth-dialog-head control-modal-head",
  });
  const emsTransferHeading = el("div", {className: "control-modal-heading"});
  emsTransferHeading.append(
    el("span", {className: "control-modal-eyebrow"},
      "Save verified manual settings"),
    el("h3", {id: "control-ems-transfer-title"},
      "Save current settings to EMS"));
  const emsTransferClose = el("button", {
    type: "button", id: "control-ems-transfer-close",
    className: "control-modal-close",
    "aria-label": "Close transfer to EMS dialog",
  }, "Close");
  emsTransferHead.append(emsTransferHeading, emsTransferClose);
  const emsTransferBody = el("div", {
    className: "control-ems-transfer-body control-modal-body",
    id: "control-ems-transfer-body", "aria-live": "polite",
  });
  emsTransferCard.append(emsTransferHead, emsTransferBody);
  emsTransferModal.append(emsTransferCard);

  const settingsGrid = el("div", {className: "control-inline-grid"});
  const settingsStatus = el("p", {className: "control-note control-inline-status",
    id: "control-settings-status"}, "—");

  // Operating mode — first control; overall energy management strategy.
  const settingsCard = el("section", {className: "control-card", id: "control-settings-card",
    title: "Operating mode: overall energy management strategy · register 0x1110/1"});
  const modeHeading = el("div", {className: "control-setting-heading"});
  modeHeading.append(el("h4", {}, "Operating mode"),
    el("span", {className: "control-target-scope", id: "control-mode-scope"},
      "Overall energy management"),
    el("strong", {className: "control-mode-actual", id: "control-mode-actual"}, "—"));
  const modeRow = el("div", {className: "control-setting-row control-mode-row"});
  const modeSegmented = el("div", {className: "control-mode-segmented",
    id: "control-mode-segmented", role: "radiogroup",
    "aria-label": "Selected operating mode"});
  const modeSegments = {};
  const modeChoices = [
    ["0", "Self-use (0)", "Inverter manages charging and grid exchange"],
    ["3", "Passive (3)", "External schedule sets Grid power target and battery limits"],
    ["4", "Peak Shaving (4)", "Advanced import/export threshold mode"],
  ];
  for (const [value, label, detail] of modeChoices) {
    const segment = el("button", {type: "button", className: "control-mode-segment",
      id: `control-mode-segment-${value}`, dataset: {mode: value},
      role: "radio", "aria-checked": "false"});
    segment.append(
      el("strong", {className: "control-mode-segment-title"}, label),
      el("span", {className: "control-mode-segment-detail"}, detail));
    modeSegments[value] = segment;
    modeSegmented.append(segment);
  }
  const modeSelect = el("select", {id: "control-mode-select",
    "aria-label": "Inverter operating mode", hidden: "hidden", tabindex: "-1"});
  modeSelect.append(el("option", {value: "0"}, "Self-use (0)"),
                     el("option", {value: "3"}, "Passive (3)"),
                     el("option", {value: "4"}, "Peak Shaving (4)"));
  const modeApply = el("button", {type: "button", className: "control-apply",
    id: "control-mode-apply", hidden: "hidden"}, "Apply mode");
  const modeVerified = el("span", {className: "control-verified", id: "control-mode-verified"}, "Verified: —");
  const modeDescription = el("p", {className: "control-target-desc control-mode-desc",
    id: "control-mode-description"},
    "Choose an operating mode. Selecting an operating mode never sends a command; review the destination and confirm before applying.");
  modeRow.append(modeSegmented, modeSelect, modeApply);
  const scheduleHint = el("span", {className: "control-inline-hint", id: "control-schedule-hint", hidden: true}, "");
  const modeNote = el("p", {className: "control-note control-note-compact", id: "control-mode-availability", hidden: true}, "");
  const modeChoiceCard = el("section", {
    className: "control-card control-mode-choice-card", id: "control-mode-choice-card",
    title: "Operating mode: overall energy management strategy · register 0x1110/1",
  });
  modeChoiceCard.append(modeHeading, modeRow, modeVerified, modeDescription, modeNote);
  const selfUseBlock = el("section", {className: "control-mode-settings control-self-use-block",
    id: "control-self-use-block", hidden: true});
  selfUseBlock.append(
    el("h4", {}, "Self-use"),
    el("p", {className: "control-target-desc", id: "control-self-use-description"},
      "Autonomous operation. The inverter manages battery charging and grid exchange using its own Self-use settings."));
  // Compact Peak Shaving table: Passive-like three-column layout; all
  // register/firmware/restoration engineering detail stays in Technical details.
  const peakShavingBlock = el("section", {className: "control-peak-shaving-block",
    id: "control-peak-shaving-block", hidden: true});
  const peakHeading = el("div", {className: "control-setting-heading control-peak-heading"});
  const peakTag = el("span", {className: "control-commission-tag",
    id: "control-peak-tag"}, "Not commissioned");
  peakHeading.append(el("h4", {}, "Peak Shaving"), peakTag);

  const peakTable = el("div", {className: "control-peak-table", role: "table",
    "aria-label": "Peak Shaving thresholds"});
  const peakTableHead = el("div", {className: "control-peak-table-head", role: "row"});
  for (const label of ["Parameter", "Verified", "Desired"]) {
    peakTableHead.append(el("span", {role: "columnheader"}, label));
  }
  const peakFields = el("div", {className: "control-peak-fields", role: "rowgroup"});
  const peakRows = {};
  for (const spec of PEAK_SHAVING_FIELDS) {
    const setting = el("span", {className: "control-peak-setting",
      role: "rowheader", title: spec.tooltip || spec.title}, spec.title);
    const actual = el("span", {className: "control-peak-current",
      id: `control-${spec.short}-actual`, role: "cell"}, "—");
    const input = el("input", {type: "number", id: `control-${spec.short}-value`,
      step: "1", min: "100", max: "65535", value: "100", inputmode: "numeric",
      "aria-label": `${spec.title} proposed persistent value in watts`});
    const proposed = el("span", {className: "control-peak-proposed",
      id: `control-${spec.short}-proposed`, role: "cell"});
    proposed.append(input, el("span", {className: "control-unit"}, "W"));
    const row = el("div", {className: "control-peak-row",
      dataset: {threshold: spec.key}, role: "row"});
    row.append(setting, actual, proposed);
    peakFields.append(row);
    peakRows[spec.key] = {actual, input, row};
  }
  peakTable.append(peakTableHead, peakFields);

  const peakWarning = el("p", {
    className: "control-peak-warning", id: "control-peak-persistence-warning"},
    "Persistent configuration (distinct from temporary experimental commands): " +
    "applied thresholds remain stored in the inverter after restart.");
  const peakStatus = el("p", {className: "control-peak-status",
    id: "control-peak-status"}, "");
  const peakValidation = el("p", {className: "control-peak-validation",
    id: "control-peak-validation", hidden: true}, "");
  const peakActions = el("div", {className: "control-schedule-actions control-peak-actions"});
  const peakApply = el("button", {type: "button", className: "control-apply",
    id: "control-peak-apply", hidden: "hidden"}, "Apply persistent settings");
  peakActions.append(peakApply, peakStatus);

  const peakTechnical = el("details", {className: "control-technical-details",
    id: "control-peak-technical"});
  const peakTechnicalBody = el("div", {
    className: "control-technical-body control-peak-technical-body",
    id: "control-peak-technical-body"});
  const peakCurrentMode = el("p", {className: "control-peak-tech-line",
    id: "control-peak-current-mode"}, "Current operating mode: —");
  const peakReadback = el("p", {className: "control-peak-tech-line control-schedule-readback",
    id: "control-peak-readback"}, "Latest readback: —");
  const peakRangeNote = el("p", {className: "control-peak-tech-line",
    id: "control-peak-range-note"}, "");
  const peakDirectionNote = el("p", {className: "control-peak-tech-line",
    id: "control-peak-direction-note"}, "");
  const peakLcdNote = el("p", {className: "control-peak-tech-line",
    id: "control-peak-lcd-note"},
    "Local LCD editor: 0.1 kW steps; opening it initializes the second edit value to 100 W " +
    "without saving, and confirming writes both values to non-volatile memory and selects mode 4.");
  const peakCapabilityNote = el("p", {className: "control-peak-tech-line",
    id: "control-peak-capability-note"}, "");
  const peakOrderingNote = el("p", {className: "control-peak-tech-line",
    id: "control-peak-ordering-note"}, "");
  peakTechnicalBody.append(peakCurrentMode, peakReadback, peakRangeNote,
    peakDirectionNote, peakLcdNote, peakCapabilityNote, peakOrderingNote);
  peakTechnical.append(el("summary", {}, "Technical details"), peakTechnicalBody);
  peakShavingBlock.append(peakHeading, peakTable, peakWarning, peakValidation,
    peakActions, peakTechnical);
  settingsCard.append(selfUseBlock, peakShavingBlock);

  // Grid (PCC) — Gdes Passive target and feed-in limitation share the grid
  // connection point, but remain separate commands and authorization scopes.
  const gridBlock = el("section", {className: "control-card control-grid-block",
    id: "control-grid-block",
    title: "Grid (PCC) feed-in limitation (0x1023/2)"});
  const gridHeading = el("div", {className: "control-setting-heading"});
  gridHeading.append(el("h4", {}, "Grid connection"));
  const gridDescription = el("p", {className: "control-target-desc",
    id: "control-grid-description"},
    "Feed-in limitation at the grid connection point (PCC).");
  const gdesGroup = el("div", {className: "control-target-group",
    id: "control-gdes-group", dataset: {target: "grid-pcc"}});

  // Passive schedule — Gdes, Blo and Bup are one atomic six-word write.
  const scheduleBlock = el("section", {className: "control-card control-setting-block control-passive-block",
    id: "control-schedule-block", dataset: {target: "passive"},
    title: "Passive schedule: Grid power target (0x1187/2), Battery minimum (0x1189/2) and Maximum battery charging power (0x118B/2), applied atomically in 0x1187/6"});
  const scheduleHeading = el("div", {className: "control-setting-heading"});
  scheduleHeading.append(el("h4", {}, "Passive settings"),
    el("span", {className: "control-target-scope"}, "Atomic 0x1187/6 block"));
  const batteryDescription = el("p", {className: "control-target-desc",
    id: "control-battery-description"},
    "One atomic write sets all three Passive parameters. Command signs differ from measured SOFAR PCC telemetry.");
  const scheduleBody = el("div", {id: "control-schedule-body"});
  const scheduleHead = el("div", {className: "control-schedule-head", role: "row"});
  for (const label of ["Parameter", "Verified", "Desired"]) {
    scheduleHead.append(el("span", {role: "columnheader"}, label));
  }
  scheduleBody.append(scheduleHead);
  const scheduleRows = {};
  for (const spec of SCHEDULE_FIELDS) {
    const actual = el("span", {className: "control-schedule-actual",
      id: spec.key === "bup_w" ? "control-bup-actual-value" : `control-${spec.short}-actual`,
    }, "Measured: —");
    const proposed = el("span", {className: "control-schedule-proposed",
      id: `control-${spec.short}-proposed`}, "Desired: —");
    const verified = el("span", {className: "control-schedule-verified",
      id: `control-${spec.short}-verified`}, "Verified: —");
    const title = el("div", {className: "control-schedule-title", title: spec.tooltip});
    title.append(el("strong", {}, spec.title),
      el("span", {}, spec.semantics), actual);
    const slider = el("input", {type: "range", id: `control-${spec.short}-slider`,
      step: "1", value: "0", "aria-label": `${spec.title} slider watts`});
    const number = el("input", {type: "text", inputmode: "numeric",
      pattern: "[+-]?[0-9]*", className: "control-schedule-number",
      id: `control-${spec.short}-number`, step: "1", value: "0",
      "aria-label": `${spec.title} precise watts`});
    const desiredCell = el("div", {className: "control-schedule-controls"});
    desiredCell.append(proposed, number, el("span", {className: "control-unit"}, "W"));
    const row = el("div", {className: "control-schedule-row", dataset: {schedule: spec.key},
      title: spec.tooltip});
    row.append(title, verified, desiredCell, slider);
    (spec.key === "gdes_w" ? gdesGroup : scheduleBody).append(row);
    scheduleRows[spec.key] = {actual, proposed, verified, slider, number, row};
  }
  scheduleBody.insertBefore(gdesGroup, scheduleHead.nextSibling);
  const extendedScheduleBlock = el("div", {className: "control-extended-schedule",
    id: "control-extended-schedule", hidden: true});
  extendedScheduleBlock.append(el("p", {className: "control-note control-note-compact",
    id: "control-extended-schedule-note"},
    "Not physically commissioned · sign/scope unverified."));
  const extendedRows = {};
  for (const spec of EXTENDED_SCHEDULE_FIELDS) {
    const actual = el("span", {className: "control-schedule-actual",
      id: `control-${spec.short}-actual`}, "Actual: —");
    const verified = el("span", {className: "control-schedule-verified",
      id: `control-${spec.short}-verified`}, "Verified: —");
    const stats = el("div", {className: "control-schedule-stats",
      id: `control-${spec.short}-stats`});
    stats.append(actual, verified);
    const title = el("div", {className: "control-schedule-title",
      title: "V1.41/V1.43 signed I32 W field; sign/scope conflict with 2021 definitions unresolved"});
    title.append(el("strong", {}, spec.title), el("span", {}, spec.semantics));
    const number = el("input", {type: "text", inputmode: "numeric",
      pattern: "[+-]?[0-9]*", className: "control-schedule-number",
      id: `control-${spec.short}-number`, step: "1", value: "0",
      "aria-label": `${spec.title} watts`});
    const row = el("div", {className: "control-schedule-row control-extended-schedule-row",
      dataset: {extendedSchedule: spec.key}});
    row.append(title, stats, number, el("span", {className: "control-unit"}, "W"));
    extendedScheduleBlock.append(row);
    extendedRows[spec.key] = {actual, verified, number, row};
  }
  const extendedApply = el("button", {type: "button", className: "control-apply",
    id: "control-extended-apply", hidden: "hidden"}, "Apply extended schedule");
  const extendedReadback = el("span", {className: "control-verified control-schedule-readback",
    id: "control-extended-readback"}, "");
  const extendedActions = el("div", {className: "control-schedule-actions"});
  extendedActions.append(extendedApply, extendedReadback);
  extendedScheduleBlock.append(extendedActions);

  const bupApply = el("button", {type: "button", className: "control-apply",
    id: "control-bup-apply", hidden: "hidden",
    title: "Apply Grid power target, Battery minimum and Maximum battery charging power together in one atomic six-word FC16 0x1187/6 block"},
    "Apply schedule");
  const bupModeHint = el("span", {className: "control-verified control-mode-required",
    id: "control-bup-mode-hint"}, "");
  const scheduleActions = el("div", {className: "control-schedule-actions"});
  scheduleActions.append(bupApply, bupModeHint);
  const bupReadback = el("span", {className: "control-verified control-schedule-readback",
    id: "control-bup-readback"}, "Latest readback: —");
  scheduleActions.append(bupReadback);
  const scheduleAtomicNote = el("p", {className: "control-note control-note-compact control-schedule-atomic-note",
    id: "control-schedule-atomic-note"},
    "Grid power target, Battery minimum and Maximum battery charging power are " +
    "applied together as one atomic 0x1187/6 block. Command signs: Grid power " +
    "target positive import / negative export; Battery minimum positive charge / " +
    "negative discharge; Maximum battery charging power is the positive charging " +
    "ceiling. Measured SOFAR PCC telemetry uses its own reported sign convention.");
  scheduleBody.append(scheduleAtomicNote, scheduleActions);
  scheduleBlock.append(scheduleHeading, batteryDescription, scheduleBody);
  settingsCard.append(scheduleBlock);

  // Inverter AC — active limits, reactive Q and power factor targets at the
  // inverter AC terminals via one atomic five-word 0x1105/5 block.
  const remoteBlock = el("section", {className: "control-card control-remote-block", id: "control-remote-block",
    title: "Inverter AC terminals: active output/input limits, reactive Q and power factor targets · five-word 0x1105/5 block"});
  const remoteHeading = el("div", {className: "control-setting-heading"});
  remoteHeading.append(el("h4", {}, "Inverter AC"),
    el("span", {className: "control-actual-line", id: "control-remote-state"}, "—"));
  const remoteDescription = el("p", {className: "control-target-desc",
    id: "control-remote-description"},
    "Reactive Q target at the inverter AC terminals; Q/PF targets are mutually exclusive.");
  const remoteProposed = el("div", {className: "control-kpi-value control-verified-proposed",
    id: "control-remote-proposed"}, "Desired Q target: —");
  const remoteVerified = el("div", {className: "control-kpi-value control-verified-command",
    id: "control-remote-verified"}, "Verified Q target: —");
  const remoteActual = el("div", {className: "control-kpi-value control-verified-measurement",
    id: "control-remote-actual"}, "Measured inverter Q total: —");
  const remoteKpis = el("div", {className: "control-reactive-kpis"});
  const proposedCell = el("div", {className: "control-kpi"});
  proposedCell.append(remoteProposed);
  const verifiedCell = el("div", {className: "control-kpi"});
  verifiedCell.append(remoteVerified);
  const actualCell = el("div", {className: "control-kpi control-kpi-measured"});
  actualCell.append(remoteActual);
  remoteKpis.append(proposedCell, verifiedCell, actualCell);

  const remoteModeSelect = el("select", {
    id: "control-remote-mode", "aria-label": "Inverter AC target function"});
  const remoteModeRow = el("div", {className: "control-setting-row control-remote-mode-row"});
  remoteModeRow.append(el("label", {className: "control-fine-label", for: "control-remote-mode"},
    "Regulation function"), remoteModeSelect);

  const remoteMinus = el("button", {type: "button", className: "control-step-button",
    id: "control-reactive-minus", "aria-label": "Decrease requested Q target by 0.1 percent"}, "−0.1");
  const remoteValue = el("input", {type: "number", id: "control-remote-value",
    step: "0.1", value: "0", inputmode: "decimal",
    "aria-label": "Reactive power target percent, 0.1 percent steps"});
  const remoteUnit = el("span", {className: "control-unit", id: "control-remote-unit"}, "%");
  const remotePlus = el("button", {type: "button", className: "control-step-button",
    id: "control-reactive-plus", "aria-label": "Increase requested Q target by 0.1 percent"}, "+0.1");
  const remoteApply = el("button", {type: "button", className: "control-apply control-apply-primary",
    id: "control-remote-apply", hidden: "hidden"}, "Apply reactive Q");
  const reactiveInputRow = el("div", {className: "control-reactive-input-row"});
  reactiveInputRow.append(remoteMinus, remoteValue, remoteUnit, remotePlus, remoteApply);
  const remoteSlider = el("input", {type: "range", id: "control-reactive-slider",
    step: "0.1", value: "0", "aria-label": "Fine reactive power target adjustment percent"});
  const fineLabel = el("span", {className: "control-fine-label",
    id: "control-reactive-fine-label"}, "Fine adjustment around verified target");
  const fineRow = el("div", {className: "control-fine-row"});
  fineRow.append(fineLabel, remoteSlider);
  const remoteNote = el("p", {className: "control-note control-note-compact", id: "control-remote-note"}, "");
  const preparedRows = el("div", {className: "control-prepared-grid"});
  preparedRows.append(el("span", {className: "control-prepared-title",
    id: "control-prepared-title"}, "Verified readback targets"));
  const preparedSpecs = [
    ["control-pf", "Power factor target", "p.u.",
      "Inverter AC power factor target · register 0x1109, five-word 0x1105/5 block"],
    ["control-import", "Active input limit", "%",
      "Inverter AC active input limit · register 0x1107, five-word 0x1105/5 block"],
    ["control-export", "Active output limit", "%",
      "Inverter AC active output limit · register 0x1106, five-word 0x1105/5 block"],
  ];
  const preparedInputs = {};
  for (const [id, label, unit, tooltip] of preparedSpecs) {
    const row = el("div", {className: "control-prepared-row", title: tooltip});
    const name = el("span", {className: "control-prepared-label"}, label);
    const value = el("strong", {className: "control-prepared-value", id: `${id}-value`}, "—");
    row.append(name, value, el("span", {className: "control-unit"}, unit));
    preparedRows.append(row);
    preparedInputs[id] = value;
  }
  // Feed-in limitation lives at Grid (PCC), not with Inverter AC targets.
  const feedInBlock = el("div", {className: "control-feed-in-block",
    id: "control-feed-in-block", hidden: true});
  const feedInHeading = el("div", {className: "control-setting-heading",
    title: "Grid (PCC) feed-in limitation · registers 0x1023/2; mode-specific commissioning (ARI Passive experimental; electrical effectiveness unverified)"});
  feedInHeading.append(el("strong", {}, "Feed-in limitation"),
    el("span", {className: "control-commission-tag",
      id: "control-feed-in-tag"}, "Awaiting commissioning"));
  const feedInDescription = el("p", {className: "control-target-desc",
    id: "control-feed-in-description"},
    "Limits active power exported at the grid connection point (PCC).");
  const feedInRow = el("div", {className: "control-setting-row control-feed-in-row"});
  const feedInMode = el("select", {id: "control-feed-in-mode",
    "aria-label": "Feed-in limitation mode",
    title: "Feed-in limitation mode at Grid (PCC) · register 0x1023/2"});
  feedInMode.append(
    el("option", {value: "0"}, "0 · Disabled"),
    el("option", {value: "1"}, "1 · Default feed-in / anti-backflow"),
  );
  const feedInPower = el("input", {type: "number", id: "control-feed-in-power",
    step: "100", min: "0", value: "0", "aria-label": "Feed-in power limit watts",
    title: "Grid (PCC) feed-in power limit in W · register 0x1024"});
  const feedInApply = el("button", {type: "button", className: "control-apply",
    id: "control-feed-in-apply", hidden: "hidden",
    title: "Apply Grid (PCC) feed-in limitation as one 0x1023/2 block"}, "Apply feed-in limit");
  feedInRow.append(feedInMode, feedInPower, el("span", {className: "control-unit"}, "W"),
    feedInApply);
  const feedInNote = el("p", {className: "control-note control-note-compact",
    id: "control-feed-in-note"}, "");
  feedInBlock.append(feedInHeading, feedInDescription, feedInRow, feedInNote);
  gridBlock.append(gridHeading, gridDescription, feedInBlock);
  const remoteOnOffNormalSlot = el("div", {className: "control-remote-on-off-slot",
    id: "control-remote-on-off-normal-slot", hidden: true});
  const remoteTechnicalDetails = el("details", {className: "control-technical-details",
    id: "control-remote-technical"});
  remoteTechnicalDetails.append(el("summary", {}, "Technical target & raw readback details"));
  const remoteTechnicalBody = el("div", {className: "control-technical-body",
    id: "control-remote-technical-body"}, "—");
  remoteTechnicalDetails.append(remoteTechnicalBody);
  remoteBlock.append(remoteHeading, remoteDescription, remoteModeRow, remoteKpis,
    reactiveInputRow, fineRow, remoteNote, preparedRows, remoteOnOffNormalSlot,
    remoteTechnicalDetails);

  // Explicit commissioning section: uncommissioned/mode-limited functions stay
  // accessible here instead of being mixed with normally available controls.
  const commissioning = el("details", {className: "control-card control-commissioning",
    id: "control-commissioning"});
  const commissioningSummary = el("summary", {className: "control-commissioning-summary"});
  commissioningSummary.append(el("strong", {}, "Commissioning"),
    el("span", {className: "control-commissioning-count",
      id: "control-commissioning-count"}, ""));
  const commissioningBody = el("div", {className: "control-commissioning-body"});
  const commissioningFunctions = el("div", {className: "control-commissioning-list",
    id: "control-commissioning-functions"});
  const commissioningRemote = el("div", {className: "control-commissioning-remote",
    id: "control-commissioning-remote"});
  const commissioningRemoteHeading = el("div", {className: "control-setting-heading"});
  commissioningRemoteHeading.append(el("strong", {}, "Inverter AC commissioning"),
    el("span", {className: "control-verified", id: "control-commissioning-remote-status"}, "—"));
  const commissioningRemoteRow = el("div", {className: "control-setting-row"});
  const commissioningRemoteMode = el("select", {
    id: "control-commissioning-remote-mode",
    "aria-label": "Commissioning Inverter AC target function"});
  const commissioningRemoteValue = el("input", {type: "number",
    id: "control-commissioning-remote-value", step: "0.1", value: "0",
    inputmode: "decimal", "aria-label": "Commissioning Inverter AC target"});
  const commissioningRemoteUnit = el("span", {className: "control-unit",
    id: "control-commissioning-remote-unit"}, "%");
  const commissioningRemoteApply = el("button", {type: "button",
    className: "control-apply", id: "control-commissioning-remote-apply", hidden: "hidden"}, "Apply");
  commissioningRemoteRow.append(commissioningRemoteMode, commissioningRemoteValue,
    commissioningRemoteUnit, commissioningRemoteApply);
  const commissioningRemoteNote = el("p", {className: "control-note control-note-compact",
    id: "control-commissioning-remote-note"}, "");
  const commissioningRemoteReadback = el("span", {className: "control-verified",
    id: "control-commissioning-remote-readback"}, "Verified: —");
  commissioningRemote.append(commissioningRemoteHeading, commissioningRemoteRow,
    commissioningRemoteReadback, commissioningRemoteNote);
  const remoteOnOffBlock = el("div", {className: "control-remote-on-off-block",
    id: "control-remote-on-off-block", hidden: true});
  const remoteOnOffHeading = el("div", {className: "control-setting-heading"});
  const remoteOnOffTag = el("span", {className: "control-commission-tag",
    id: "control-remote-on-off-tag"}, "Awaiting commissioning");
  remoteOnOffHeading.append(el("strong", {}, "Remote on/off (0x1104/1)"),
    remoteOnOffTag);
  const remoteOnOffDescription = el("p", {className: "control-target-desc",
    id: "control-remote-on-off-description"},
    "Operational start/stop at the inverter AC output; not electrical isolation. " +
    "Expected RemoteShutdown fault 162 may appear only while intentionally " +
    "stopped and must clear after restore; other faults remain unexpected.");
  const remoteOnOffRow = el("div", {className: "control-setting-row control-remote-on-off-row"});
  const remoteOnOffSelect = el("select", {id: "control-remote-on-off-value",
    "aria-label": "Remote on/off control value"});
  remoteOnOffSelect.append(
    el("option", {value: "1"}, "1 · Power on"),
    el("option", {value: "0"}, "0 · Power off (operational stop only)"),
  );
  const remoteOnOffApply = el("button", {type: "button", className: "control-apply",
    id: "control-remote-on-off-apply", hidden: "hidden"}, "Apply remote on/off");
  remoteOnOffRow.append(remoteOnOffSelect, remoteOnOffApply);
  const remoteOnOffReadback = el("span", {className: "control-verified",
    id: "control-remote-on-off-readback"}, "Verified: —");
  const remoteOnOffNote = el("p", {className: "control-note control-note-compact",
    id: "control-remote-on-off-note"}, "");
  remoteOnOffBlock.append(remoteOnOffHeading, remoteOnOffDescription,
    remoteOnOffRow, remoteOnOffReadback, remoteOnOffNote);
  const remoteOnOffCommissioningSlot = el("div", {className: "control-remote-on-off-slot",
    id: "control-remote-on-off-commissioning-slot", hidden: true});
  commissioningBody.append(commissioningFunctions, commissioningRemote,
    remoteOnOffCommissioningSlot);
  commissioning.append(commissioningSummary, commissioningBody);

  // Experiment observation summary + expandable full criteria table.
  const experimentCard = el("section", {
    className: "control-card control-experiment", id: "control-experiment-card"});
  const experimentHeading = el("div", {className: "control-setting-heading"});
  const experimentPolicy = el("span", {className: "control-commission-tag",
    id: "control-experiment-policy",
    title: "Experimental policy fixed when authorization and session start"}, "Policy —");
  experimentHeading.append(el("h4", {}, "Experiment observation"), experimentPolicy);
  const policySummary = el("p", {className: "control-policy-summary",
    id: "control-policy-summary"}, "");
  const workflow = el("div", {className: "control-workflow", id: "control-workflow"});
  const workflowSummary = el("p", {className: "control-workflow-summary",
    id: "control-workflow-summary"}, "No active session.");
  const baselineRecapture = el("button", {type: "button", className: "control-apply",
    id: "control-baseline-recapture",
    title: "Capture or recapture the server-side research baseline used by experimental criteria; separate from the instrument display baseline above the AC tables"}, "Capture research baseline");
  const experimentActions = el("div", {className: "control-button-row control-experiment-actions"});
  experimentActions.append(baselineRecapture);
  const experimentStatus = el("div", {className: "control-experiment-status"});
  experimentStatus.append(workflowSummary, experimentActions);

  const summaryCells = {};
  const makeSummaryCell = (key, label, id) => {
    const cell = el("div", {className: "control-summary-cell", dataset: {summary: key}});
    const value = el("strong", {className: "control-summary-value", id}, "—");
    const meta = el("span", {className: "control-summary-meta"}, "");
    cell.append(el("span", {className: "control-summary-label"}, label), value, meta);
    summaryCells[key] = {cell, label, value, meta};
    return cell;
  };
  const summaryGrid = el("div", {className: "control-summary-grid", id: "control-summary-grid"});
  summaryGrid.append(
    makeSummaryCell("now", "Grid now", "control-summary-now"),
    makeSummaryCell("battery", "Battery charging", "control-summary-battery"),
    makeSummaryCell("additional", "Additional import", "control-summary-additional"),
    makeSummaryCell("pv", "DC input power", "control-summary-pv"),
    makeSummaryCell("load", "Signed LOAD", "control-summary-load"),
    makeSummaryCell("observation", "Duration", "control-summary-observation"),
    makeSummaryCell("criteria", "Criteria", "control-summary-criteria"),
    makeSummaryCell("rolling", "Rolling mean (3)", "control-summary-rolling"),
  );

  const criteriaDetails = el("details", {className: "control-criteria-details",
    id: "control-criteria-details"});
  const criteriaDetailsSummary = el("summary", {id: "control-criteria-details-summary"},
    "Criteria, policy & energy details");
  const criteriaCurrent = el("span", {className: "control-criteria-current",
    id: "control-criteria-current"}, "");
  const flowEnergy = el("p", {className: "control-note control-note-compact",
    id: "control-flow-energy"}, "");
  const policyDetails = el("p", {className: "control-note control-note-compact",
    id: "control-policy-details"}, "");
  const protectionsNote = el("p", {className: "control-note control-note-compact",
    id: "control-protections-note"}, "");
  const criteriaRows = el("div", {className: "control-criteria-rows",
    id: "control-criteria-rows"});
  const criteriaConfig = el("details", {className: "control-criteria-config",
    id: "control-criteria-config"});
  const criteriaConfigSummary = el("summary", {id: "control-criteria-config-summary"},
    "Criteria margins & research baseline limits");
  criteriaConfig.append(criteriaConfigSummary);
  const criteriaGrid = el("div", {className: "control-criteria-grid"});
  const criteriaInputs = {};
  for (const [key, label, unit, step] of CRITERIA_SPECS) {
    const input = el("input", {type: "number", id: `control-criteria-${key}`,
      step, "aria-label": `${label} ${unit}`});
    const wrap = el("label", {className: "control-field", for: input.id});
    wrap.append(el("span", {}, `${label} (${unit})`), input);
    criteriaGrid.append(wrap);
    criteriaInputs[key] = input;
  }
  const criteriaSave = el("button", {type: "button", className: "control-apply",
    id: "control-criteria-save"}, "Save criteria");
  const criteriaActions = el("div", {className: "control-button-row"});
  criteriaActions.append(criteriaSave);
  criteriaConfig.append(criteriaGrid, criteriaActions);
  criteriaDetails.append(criteriaDetailsSummary, criteriaCurrent, flowEnergy,
    energyRow, policyDetails, criteriaRows, protectionsNote, criteriaConfig);
  experimentCard.append(experimentHeading, policySummary, workflow, experimentStatus, summaryGrid,
    criteriaDetails);

  const acLoadScopeNote = el("p", {className: "control-scope-note control-monitoring-scope",
    id: "control-ac-load-scope"},
    "AC LOAD / EPS: monitoring only · no independently commissioned direct power control.");
  const advanced = el("details", {className: "control-card control-advanced-card",
    id: "control-advanced"});
  advanced.append(el("summary", {className: "control-advanced-summary",
    id: "control-advanced-summary"}, "Advanced controls"));
  const advancedBody = el("div", {className: "control-advanced-body",
    id: "control-advanced-body"});
  advancedBody.append(remoteBlock, gridBlock, extendedScheduleBlock,
    commissioning);
  advanced.append(advancedBody);

  const changeBar = el("section", {className: "control-change-bar",
    id: "control-change-bar", "aria-label": "Pending changes and primary apply actions"});
  const pendingSummary = el("div", {className: "control-pending-summary",
    id: "control-pending-summary", role: "status", "aria-live": "polite"}, "No pending changes");
  const pendingSteps = el("div", {className: "control-pending-steps",
    id: "control-pending-steps", hidden: true});
  const pendingDestination = el("p", {className: "control-pending-destination",
    id: "control-pending-destination", hidden: true});
  const applyReason = el("p", {className: "control-apply-reason",
    id: "control-apply-reason", role: "status", "aria-live": "polite"}, "");
  const changeActions = el("div", {className: "control-change-actions"});
  const applyChanges = el("button", {type: "button",
    className: "control-apply control-primary control-apply-changes",
    id: "control-apply-changes"}, "Apply changes");
  const discardChanges = el("button", {type: "button",
    className: "control-apply control-discard-changes",
    id: "control-discard-changes"}, "Discard changes");
  changeActions.append(applyChanges, discardChanges);
  changeBar.append(el("span", {className: "control-change-label"}, "Pending changes"),
    pendingSummary, pendingSteps, pendingDestination, applyReason, changeActions);

  const controlsColumn = el("div", {className: "control-controls-column"});
  controlsColumn.append(settingsCard, advanced, acLoadScopeNote);
  const liveStrip = el("section", {className: "control-card control-live-strip",
    id: "control-live-strip", "aria-label": "Live electrical measurements"});
  const liveHeading = el("div", {className: "control-setting-heading"});
  liveHeading.append(el("h4", {}, "Live electrical response"));
  const liveGrid = el("div", {className: "control-live-grid", id: "control-live-grid"});
  liveGrid.append(
    metricCard("battery_power_w", "Battery active power", "W"),
    metricCard("pcc_total_w", "Grid / PCC active power", "W"),
    metricCard("inverter_active_power_total_w", "Inverter AC active power", "W"),
    metricCard("pv_power_w", "DC input active power", "W"));
  liveStrip.append(liveHeading, liveGrid);
  const observationColumn = el("div", {className: "control-observation-column"});
  const responseCard = mountResponseCard();
  const researchDetails = el("details", {className: "control-card control-research-details",
    id: "control-research-details"});
  researchDetails.append(el("summary", {id: "control-research-summary"},
    "Research criteria & experiment observation"), experimentCard);
  observationColumn.append(liveStrip, responseCard, researchDetails);
  const mainGrid = el("div", {className: "control-main-grid"});
  mainGrid.append(controlsColumn, observationColumn);
  const operatorDiagnostics = el("details", {
    className: "operator-details-card", id: "control-details-diagnostics",
  });
  const operatorDiagnosticsSummary = el("summary", {},
    "Advanced — ownership, restoration, authorization & diagnostics");
  const operatorDiagnosticsBody = el("div", {
    className: "operator-details-body", id: "operator-details-body",
  });
  const controllerDetailsContent = el("div", {
    className: "ems-details-content", id: "ems-controller-details-content",
  });
  const manualDetailsContent = el("div", {
    className: "manual-details-content", id: "manual-details-content",
  });
  // Session/auth, latest command and operator technical text are diagnostic detail.
  manualDetailsContent.append(statusBand);
  operatorDiagnosticsBody.append(controllerDetailsContent, manualDetailsContent,
    authOpen);
  operatorDiagnostics.append(operatorDiagnosticsSummary, operatorDiagnosticsBody);
  const primaryOperatorHost = el("div", {
    className: "operator-primary-controls", id: "unified-primary-controls",
  });
  const unified = mountUnifiedControl({
    detailsHost: controllerDetailsContent,
    primaryHost: primaryOperatorHost,
  });
  const manualContextActions = el("div", {
    className: "operator-manual-context-actions",
    id: "operator-manual-context-actions",
    "aria-label": "Manual control actions",
  });
  manualContextActions.append(emsTransferOpen);
  primaryOperatorHost.append(manualContextActions, modeChoiceCard);
  const summaryTools = unified.overview.querySelector("#operator-summary-tools");
  if (closeButton && summaryTools) summaryTools.append(closeButton);
  const advancedStatus = unified.overview.querySelector("#unified-advanced-status");
  if (advancedStatus) manualDetailsContent.prepend(advancedStatus);
  const manualMessages = el("div", {
    className: "operator-manual-messages", id: "operator-manual-messages",
  });
  manualMessages.append(criticalAlerts, warningBanner, message, gridBreach);
  for (const node of [
    operatorDetails, authAdvanced, authTechnical, peakTechnical,
    remoteTechnicalDetails, commissioning, criteriaDetails, criteriaConfig,
    advanced, researchDetails,
  ]) {
    if (!node || !node.id) continue;
    bindExpandable(node, `inverter-control:${node.id}`, {defaultOpen: false});
  }
  // The top-level Advanced container is Viewer panel chrome used across
  // device switches (ownership, restoration, authorization and diagnostics).
  bindExpandable(operatorDiagnostics,
    "inverter-control:control-details-diagnostics",
    {defaultOpen: false, scope: "global"});
  const manualWorkspace = el("div", {
    className: "operator-manual-workspace", id: "operator-manual-workspace",
  });
  manualWorkspace.append(settingsStatus, changeBar, mainGrid);
  shell.append(unified.overview, manualMessages, primaryOperatorHost,
    unified.emsSection, operatorDiagnostics, manualWorkspace,
    authModal, emsTransferModal, unified.profileModal,
    unified.restoreModal);
  host.append(shell);

  advanced.addEventListener("toggle", () => {
    // Advanced evidence tables are lazily refreshed at full fidelity when
    // opened instead of being carried in every compact summary poll.
    if (advanced.open && state.active) {
      state.forceFullRefresh = true;
      refreshScheduler?.trigger({force: true}).catch(() => {});
    }
  });
  state.elements = {
    statusBand, statusBadge, statusText, verifiedMode, peakWarning,
    changeBar, pendingSummary, pendingSteps, pendingDestination, applyReason, applyChanges,
    discardChanges, modeSegmented, modeSegments, selfUseBlock,
    advanced, advancedBody, liveStrip, liveGrid, researchDetails,
    operatorState, operatorStateDetail, operatorDetails, operatorPopover,
    operatorTechnical,
    authOpen, authModal, authClose, authCard, authFooter: authButtons,
    emsTransferOpen, emsTransferModal, emsTransferClose, emsTransferBody,
    authSummary, authForm, authStandardControls, authStandardTitle,
    authStandardList, authSetupNote, authScopeSummary,
    authCompatibilityNote, authOptional, authAdvancedPermissions: authAdvanced,
    authAdvancedSummary, authScopeCount, authScopeSelector,
    extendedScopeWrap, operatorInput, experimentInput,
    maxCommandsInput, durationInput, authorizeAck, authorizeAckText,
    peakShavingScopeInput, peakShavingScopeWrap,
    peakShavingModeScopeInput, peakShavingModeScopeWrap,
    authorizeStart, authorizeRestore, startSession, cancelAuth, authStatusDetail,
    authTechnical, authTechnicalBody, authValidityDetail,
    settingsStatus, modeHeading, modeActual: document.getElementById("control-mode-actual"),
    modeSelect, modeApply, modeVerified, modeNote, modeDescription,
    peakShavingBlock, peakRows, peakApply, peakReadback, peakTag,
    peakCurrentMode, peakCapabilityNote, peakOrderingNote, peakRangeNote,
    peakDirectionNote, peakStatus, peakValidation, peakTechnical, peakTechnicalBody,
    gridBlock, gridDescription, gdesGroup, feedInDescription,
    batteryDescription, scheduleAtomicNote,
    commissioningRemoteHeading, acLoadScopeNote,
    commissioning, commissioningCount: document.getElementById("control-commissioning-count"),
    commissioningFunctions, commissioningRemote, commissioningRemoteMode,
    commissioningRemoteValue, commissioningRemoteUnit, commissioningRemoteApply,
    commissioningRemoteStatus: document.getElementById("control-commissioning-remote-status"),
    commissioningRemoteNote,
    commissioningRemoteReadback: document.getElementById("control-commissioning-remote-readback"),
    authPolicyDescription, authPolicyLimits,
    experimentPolicy, policySummary, policyDetails, criteriaConfigSummary,
    scheduleBlock, scheduleBody, scheduleRows, scheduleHint,
    extendedScopeInput, extendedScheduleBlock, extendedRows,
    extendedApply, extendedReadback,
    feedInScopeInput, feedInScopeWrap,
    feedInBlock, feedInMode, feedInPower, feedInApply, feedInNote,
    feedInTag: document.getElementById("control-feed-in-tag"),
    remoteOnOffScopeInput, remoteOnOffScopeWrap,
    remoteOnOffBlock, remoteOnOffSelect, remoteOnOffApply,
    remoteOnOffNote, remoteOnOffReadback, remoteOnOffDescription,
    remoteOnOffNormalSlot, remoteOnOffCommissioningSlot,
    remoteOnOffTag,
    bupApply, bupModeHint, bupReadback,
    remoteBlock, remoteSlider, remoteValue, remoteUnit, remoteApply, remoteVerified,
    remoteModeSelect, remoteDescription,
    remoteProposed, remoteActual, remoteNote, remoteState: document.getElementById("control-remote-state"),
    remoteMinus, remotePlus, fineLabel, remoteTechnicalDetails, remoteTechnicalBody,
    preparedInputs,
    experimentCard, workflow, workflowSummary, flowEnergy, protectionsNote,
    summaryGrid, summaryCells,
    criteriaDetails, criteriaDetailsSummary, criteriaCurrent, criteriaRows,
    criteriaConfig, criteriaInputs, criteriaSave, baselineRecapture,
    criticalAlerts, warningBanner,
    restorationState, gridBreach,
    energySession, energyWindow, message,
    sessionState, authorizationState, budgetState, restorationReserve,
    experimentItem: experimentItem.item, reserveItem: reserveItem.item,
    readinessState, commandItem,
    latestCommandState, latestCommandDetail: latestDetail,
    authStatusDetail,
  };

  // Listeners
  for (const [value, segment] of Object.entries(modeSegments)) {
    segment.addEventListener("click", () => {
      if (state.busy) return;
      const nextMode = Number(value);
      if (![0, 3, 4].includes(nextMode)) return;
      state.modeDraft = nextMode;
      clearUnselectedModeDrafts(nextMode);
      queueRender();
    });
  }
  modeSelect.addEventListener("change", () => {
    // Selection only; never transmits. Passive/Peak Shaving UI follows the
    // draft selection; verified mode remains distinct until readback.
    state.modeDraft = Number(modeSelect.value);
    clearUnselectedModeDrafts(state.modeDraft);
    queueRender();
  });
  for (const spec of SCHEDULE_FIELDS) {
    const row = scheduleRows[spec.key];
    row.slider.addEventListener("input", () => {
      const value = Number(row.slider.value);
      if (!Number.isFinite(value)) return;
      state.scheduleDrafts[spec.key] = value;
      row.number.value = String(value);
      sameText(row.proposed, `Desired ${value} W`);
      queueRender();
    });
    row.number.addEventListener("input", () => {
      const raw = row.number.value;
      // Keep the exact typed text so intermediate entries such as "-" do not
      // become NaN or lose the sign while editing.
      state.scheduleDrafts[spec.key] = raw;
      if (raw !== "" && Number.isFinite(Number(raw))) {
        const min = Number(row.slider.min);
        const max = Number(row.slider.max);
        row.slider.value = String(Math.min(max, Math.max(min, Number(raw))));
        sameText(row.proposed, `Desired ${Number(raw)} W`);
      }
      queueRender();
    });
  }
  for (const spec of PEAK_SHAVING_FIELDS) {
    const row = peakRows[spec.key];
    row.input.addEventListener("input", () => {
      const raw = row.input.value;
      state.peakShavingDrafts[spec.key] = raw === "" ? "" : Number(raw);
      queueRender();
    });
  }
  peakApply.addEventListener("click", () => applyPeakShaving());
  remoteModeSelect.addEventListener("change", () => {
    state.remoteDraftMode = validRemoteMode(remoteModeSelect.value);
    state.remoteDraftValue = null;
    state.remoteModeDirty = true;
    state.remoteInputsInitialized = false;
    queueRender();
  });
  remoteSlider.addEventListener("input", () => {
    const value = Number(remoteSlider.value);
    if (!Number.isFinite(value)) return;
    const spec = remoteModeSpec(currentPayload(), state.remoteDraftMode);
    state.remoteDraftValue = Number(value.toFixed(Math.max(spec.digits, 1)));
    remoteValue.value = String(state.remoteDraftValue);
    queueRender();
  });
  remoteValue.addEventListener("input", () => {
    const raw = remoteValue.value;
    if (raw === "") {
      state.remoteDraftValue = "";
      queueRender();
      return;
    }
    const value = Number(raw);
    if (!Number.isFinite(value)) return;
    state.remoteDraftValue = value;
    remoteSlider.value = String(Math.min(Number(remoteSlider.max),
      Math.max(Number(remoteSlider.min), value)));
    queueRender();
  });
  remoteValue.addEventListener("keydown", event => {
    if (!["ArrowUp", "ArrowDown", "PageUp", "PageDown"].includes(event.key)) return;
    event.preventDefault();
    const steps = event.key === "PageUp" || event.key === "PageDown" ? 10 : 1;
    nudgeRemote(event.key === "ArrowUp" || event.key === "PageUp" ? steps : -steps);
  });
  remoteMinus.addEventListener("click", () => nudgeRemote(-1));
  remotePlus.addEventListener("click", () => nudgeRemote(1));
  remoteApply.addEventListener("click", () => applyRemotePower());
  commissioningRemoteMode.addEventListener("change", () => {
    state.commissioningRemoteMode = validRemoteMode(commissioningRemoteMode.value);
    state.commissioningRemoteDraftValue = null;
    queueRender();
  });
  commissioningRemoteValue.addEventListener("input", () => {
    const raw = commissioningRemoteValue.value;
    if (raw === "") {
      state.commissioningRemoteDraftValue = "";
      queueRender();
      return;
    }
    const value = Number(raw);
    if (!Number.isFinite(value)) return;
    state.commissioningRemoteDraftValue = value;
    queueRender();
  });
  commissioningRemoteApply.addEventListener("click", () => applyCommissioningRemotePower());
  feedInMode.addEventListener("change", () => {
    const value = Number(feedInMode.value);
    state.feedInDraftMode = Number.isInteger(value) ? value : 0;
    queueRender();
  });
  feedInPower.addEventListener("input", () => {
    const raw = feedInPower.value;
    state.feedInDraftPower = raw === "" ? "" : Number(raw);
    queueRender();
  });
  feedInApply.addEventListener("click", () => applyFeedInLimit());
  criteriaSave.addEventListener("click", () => saveResearchEnvelope(false));
  baselineRecapture.addEventListener("click", () => saveResearchEnvelope(true));
  for (const input of Object.values(criteriaInputs)) {
    input.addEventListener("input", () => { state.criteriaDirty = true; });
    input.addEventListener("change", () => { state.criteriaDirty = true; });
  }
  for (const spec of EXTENDED_SCHEDULE_FIELDS) {
    const row = extendedRows[spec.key];
    row.number.addEventListener("input", () => {
      const raw = row.number.value;
      state.extendedDrafts[spec.key] = raw === "" ? "" : Number(raw);
      queueRender();
    });
  }
  extendedApply.addEventListener("click", () => applyExtendedSchedule());
  remoteOnOffSelect?.addEventListener("change", () => {
    const value = Number(remoteOnOffSelect.value);
    state.remoteOnOffDraft = [0, 1].includes(value) ? value : null;
    queueRender();
  });
  remoteOnOffApply?.addEventListener("click", () => applyRemoteOnOff());
  bupApply.addEventListener("click", () => applyBup());
  modeApply.addEventListener("click", () => applyMode());
  applyChanges.addEventListener("click", () => applyPendingChanges());
  discardChanges.addEventListener("click", () => discardPendingChanges());
  authOpen.addEventListener("click", () => {
    state.authDialogOpen = !state.authDialogOpen;
    state.authDialogDismissed = false;
    render();
  });
  const closeAuthDialog = () => {
    state.authDialogOpen = false;
    state.authDialogDismissed = true;
    render();
  };
  authClose.addEventListener("click", closeAuthDialog);
  authModal.addEventListener("click", event => {
    if (event.target === authModal) closeAuthDialog();
  });
  bindControlModalKeyboard(authModal, authCard, closeAuthDialog);
  bindControlModalKeyboard(emsTransferModal, emsTransferCard, closeEmsTransfer);
  authorizeStart.addEventListener("click", () => authorizeAndStart());
  authorizeRestore.addEventListener("click", () => authorizeRestoration());
  startSession.addEventListener("click", () => startAuthorizedSession());
  cancelAuth.addEventListener("click", () => cancelAuthorization());
  emsTransferOpen.addEventListener("click", () => {
    openEmsTransfer().catch(console.error);
  });
  emsTransferClose.addEventListener("click", closeEmsTransfer);
  emsTransferModal.addEventListener("click", event => {
    if (event.target === emsTransferModal) closeEmsTransfer();
  });
  for (const input of [operatorInput, experimentInput, maxCommandsInput,
                       durationInput, authorizeAck]) {
    input.addEventListener("input", () => updateAuthorizationButtons());
    input.addEventListener("change", () => updateAuthorizationButtons());
  }
  for (const option of [extendedScopeInput, feedInScopeInput,
                        remoteOnOffScopeInput, peakShavingScopeInput,
                        peakShavingModeScopeInput]) {
    option.addEventListener("click", () => {
      if (option.disabled) return;
      setScopeOptionSelected(option, !scopeOptionSelected(option));
      updateAuthorizationButtons();
      queueRender();
    });
  }
  durationInput.addEventListener("input", () => updateAuthorizationValidityDetail());
  durationInput.addEventListener("change", () => updateAuthorizationValidityDetail());
  window.addEventListener("ari:control-request-manual-restore", () => {
    restoreAndFinish().catch(console.error);
  });
  state.mounted = true;
}

function resetWorkspaceForDevice(deviceId) {
  refreshScheduler?.abort();
  pauseUnifiedControl();
  if (state.controller) state.controller.abort();
  state.controller = null;
  state.inFlight = false;
  state.fullLoaded = false;
  state.forceFullRefresh = false;
  state.reconciling = false;
  clearConditionalCache("/api/v1/ems/devices/");
  if (state.timers.measurement !== null) {
    clearTimeout(state.timers.measurement);
    state.timers.measurement = null;
  }
  state.deviceId = deviceId;
  setExpandableDevice(deviceId);
  setUnifiedControlDevice(deviceId);
  state.control = null;
  state.controlDeviceId = null;
  state.error = false;
  state.busy = false;
  state.message = "";
  clearAllDrafts();
  state.lastKnownMode = null;
  state.lastBreach = null;
  state.authFormInitialized = false;
  state.authDialogOpen = false;
  state.authDialogDismissed = false;
  state.emsTransfer = {
    open: false, loading: false, busy: false, preview: null,
    result: null, error: "",
  };
  if (state.elements?.emsTransferModal) state.elements.emsTransferModal.hidden = true;
  if (state.elements?.authorizeAck) state.elements.authorizeAck.checked = false;
  for (const option of [
    state.elements?.extendedScopeInput, state.elements?.feedInScopeInput,
    state.elements?.remoteOnOffScopeInput, state.elements?.peakShavingScopeInput,
    state.elements?.peakShavingModeScopeInput,
  ]) setScopeOptionSelected(option, false);
  if (state.elements?.authAdvancedPermissions) {
    state.elements.authAdvancedPermissions.open = false;
  }
  state.samples = [];
  state.lastSampleKey = null;
  state.eventSignature = null;
  state.chartSignature = null;
  state.remoteDraftMode = "reactive_q";
  state.remoteDraftValue = null;
  state.remoteModeDirty = false;
  state.remoteInputsInitialized = false;
  state.commissioningRemoteMode = "power_factor";
  state.commissioningRemoteDraftValue = null;
  // Live metric nodes and advanced table row maps are populated once by
  // mountSkeleton() and updated in place; never clear them on device switches.
}

function notifyControlState(payload) {
  if (!payload?.device_id || typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent("ari:control-state", {
    detail: {deviceId: payload.device_id,
      recent_events: payload.recent_events || []},
  }));
}

function isCurrent(deviceId, generation = state.generation) {
  return Boolean(deviceId) && state.deviceId === deviceId &&
    state.generation === generation && state.active;
}

function applyControlResult(result, {deviceId = state.deviceId,
                                     generation = state.generation} = {}) {
  const payload = result?.state;
  if (!payload) return false;
  if (!isCurrent(deviceId, generation) ||
      payload.device_id !== state.deviceId ||
      payload.device_id !== deviceId) return false;
  if (localOperations.has(state.deviceId)) state.controller?.abort();
  state.control = payload;
  state.controlDeviceId = deviceId;
  state.fullLoaded = true;
  state.forceFullRefresh = true;
  state.error = false;
  notifyControlState(payload);
  return true;
}

function currentPayload() {
  return state.control && state.controlDeviceId === state.deviceId &&
    state.control.device_id === state.deviceId ? state.control : null;
}

function authorizationWarningThreshold(manual) {
  const setup = manual?.authorization_setup || {};
  const value = Number(manual?.authorization?.restoration_warning_s ??
    setup.restoration_warning_s ?? DEFAULT_SESSION_WARNING_S);
  return Number.isFinite(value) && value > 0 ? value : DEFAULT_SESSION_WARNING_S;
}

function authorizationInputValidation(e, limits = {}) {
  const minutes = Number(e?.durationInput?.value ?? "");
  const maxFromInput = Number(e?.durationInput?.max);
  const maxMinutes = Number.isInteger(maxFromInput) && maxFromInput > 0
    ? maxFromInput
    : Math.max(1, Math.round(Number(limits.max_session_duration_s ?? 10800) / 60));
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > maxMinutes) {
    return {valid: false, field: "duration",
      message: `Session duration must be a whole number from 1 to ${maxMinutes} minutes.`};
  }
  const commands = Number(e?.maxCommandsInput?.value ?? "");
  const maxCommandsFromInput = Number(e?.maxCommandsInput?.max);
  const maxCommands = Number.isInteger(maxCommandsFromInput) && maxCommandsFromInput > 0
    ? maxCommandsFromInput
    : Math.max(1, Math.round(Number(limits.max_commands ?? 30)));
  if (!Number.isInteger(commands) || commands < 1 || commands > maxCommands) {
    return {valid: false, field: "max_commands",
      message: `Maximum physical commands must be a whole number from 1 to ${maxCommands}.`};
  }
  return {valid: true};
}

function updateAuthorizationValidityDetail(validation = null) {
  const e = state.elements;
  if (!e?.authValidityDetail) return;
  const payload = currentPayload();
  const setup = payload?.manual_research?.authorization_setup || {};
  const limits = setup.limits || {};
  const allowance = Number(setup.restoration_allowance_s ??
    limits.restoration_allowance_s ?? 900);
  const result = validation || authorizationInputValidation(e, limits);
  if (!result.valid) {
    if (result.field === "duration") e.durationInput?.setAttribute("aria-invalid", "true");
    if (result.field === "max_commands") e.maxCommandsInput?.setAttribute("aria-invalid", "true");
    sameText(e.authValidityDetail, result.message);
    return;
  }
  e.durationInput?.removeAttribute("aria-invalid");
  e.maxCommandsInput?.removeAttribute("aria-invalid");
  const minutes = Number(e.durationInput.value);
  const maxValidity = Number(limits.max_validity_s ?? 11700);
  const validitySeconds = Math.min(maxValidity, minutes * 60 + allowance);
  sameText(e.authValidityDetail,
    `Authorization validity: ${formatRemaining(validitySeconds)} ` +
    `(${formatRemaining(minutes * 60)} session + ${formatRemaining(allowance)} bounded restoration allowance).`);
}

function updateAuthorizationScopeCount() {
  const e = state.elements;
  if (!e?.authScopeCount) return;
  const options = [e.extendedScopeInput, e.feedInScopeInput,
    e.remoteOnOffScopeInput, e.peakShavingScopeInput,
    e.peakShavingModeScopeInput].filter(option =>
      option && !option.closest("[hidden]"));
  const count = options.filter(scopeOptionSelected).length;
  sameText(e.authScopeCount, `${count} selected`);
}

function updateAuthorizationButtons() {
  const e = state.elements;
  if (!e.authorizeStart) return;
  const payload = currentPayload();
  const manual = payload?.manual_research || {};
  const auth = manual.authorization || {};
  const session = payload?.session;
  const setup = manual.authorization_setup || {};
  const compatibility = authorizationCompatibility(payload);
  const allowed = Boolean(payload?.control_allowed);
  const writeAvailable = Boolean(
    (setup.transport_write_available ?? payload?.control_capabilities?.write_path?.available ?? true) &&
    (setup.scopes === undefined || setup.scopes.length > 0) &&
    (payload?.control_capabilities?.available_commands === undefined ||
     payload.control_capabilities.available_commands.length > 0));
  const confirmed = Boolean(e.authorizeAck?.checked);
  const handoverReason = emsHandoverReason(manual);
  const limits = setup.limits || {};
  const formValidation = authorizationInputValidation(e, limits);
  const disabledReason = (parts) => parts.find(Boolean) || "";
  const allowedReason = allowed ? "" :
    (payload?.control_forbidden_reason || "Physical control unavailable for this device.");
  const busyReason = state.busy ? "Command in progress." : "";
  const setupReason = setup.configured ? "" :
    (setup.error || "Authorization setup is not configured.");
  const compatibilityReason = compatibility.incompatible
    ? compatibility.note : "";
  const writeReason = writeAvailable ? "" :
    (controlCapabilityNote(payload) || "Physical write path is unavailable.");
  const handoverBlock = handoverReason
    ? `${handoverReason} Take over manual control first.` : "";
  const authorizeStartReason = disabledReason([
    allowedReason, busyReason,
    session ? "A manual session is already active." : "",
    auth.granted ? "Authorization is already active." : "",
    handoverBlock, setupReason, compatibilityReason, writeReason,
    !confirmed ? "Confirm the on-site authorization acknowledgement." : "",
    !formValidation.valid ? formValidation.message : "",
  ]);
  e.authorizeStart.disabled = Boolean(authorizeStartReason);
  e.authorizeStart.title = authorizeStartReason ||
    "Create short-lived owner-only authorization and start the manual session";
  const authorizeRestoreReason = disabledReason([
    allowedReason, busyReason,
    !manual.restoration_renewal_available
      ? "Restoration-only authorization is not available in the current state." : "",
    setupReason, compatibilityReason, writeReason,
    !confirmed ? "Confirm the on-site authorization acknowledgement." : "",
  ]);
  e.authorizeRestore.disabled = Boolean(authorizeRestoreReason);
  e.authorizeRestore.title = authorizeRestoreReason ||
    "Create restoration-only authorization for the exact captured original settings.";
  const startSessionReason = disabledReason([
    allowedReason, busyReason,
    session ? "A manual session is already active." : "",
    !auth.granted ? "No authorization is active." : "",
    handoverBlock,
  ]);
  e.startSession.disabled = Boolean(startSessionReason);
  e.startSession.title = startSessionReason ||
    "Start the authorized manual session";
  const cancelAuthReason = disabledReason([
    allowedReason, busyReason,
    session ? "Cancel authorization is unavailable while a manual session is active." : "",
    !auth.granted ? "No prepared authorization to cancel." : "",
  ]);
  e.cancelAuth.disabled = Boolean(cancelAuthReason);
  e.cancelAuth.title = cancelAuthReason ||
    "Cancel the prepared authorization without starting a manual session.";
  e.authorizeStart.hidden = Boolean(auth.granted || session || !setup.configured);
  e.authorizeRestore.hidden = !manual.restoration_renewal_available;
  e.startSession.hidden = Boolean(!auth.granted || session);
  e.cancelAuth.hidden = Boolean(!auth.granted || session);
  if (e.authFooter) {
    e.authFooter.hidden = Boolean(
      e.authorizeStart.hidden && e.authorizeRestore.hidden &&
      e.startSession.hidden && e.cancelAuth.hidden);
  }
  updateAuthorizationValidityDetail(formValidation);
  updateAuthorizationScopeCount();
}

function emsGuardText(manual) {
  const guard = manual.ems_guard;
  if (!guard?.state) return "";
  return `EMS ${guard.state} · writes ${guard.used ?? "—"}/${guard.limit ?? "—"} · restore reserve ${guard.reserve ?? "—"}`;
}

function emsHandoverReason(manual) {
  const guard = manual?.ems_guard || {};
  if (!guard.blocked) return "";
  return String(guard.reason || "EMS handover required before manual control.");
}

function renderEmsWorkflow(payload, manual, session) {
  const e = state.elements;
  if (!e?.emsWorkflow) return;
  const guard = manual?.ems_guard || {};
  const activeTakeover = Boolean(
    guard.blocked && guard.state === "active_regulation");
  const manualOwnership = Boolean(
    guard.state === "manual_ownership" && guard.blocked === false);
  const visible = Boolean(guard.state && (guard.blocked || manualOwnership));
  e.emsWorkflow.hidden = !visible;
  if (!visible) return;
  let text = "";
  if (activeTakeover) {
    text = `${guard.reason || "EMS owns control."} Take over manual control first ` +
      `(writes ${guard.used ?? "—"}/${guard.limit ?? "—"} · restore reserve ` +
      `${guard.reserve ?? "—"}).`;
  } else if (manualOwnership) {
    text = session
      ? "Manual ownership is active. Restore the manual baseline with Restore & finish before returning control to autonomous EMS."
      : "Manual ownership is active and no manual session is running. Return control to autonomous EMS when ready.";
  } else {
    text = String(guard.reason ||
      "EMS ownership status is not ready; verify EMS Controller status.");
  }
  sameText(e.emsWorkflowText, text);
  e.emsWorkflow.dataset.state = activeTakeover ? "takeover_required" :
    manualOwnership ? "manual_ownership" : "blocked";
  e.emsTakeover.hidden = !activeTakeover;
  e.emsTakeover.disabled = Boolean(!activeTakeover || state.emsWorkflowBusy ||
    !payload?.control_allowed);
  e.emsTakeover.title = activeTakeover
    ? "Stop autonomous writes, release EMS ownership and preserve the " +
      "restoration obligation; no physical write is sent"
    : "";
  e.emsReturn.hidden = !manualOwnership;
  const returnBlockedReason = manualOwnership && session
    ? "Finish the active manual session with Restore & finish before returning to autonomous regulation."
    : "";
  e.emsReturn.disabled = Boolean(!manualOwnership || state.emsWorkflowBusy ||
    Boolean(returnBlockedReason));
  e.emsReturn.title = manualOwnership
    ? (returnBlockedReason ||
      "Acquire autonomous ownership, run fresh preflight and resume Fixed Passive regulation")
    : "";
}

async function runEmsWorkflowAction(action, label, confirmOptions = null) {
  if (!state.active || state.emsWorkflowBusy) return;
  if (confirmOptions) {
    const confirmed = await requestControlConfirmation(confirmOptions);
    if (!confirmed || !state.active || state.emsWorkflowBusy) return;
  }
  state.emsWorkflowBusy = true;
  setControlMessage(`${label}…`, "pending");
  render();
  try {
    const result = await emsControllerAction(action, {}, state.deviceId);
    if (result?.request_status !== "success") {
      throw new Error(result?.message || `${label} was refused`);
    }
    setControlMessage(result.message || `${label} complete`, "success");
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
    await refresh();
  } catch (error) {
    setControlMessage(`${label} failed: ${error?.message || error}`, "error");
  } finally {
    state.emsWorkflowBusy = false;
    if (state.active) render();
  }
}

function renderAuthorization(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const setup = manual.authorization_setup || {};
  const compatibility = authorizationCompatibility(payload);
  const allowed = Boolean(payload.control_allowed);
  const busy = state.busy;
  if (!state.authFormInitialized && setup.defaults) {
    e.operatorInput.value = setup.defaults.operator ?? "owner-on-site";
    e.experimentInput.value = setup.defaults.experiment_id ?? "manual-research-control";
    e.maxCommandsInput.value = String(setup.defaults.max_commands ?? 20);
    const defaultMinutes = setup.defaults.session_duration_minutes ??
      Math.round(Number(setup.defaults.max_session_duration_s ?? 3600) / 60);
    e.durationInput.value = String(defaultMinutes);
    setScopeOptionSelected(e.extendedScopeInput, false);
    setScopeOptionSelected(e.feedInScopeInput, false);
    setScopeOptionSelected(e.remoteOnOffScopeInput, false);
    setScopeOptionSelected(e.peakShavingScopeInput, false);
    setScopeOptionSelected(e.peakShavingModeScopeInput, false);
    state.authFormInitialized = true;
  }
  const limits = setup.limits || {};
  const setupBounds = scheduleBoundsFromSetup(setup);
  const maxMinutes = limits.max_session_duration_minutes ??
    Math.max(1, Math.round(Number(limits.max_session_duration_s ?? 10800) / 60));
  const allowance = Number(setup.restoration_allowance_s ??
    limits.restoration_allowance_s ?? 900);
  const warningThreshold = authorizationWarningThreshold(manual);
  e.maxCommandsInput.max = String(limits.max_commands ?? 30);
  e.durationInput.min = "1";
  e.durationInput.max = String(maxMinutes);
  const policyId = selectedPolicyId(payload, manual, session);
  const meta = policyMeta(payload, policyId);
  sameText(e.authPolicyDescription, meta.description || "");
  sameText(e.authPolicyLimits, `${meta.limits_summary || ""} ` +
    "Mandatory electrical/BMS/freshness preflight, physical command scopes, readback verification, " +
    "session duration and command budget remain required.");
  const restoreOnly = Boolean(manual.restoration_renewal_available);
  const extendedOffered = Boolean(compatibility.extendedAvailable && !restoreOnly);
  if (e.extendedScopeWrap) {
    e.extendedScopeWrap.hidden = !extendedOffered;
  }
  if (!extendedOffered) setScopeOptionSelected(e.extendedScopeInput, false);
  const feedInCap = setup.feed_in_limit || {};
  const feedInAvailable = Boolean(feedInCap.available === true && !compatibility.incompatible);
  const feedInOffered = Boolean(feedInAvailable && !restoreOnly);
  if (e.feedInScopeWrap) e.feedInScopeWrap.hidden = !feedInOffered;
  if (!feedInOffered) setScopeOptionSelected(e.feedInScopeInput, false);
  const feedInSelected = Boolean(feedInOffered &&
    scopeOptionSelected(e.feedInScopeInput));
  const remoteOnOffCap = setup.remote_on_off || {};
  const remoteOnOffCommissioned = Boolean(
    capabilityFunction(payload, "remote_on_off")?.physical_commissioning_completed ??
    payload?.remote_on_off_control?.physical_commissioning_completed);
  const remoteOnOffAvailable = Boolean(
    remoteOnOffCap.available === true && !compatibility.incompatible);
  const remoteOnOffOffered = Boolean(remoteOnOffAvailable && !restoreOnly);
  if (e.remoteOnOffScopeWrap) {
    e.remoteOnOffScopeWrap.hidden = !remoteOnOffOffered;
  }
  if (!remoteOnOffOffered) {
    setScopeOptionSelected(e.remoteOnOffScopeInput, false);
  }
  const remoteOnOffSelected = Boolean(remoteOnOffOffered &&
    scopeOptionSelected(e.remoteOnOffScopeInput));
  const peakShavingCap = setup.peak_shaving_thresholds || {};
  const peakShavingModeCap = setup.peak_shaving_mode || {};
  const peakShavingModeAvailable = Boolean(
    peakShavingModeCap.available === true && !compatibility.incompatible);
  const restorationRetainsPeak = Boolean(
    peakShavingCap.restoration_classification &&
    String(peakShavingCap.restoration_classification).startsWith("B_"));
  const peakShavingAvailable = Boolean(
    peakShavingCap.available === true && !compatibility.incompatible);
  const peakShavingOffered = Boolean(
    peakShavingAvailable && !restoreOnly);
  if (e.peakShavingScopeWrap) {
    e.peakShavingScopeWrap.hidden = !peakShavingOffered;
  }
  if (!peakShavingOffered) {
    setScopeOptionSelected(e.peakShavingScopeInput, false);
  }
  const peakShavingSelected = Boolean(peakShavingOffered &&
    scopeOptionSelected(e.peakShavingScopeInput));
  const peakShavingModeOffered = Boolean(
    peakShavingModeAvailable && !restoreOnly);
  if (e.peakShavingModeScopeWrap) {
    e.peakShavingModeScopeWrap.hidden = !peakShavingModeOffered;
  }
  if (!peakShavingModeOffered) {
    setScopeOptionSelected(e.peakShavingModeScopeInput, false);
  }
  const peakShavingModeSelected = Boolean(peakShavingModeOffered &&
    scopeOptionSelected(e.peakShavingModeScopeInput));
  const anyOptionalOffered = Boolean(
    extendedOffered || feedInOffered || remoteOnOffOffered ||
    peakShavingModeOffered || peakShavingOffered);
  if (e.authOptional) {
    e.authOptional.hidden = !anyOptionalOffered;
  }
  if (e.authStandardControls) {
    e.authStandardControls.replaceChildren();
    e.authStandardControls.append(el("p", {className: "control-auth-section-title",
      id: "control-auth-standard-title"},
      manual.restoration_renewal_available
        ? "Restoration scope"
        : "Included standard controls"));
    const standardList = el("ul", {className: "control-auth-standard-list",
      id: "control-auth-standard-list"});
    const standardItems = manual.restoration_renewal_available
      ? ["Restore exact captured original configuration (no experimental changes)"]
      : ["Operating mode (Self-use / Passive)",
         "Reactive power target",
         "Power factor target",
         "Active output limit",
         "Active input limit",
         "Passive schedule (Gdes / Blo / Bup)"];
    for (const item of standardItems) standardList.append(el("li", {}, item));
    e.authStandardControls.append(standardList);
  }
  if (e.authScopeSummary) {
    e.authScopeSummary.replaceChildren();
    const heading = el("p", {className: "control-auth-scope-title"},
      manual.restoration_renewal_available
        ? "Restoration authorization scope"
        : "Authorized functions and required scope (not operating mode)");
    e.authScopeSummary.append(heading);
    const rows = manual.restoration_renewal_available
      ? [
          ["Restore original configuration",
           restorationRetainsPeak
             ? "Captured overall mode, Grid/Battery Passive schedule and Inverter AC/feed-in block when used; accepted classification B restores the original mode only and retains configured persistent Peak Shaving thresholds. No experimental changes."
             : "Exact captured overall mode, Grid/Battery Passive schedule and Inverter AC/feed-in block when used. No experimental changes."],
        ]
      : [
          ["Operating mode",
           peakShavingModeSelected && peakShavingModeAvailable
             ? "Overall energy management · Self-use 0 / Passive 3 / Peak Shaving 4 — scope 0x1110 (mode 4 included by explicit Peak Shaving mode opt-in; threshold modification remains separate)"
             : peakShavingModeAvailable
               ? "Overall energy management · Self-use 0 / Passive 3 — scope 0x1110 (optional explicit Peak Shaving mode 4 opt-in below)"
               : "Overall energy management · Self-use 0 / Passive 3 — scope 0x1110 (selects mode only)"],
          ["Reactive power target", "Inverter AC · Scope 0x1105/5 · verified mode only · Q/PF mutually exclusive"],
          ["Power factor target", "Inverter AC · Scope 0x1105/5 · verified mode only (ARI Passive verified) · Q/PF mutually exclusive"],
          ["Active output limit", "Inverter AC · Scope 0x1105/5 · verified Self-use commissioning"],
          ["Active input limit", "Inverter AC · Scope 0x1105/5 · verified Self-use commissioning"],
          ["Gdes / Blo / Bup schedule", "Grid (PCC) Gdes + Battery Blo/Bup · atomic Scope 0x1187/6 · Passive mode only"],
          ["Feed-in limitation",
           feedInSelected
             ? `Grid (PCC) · Scope 0x1023/2 included by opt-in · Self-use${feedInCap.operating_mode_qualifications?.["3"]?.experimental ? "; ARI Passive experimental (readback verified; electrical effect unverified)" : ""}`
             : `Grid (PCC) · requires explicit 0x1023/2 opt-in below · Self-use${feedInCap.operating_mode_qualifications?.["3"]?.experimental ? "; ARI Passive experimental (electrical effect unverified)" : ""}`],
          ["Remote on/off",
           remoteOnOffSelected
             ? `Inverter AC · Scope 0x1104/1 included by opt-in · Self-use${remoteOnOffCommissioned ? " · commissioned" : " · not commissioned"}`
             : remoteOnOffAvailable
               ? `Inverter AC · optional 0x1104/1 opt-in below · Self-use${remoteOnOffCommissioned ? " · commissioned" : " · not commissioned"}`
               : "Inverter AC · requires deployed 0x1104/1 gateway rule and explicit opt-in"],
          ["Peak Shaving thresholds (persistent)",
           peakShavingSelected
             ? `Persistent NVM configuration · Scope 0x1130/4 included by opt-in · Self-use only${peakShavingCap.persistent_configuration_accepted ? " · classification B accepted" : ""}`
             : peakShavingAvailable
               ? `Persistent NVM configuration · optional 0x1130/4 opt-in below · Self-use only${peakShavingCap.persistent_configuration_accepted ? " · classification B accepted" : ""}`
               : "Persistent configuration · requires accepted device decision, commissioned command, deployed 0x1130/4 gateway rule and explicit opt-in"],
        ];
    for (const [label, detail] of rows) {
      const row = el("div", {className: "control-auth-scope-row"});
      row.append(el("strong", {}, label), el("span", {}, detail));
      e.authScopeSummary.append(row);
    }
    if (!manual.restoration_renewal_available && compatibility.extendedAvailable) {
      const row = el("div", {className: "control-auth-scope-row"});
      row.append(el("strong", {}, "Extended Passive schedule"),
        el("span", {}, scopeOptionSelected(e.extendedScopeInput)
          ? "Scope 0x1187/10 included by opt-in · Passive only · unsupported/withheld for installed profiles"
          : "Optional 0x1187/10 opt-in · Passive only · unsupported/withheld for installed profiles"));
      e.authScopeSummary.append(row);
    }
  }
  if (e.authCompatibilityNote) {
    sameText(e.authCompatibilityNote, compatibility.note);
    applyMessageSeverity(e.authCompatibilityNote, compatibility.extendedAvailable
      ? "success" : (compatibility.incompatible ? "error" : "warning"));
  }
  const capabilityNote = controlCapabilityNote(payload);
  const handoverReason = emsHandoverReason(manual);
  sameText(e.authSetupNote, handoverReason
    ? `${handoverReason} Take over manual control in the EMS workflow before authorizing a manual session.`
    : manual.restoration_renewal_available
    ? "Restoration only: restore the exact captured original operating mode, Passive schedule " +
      "and Inverter AC block. No experimental adjustments are permitted."
    : !capabilityNote && setup.configured
      ? `Authorized scope (not an operating mode): mode selection 0x1110, Passive schedule ` +
        `(${scheduleBoundsText(setupBounds)}` +
        (compatibility.extendedAvailable && scopeOptionSelected(e.extendedScopeInput)
          ? "; optional ten-word 0x1187/10 extended scope included" : "") +
        `), Inverter AC 0x1105/5,` +
        (feedInAvailable
          ? (scopeOptionSelected(e.feedInScopeInput)
            ? ` and 0x1023/2 feed-in limitation (explicit opt-in included${feedInCap.bounds?.feed_in_power_limit_w ? `, effective power limit ${feedInCap.bounds.feed_in_power_limit_w[0]}..${feedInCap.bounds.feed_in_power_limit_w[1]} W` : ""}${feedInCap.operating_mode_qualifications?.["3"]?.experimental ? "; ARI Passive experimental, electrical effectiveness unverified" : ""}).`
            : ` feed-in limitation available by opt-in${feedInCap.bounds?.feed_in_power_limit_w ? ` (effective power limit ${feedInCap.bounds.feed_in_power_limit_w[0]}..${feedInCap.bounds.feed_in_power_limit_w[1]} W)` : ""}${feedInCap.operating_mode_qualifications?.["3"]?.experimental ? "; ARI Passive experimental, electrical effectiveness unverified" : ""}.`)
          : " no feed-in scope available.") +
        (remoteOnOffAvailable
          ? (remoteOnOffSelected
            ? ` Remote on/off 0x1104/1 explicit opt-in included (${remoteOnOffCommissioned ? "commissioned Self-use; not electrical isolation" : "not commissioned"}).`
            : ` Remote on/off 0x1104/1 available by opt-in (${remoteOnOffCommissioned ? "commissioned Self-use; not electrical isolation" : "not commissioned"}).`)
          : " Remote on/off 0x1104/1 unavailable without deployed gateway rule.") +
        (peakShavingModeAvailable
          ? (peakShavingModeSelected
            ? " Peak Shaving mode 4 0x1110=4 explicit opt-in included (selection/restoration only; no persistent 0x1130/4 threshold modification authorization)."
            : " Peak Shaving mode 4 0x1110=4 available by opt-in (selection/restoration only).")
          : " Peak Shaving mode 4 unavailable without reviewed commissioned operating mode and deployed gateway rule.") +
        (peakShavingAvailable
          ? (peakShavingSelected
            ? ` Persistent Peak Shaving 0x1130/4 explicit opt-in included${peakShavingCap.persistent_configuration_accepted ? " (classification B accepted; original mode restored with thresholds retained)" : ""}.`
            : ` Persistent Peak Shaving 0x1130/4 available by opt-in${peakShavingCap.persistent_configuration_accepted ? " (classification B accepted)" : ""}.`)
          : " Persistent Peak Shaving thresholds unavailable without accepted device decision, deployment and opt-in.") +
        ` Bounded session up to ` +
        `${formatRemaining(limits.max_session_duration_s ?? 10800)} and ` +
        `${limits.max_commands ?? 30} commands including reserved restoration.`
      : (capabilityNote || `Authorization setup unavailable: ${setup.error || "server template not configured"}`));
  sameText(e.authorizeAckText,
    manual.restoration_renewal_available
      ? "I am on site, an independent electrical shutdown is ready, and I authorize restoration " +
        "ONLY of this session's immutable captured original settings" +
        (restorationRetainsPeak
          ? " (accepted classification B: original mode only; configured persistent Peak Shaving thresholds are retained)."
          : ". No experimental adjustments are permitted.")
      : "I am on site, an independent electrical shutdown is ready, and I authorize bounded " +
        "physical writes within the displayed control scope." +
        (peakShavingSelected
          ? " I understand Peak Shaving thresholds are persistent NVM configuration and may not be exactly recoverable."
          : "") +
        (peakShavingModeSelected
          ? " This opt-in explicitly authorizes Peak Shaving mode 4 (0x1110=4) selection/restoration for this configured device only; it does not authorize persistent 0x1130/4 threshold modification."
          : "") +
        " No physical write is sent until I press Apply.");
  const policyLabel = meta.label || policyId;
  sameText(e.authSummary, auth.granted
    ? `${auth.purpose === "restore_only" ? "Restoration only" : "Authorization active"} · ` +
      `${policyLabel} · remaining ${formatRemaining(auth.remaining_s)} · ` +
      `expires ${formatTimestamp(auth.expires_at)}`
    : manual.restoration_renewal_available
      ? "Restoration authorization required."
      : (auth.error ? `Authorization file invalid: ${auth.error}` :
         "No active authorization."));
  e.authModal.hidden = !state.authDialogOpen;
  if (state.authDialogOpen && !e.authModal.contains(document.activeElement)) {
    window.setTimeout(() => {
      if (!e.authModal.hidden && !e.authModal.contains(document.activeElement))
        focusControlModal(e.authModal, "#control-auth-close");
    }, 0);
  }
  sameText(e.authOpen, session ? "Manual authorization"
    : auth.granted ? "Authorization active" : "Authorize manual control");
  e.authOpen.setAttribute("aria-expanded", String(state.authDialogOpen));
  e.authOpen.dataset.state = auth.granted ? "active" : "idle";
  e.authForm.hidden = Boolean((session || auth.granted) &&
    !manual.restoration_renewal_available);
  for (const input of [e.experimentInput, e.maxCommandsInput, e.durationInput]) {
    if (input?.parentElement) {
      input.parentElement.hidden = Boolean(manual.restoration_renewal_available);
    }
  }
  for (const input of [e.operatorInput, e.experimentInput, e.maxCommandsInput,
                       e.durationInput, e.authorizeAck]) {
    if (!input) continue;
    input.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible);
  }
  if (e.extendedScopeInput) {
    e.extendedScopeInput.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible ||
      !compatibility.extendedAvailable);
  }
  if (e.feedInScopeInput) {
    e.feedInScopeInput.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible || !feedInAvailable);
  }
  if (e.remoteOnOffScopeInput) {
    e.remoteOnOffScopeInput.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible || !remoteOnOffAvailable);
  }
  if (e.peakShavingScopeInput) {
    e.peakShavingScopeInput.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible || !peakShavingAvailable);
  }
  if (e.peakShavingModeScopeInput) {
    e.peakShavingModeScopeInput.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured || compatibility.incompatible ||
      !peakShavingModeAvailable);
  }
  updateAuthorizationButtons();
  const sessionAuth = payload.session?.authorization || {};
  const sessionSeconds = auth.session_remaining_s === null ||
    auth.session_remaining_s === undefined ? null : Number(auth.session_remaining_s);
  const expiryWarning = manual.restoration_renewal_available && session
    ? "Experimental authorization is unavailable or exhausted. Use Restore and finish to authorize restoration only. "
    : (auth.granted && auth.remaining_s !== null &&
       Number(auth.remaining_s) <= warningThreshold && session)
      ? `WARNING: grant expires in ${formatRemaining(auth.remaining_s)} ` +
        `(bounded restoration allowance ${formatRemaining(allowance)}). ` +
        "Reserve time to restore; experimental Apply stops on expiry. "
      : (auth.granted && sessionSeconds !== null && sessionSeconds <= 0 && session
        ? "WARNING: experimental session duration reached; Apply is stopped. " +
          `Restoration remains available until authorization expiry in ${formatRemaining(auth.remaining_s)}. `
        : (auth.granted && sessionSeconds !== null && sessionSeconds <= warningThreshold && session
          ? `WARNING: experimental session time remaining ${formatRemaining(sessionSeconds)}. ` +
            "Reserve time to restore; experimental Apply stops at the limit. "
          : ""));
  sameText(e.authStatusDetail, (emsGuardText(manual) ? emsGuardText(manual) + " · " : "") + expiryWarning + (session
    ? `${sessionAuth.granted ? "Authorization is bound to this active session" : "Session active without physical write authorization"} · ` +
      `operator ${payload.session.operator} · experiment ${payload.session.experiment_id} · ` +
      `fixed study behavior ${policyLabel}`
    : (auth.granted
      ? "Authorization prepared. Start session."
      : "")));
}
function criteriaBreachText(evaluation) {
  const breaches = evaluation?.breaches || [];
  if (!breaches.length) return "";
  const rows = evaluation?.criteria_rows || [];
  const summaries = breaches.slice(0, 2).map(item => {
    const row = rows.find(entry => entry.code === item.code) || {};
    const unit = row.unit || (item.value_wh !== undefined ? "Wh" : "W");
    const actual = item.value_w ?? item.value_wh;
    const threshold = item.limit_w ?? item.limit_wh;
    const interval = row.interval || item.interval || "criterion";
    const first = item.first_exceeded_at
      ? ` · first exceeded ${formatTimestamp(item.first_exceeded_at)}` : "";
    return `${row.label || item.code}: actual ${formatNumber(actual, unit)} vs threshold ` +
      `${formatNumber(threshold, unit)} (baseline ${formatNumber(row.baseline, unit)} + margin ` +
      `${row.margin ?? "—"} ${unit}; ${interval})${first}`;
  });
  const extra = breaches.length > 2 ? ` (+${breaches.length - 2} more criteria)` : "";
  return `Grid-import criteria exceeded (strict battery-charging policy) — experimental ` +
    `abort criteria, not an electrical protection or inverter fault: ${summaries.join("; ")}` +
    `${extra}. Stop/abort the experiment, reduce requested grid exchange or restore the exact ` +
    "original configuration.";
}

function collectAlerts(payload, session) {
  const critical = [];
  const warnings = [];
  const readiness = payload?.readiness || {};
  for (const blocker of readiness.blockers || []) {
    if (CRITICAL_BLOCKER_CODES.has(blocker.code)) {
      critical.push({
        title: "Fault / BMS protection",
        detail: `${blocker.detail || blocker.code} (${blocker.code}).`,
      });
    }
  }
  if (readiness.overall_status === "BLOCKED_BY_FAULT" && !critical.length) {
    critical.push({
      title: "Inverter fault",
      detail: "Control readiness reports BLOCKED_BY_FAULT; verify fault evidence before any further action.",
    });
  }
  const apply = session?.last_apply || null;
  if (apply) {
    const status = String(apply.status || "");
    const uncertain = apply.outcome_unknown === true ||
      status === "PHYSICAL_WRITE_OUTCOME_UNKNOWN";
    const mismatch = status === "PHYSICAL_READBACK_MISMATCH";
    const failedAfterTransmission = apply.request_status === "failure" &&
      (apply.physical_transmission === true || apply.executed === true);
    if (uncertain || mismatch || failedAfterTransmission) {
      critical.push({
        title: uncertain ? "Uncertain physical write — verify and restore" :
          mismatch ? "Physical write readback mismatch — verify and restore" :
          "Physical write failed after transmission — verify and restore",
        detail: `${apply.message || status || "Write failed"}. No automatic retry was performed.`,
      });
    } else if (apply.request_status === "failure") {
      const commandType = String(apply.command?.command_type || "");
      const label = commandType.includes("peak_shaving") ? "Peak Shaving thresholds"
        : commandType.includes("feed_in_limit") ? "Feed-in limit"
        : commandType.includes("remote_on_off") ? "Remote on/off"
        : commandType.includes("operating_mode") ? "Operating mode"
        : commandType.includes("passive") ? "Passive schedule"
        : commandType.includes("unbalanced") ? "Unbalanced Support"
        : commandType.includes("remote_power") ? "AC regulation" : "Command";
      warnings.push(conciseRefusal(label, apply));
    }
  }
  const restore = session?.last_restore || null;
  if (restore && restore.request_status === "failure") {
    const status = String(restore.status || "");
    const gatewayUnavailable = status === "REFUSED_GATEWAY_UNAVAILABLE" ||
      restore.error_category === "gateway_status_unavailable";
    const reason = blockerReasonText(restore.blockers) ||
      restore.message || restore.error_category || status || "Restoration failure";
    critical.push({
      title: gatewayUnavailable
        ? "Restoration deferred — gateway unavailable"
        : (/OUTCOME_UNKNOWN|UNKNOWN/.test(status)
          ? "Restoration outcome uncertain — verify and restore"
          : "Restoration incomplete — exact original not verified"),
      detail: gatewayUnavailable
        ? `${reason}. Authorization was not rejected and no restoration write was transmitted. ` +
          "Retry when the gateway is reachable."
        : `${reason}. Verify physical readback before retrying; session remains active.`,
    });
  }
  return {critical, warnings};
}

function renderKpiValue(node, labelText, valueText, metaText, presentation = null) {
  if (!node) return;
  const value = el("strong", {className: "control-kpi-number"}, valueText);
  if (presentation) {
    applyElectricalValue(value, presentation);
    value.dataset.quantity = presentation.quantity;
    if (presentation.direction) {
      value.dataset.direction = presentation.direction.state;
      value.dataset.directionUnvalidated = presentation.direction.unvalidated ? "true" : "false";
      node.title = presentation.direction.accessibleLabel;
    }
  }
  node.replaceChildren(
    el("span", {className: "control-kpi-label"}, labelText),
    value,
    el("span", {className: "control-kpi-meta"}, metaText || ""),
  );
}

function energySummaryLine(label, item, evaluation = null, includeAdditional = false) {
  if (!item) return `${label}: —`;
  const wh = item.energy_wh || {};
  const grossImport = wh.grid_import_power_w;
  const grossExport = wh.grid_export_power_w;
  const net = item.grid_energy?.net_wh ??
    (grossImport !== null && grossImport !== undefined &&
     grossExport !== null && grossExport !== undefined
      ? Number((Number(grossImport) - Number(grossExport)).toFixed(6)) : null);
  const parts = [
    `${formatNumber(item.duration_s ?? 0, "s")} / ${item.sample_count ?? 0} samples`,
    `gross import ${formatWh(grossImport)}`,
    `gross export ${formatWh(grossExport)}`,
    `net (import−export) ${formatWh(net)}`,
  ];
  if (includeAdditional) {
    const additional = evaluation?.current?.additional_import_wh;
    if (additional !== null && additional !== undefined) {
      parts.push(`additional import vs baseline ${formatWh(additional)}`);
    }
  }
  parts.push(
    `battery charge ${formatWh(wh.battery_charge_power_w)}`,
    `DC input ${formatWh(wh.pv_power_w)}`,
    `inverter ${formatWh(wh.inverter_ac_power_w)}`,
    `load ${formatWh(wh.load_power_w)}`);
  return `${label}: ${parts.join(" · ")}`;
}

function readinessPresentation(payload, alerts) {
  const readiness = payload.readiness || {};
  const status = String(readiness.overall_status || "");
  const blockers = readiness.blockers || [];
  const codes = blockers.map(item => item.code || "").filter(Boolean);
  const technical = `Broad readiness report: ${status || "unknown"}` +
    (codes.length ? ` · blockers: ${codes.join(", ")}` : "");
  if (!payload.control_allowed) {
    return {text: "Unavailable", tone: "danger", title: technical};
  }
  if (alerts.critical.length) {
    return {text: "Blocked — fault/BMS", tone: "danger", title: technical};
  }
  if (codes.some(code =>
      /required_measurement_(missing|not_control_fresh|not_control_usable)|stale/.test(code))) {
    return {text: "Fresh evidence needed", tone: "warning", title: technical};
  }
  if (status === "BLOCKED_BY_BMS" || codes.some(code => /bms|fault/.test(code))) {
    const unverified = codes.some(code =>
      /unknown|unverified|candidate_unverified/.test(code));
    return {
      text: unverified ? "BMS unverified" : "BMS limited",
      tone: "limited",
      title: technical,
    };
  }
  if (/READY/.test(status)) {
    return {text: "Ready", tone: "good", title: technical};
  }
  if (status) {
    return {text: `Limited — ${status.replaceAll("_", " ").toLowerCase()}`,
      tone: "limited", title: technical};
  }
  return {text: "Not reported", tone: "neutral", title: technical};
}

function commandExecutionPresentation(payload, manual, session, auth, allowed, busy) {
  if (!allowed) {
    return {text: "Locked", tone: "neutral"};
  }
  if (!session) {
    return {text: auth.granted ? "Locked — start session"
      : "Locked — authorize & start", tone: "neutral"};
  }
  if (auth.purpose === "restore_only") {
    return {text: "Restoration only", tone: "neutral"};
  }
  if (!auth.granted) {
    return {text: "Blocked — authorization", tone: "warning"};
  }
  if (auth.session_authorization_bound === false || !payload.physical_write_authorized) {
    return {text: "Blocked — session unbound", tone: "warning"};
  }
  if (busy) {
    return {text: "Request in progress", tone: "accent"};
  }
  if (!payload.remote_power_control?.physical_readback_complete) {
    return {text: "Blocked — readback incomplete", tone: "warning"};
  }
  return {text: "Available — preflight per Apply", tone: "accent"};
}

function manualRestorationDestinationText(payload) {
  const manual = payload?.manual_research || {};
  const restoration = manual.restoration || {};
  const session = payload?.session || null;
  const label = restoration.destination_label ||
    session?.restoration_destination_label || "Captured original";
  const destination = restoration.destination ||
    session?.restoration_destination || "";
  if (destination === "mode_only_self_use" || /mode only/i.test(String(label))) {
    return "Self-use (0), mode only";
  }
  const original = restoration.original_values || session?.original_values || null;
  if (original && typeof original === "object") {
    const mode = Number(original.energy_storage_mode ?? original.mode);
    const g = original.gdes_w;
    const lo = original.blo_w;
    const up = original.bup_w;
    const timeout = original.timeout_s ?? original.passive_timeout_s ?? "—";
    const action = original.timeout_action ?? original.passive_timeout_action ?? "—";
    const modeText = [0, 3, 4].includes(mode)
      ? modeOperatorLabel(mode) : "Operating mode —";
    const profileText = [0, 3].includes(mode)
      ? ` · Grid power target ${formatPlainWatts(g)} · Battery minimum ${formatPlainWatts(lo)} · Maximum battery charging power ${formatPlainWatts(up)}`
      : (mode === 4 ? ` · Import limit ${formatPlainWatts(original.peak_shaving_threshold_1_w)} · Export limit ${formatPlainWatts(original.peak_shaving_threshold_2_w)}` : "");
    const timeoutText = timeout === "—" ? "—" : `${timeout} s`;
    return `Captured original — ${modeText}${profileText} · Command timeout ${timeoutText} · Timeout action ${action}`;
  }
  return String(label || "Captured original");
}

function restorationFieldLabel(key) {
  const labels = {
    power_control_flags: "reactive control flags",
    active_export_limit_raw: "active output limit",
    active_import_limit_raw: "active input limit",
    reactive_power_setpoint_raw: "reactive power target",
    power_factor_setpoint_raw: "power factor target",
    energy_storage_mode: "Operating mode",
    gdes_w: "Grid power target", blo_w: "Battery minimum",
    bup_w: "Maximum battery charging power",
    timeout_s: "Command timeout", timeout_action: "Timeout action",
    allowed_feed_in_w: "allowed feed-in", allowed_grid_import_w: "allowed grid import",
    unbalanced_support: "Unbalanced Support",
    feed_in_limitation_mode: "feed-in limitation mode",
    feed_in_power_limit_w: "feed-in power limit",
    remote_on_off: "remote on/off",
  };
  return labels[key] || key.replaceAll("_", " ");
}

function permissionRestrictionText(applyPermission) {
  const code = String(applyPermission.blocker_code || "");
  if (/restoration_only|restoration_command_budget_reserved/.test(code)) {
    return {label: "Restore & finish available", detail: ""};
  }
  if (code === "restoration_time_reserved") {
    return {label: "Restoration time reserve", detail: "Restore & finish available"};
  }
  if (code === "physical_session_duration_exceeded") {
    return {label: "Session time reached", detail: "Restore & finish available"};
  }
  if (code === "physical_command_budget_exhausted") {
    return {label: "Command budget exhausted", detail: "Restoration authorization required"};
  }
  if (code === "recovered_session_restoration_only" ||
      code === "uncertain_physical_write_requires_reconciliation") {
    return {label: "Readback reconciliation required", detail: "Restore & finish reconciles"};
  }
  if (/authorization|session_inactive/.test(code)) {
    return {label: "Authorization required", detail: "Session inactive"};
  }
  if (code === "physical_write_unavailable") {
    return {label: "Physical writes unavailable", detail: ""};
  }
  return {label: applyPermission.reason || "Backend restriction", detail: ""};
}

function operatorPresentation(payload, manual, session, auth, alerts) {
  const operator = manual.operator_status || {};
  const permission = manual.command_permission || {};
  const applyPermission = permission.apply || {};
  const progress = activeProgress();
  if (progress) {
    const stage = String(progress.stage || "");
    const restoring = progress.action === "restore" || progress.step != null ||
      /restor/i.test(stage);
    if (restoring) {
      return {state: "restoration_in_progress", badge: "Restoration in progress",
        badgeState: "warning", label: "Restoring original", detail: progressLabel() || stage,
        tone: "warning"};
    }
    return {state: "command_executing", badge: "Command executing",
      badgeState: "accent", label: "Command in progress", detail: progressLabel() || stage,
      tone: "accent"};
  }
  const state = String(operator.state || "");
  const templates = {
    forbidden: {badge: "Forbidden", badgeState: "danger", tone: "danger"},
    locked: {badge: "Locked", badgeState: "idle", tone: "neutral"},
    manual_handover_required: {
      badge: "EMS takeover required", badgeState: "warning", tone: "warning"},
    authorized_inactive: {badge: "Authorized", badgeState: "accent", tone: "accent"},
    active_available: {badge: "Session active", badgeState: "accent", tone: "accent"},
    active_blocked: {badge: "Command blocked", badgeState: "warning", tone: "warning"},
    restoration_only: {badge: "Restoration only", badgeState: "warning", tone: "warning"},
    restoration_required: {badge: "Restore required", badgeState: "warning", tone: "warning"},
    restoration_verified: {badge: "Restoration verified", badgeState: "good", tone: "good"},
    failed_or_uncertain: {badge: "Critical alert", badgeState: "danger", tone: "danger"},
  };
  if (templates[state]) {
    const template = templates[state];
    let label = "Available — preflight on Apply";
    let detail = "";
    if (state === "manual_handover_required") {
      label = "Manual takeover required";
      detail = operator.detail || emsHandoverReason(manual);
    } else if (state === "active_blocked") {
      const restriction = permissionRestrictionText(applyPermission);
      label = restriction.label;
      detail = restriction.detail;
    } else if (state === "restoration_only") {
      label = "Restore & finish available";
      detail = "";
    } else if (state === "restoration_required") {
      label = "Restoration required";
      detail = "Restore & finish";
    } else if (state === "restoration_verified") {
      label = "Restoration successfully verified";
      detail = "";
    } else if (state === "failed_or_uncertain") {
      label = "Failed or uncertain command outcome";
      detail = "Verify readback; restore if required";
    } else if (state === "locked") {
      label = "Authorization required";
      detail = auth.error ? "Invalid authorization file" : "Authorize to start";
    } else if (state === "authorized_inactive") {
      label = "Commands locked";
      detail = "Start session to unlock";
    } else if (state === "forbidden") {
      label = "Control unavailable";
      detail = "";
    }
    let result = {state, ...template, label, detail};
    if (alerts.critical.length && state !== "failed_or_uncertain") {
      result = {...result, badge: "Critical alert", badgeState: "danger",
        tone: state === "restoration_required" ? "danger" : result.tone};
      if (state === "active_available") {
        result.state = "active_blocked";
        result.label = "Temporary restriction";
        result.detail = alerts.critical[0].title || "";
      }
    }
    return result;
  }
  // Conservative fallback for a legacy backend without operator_status.
  if (!payload.control_allowed) {
    return {state: "forbidden", badge: "Forbidden", badgeState: "danger",
      label: "Control unavailable", tone: "danger", detail: ""};
  }
  if (alerts.critical.length) {
    return {state: "failed_or_uncertain", badge: "Critical alert",
      badgeState: "danger", label: "Failed or uncertain command outcome",
      detail: "Verify readback; restore if required", tone: "danger"};
  }
  if (session && manual.restoration_renewal_available) {
    return {state: "restoration_required", badge: "Restore required",
      badgeState: "warning", label: "Restoration required",
      detail: "Restore & finish", tone: "warning"};
  }
  if (session && auth.granted) {
    if (Object.prototype.hasOwnProperty.call(applyPermission, "blocked") &&
        applyPermission.blocked) {
      const restorationOnly = /restoration_only|restoration_command_budget_reserved/.test(
        String(applyPermission.blocker_code || ""));
      const restriction = permissionRestrictionText(applyPermission);
      return {state: restorationOnly ? "restoration_only" : "active_blocked",
        badge: restorationOnly ? "Restoration only" : "Command blocked",
        badgeState: "warning",
        label: restriction.label, detail: restriction.detail, tone: "warning"};
    }
    return {state: "active_available", badge: "Session active",
      badgeState: "accent", label: "Available — preflight on Apply",
      detail: "", tone: "accent"};
  }
  if (auth.granted) {
    return {state: "authorized_inactive", badge: "Authorized",
      badgeState: "accent", label: "Commands locked",
      detail: "Start session to unlock", tone: "accent"};
  }
  return {state: "locked", badge: "Locked", badgeState: "idle",
    label: "Authorization required",
    detail: auth.error ? "Invalid authorization file" : "Authorize to start",
    tone: "neutral"};
}

function detailValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (value === true) return "yes";
  if (value === false) return "no";
  return String(value);
}

function detailSection(title, rows) {
  const section = el("section", {className: "control-popover-section"});
  section.append(el("h4", {className: "control-popover-title"}, title));
  const list = el("dl", {className: "control-popover-grid"});
  for (const [label, value] of rows) {
    if (value === null || value === undefined || value === "") continue;
    list.append(el("dt", {}, label), el("dd", {}, detailValue(value)));
  }
  section.append(list);
  return section;
}

function compactLatestCommandLabel(latestCommand) {
  if (!latestCommand.available && !latestCommand.outcome && !latestCommand.status) {
    return "No command yet";
  }
  const outcome = String(latestCommand.outcome || "");
  const restore = latestCommand.action === "restore";
  if (outcome === "verified") return restore ? "Restored · verified" : "Applied · verified";
  if (outcome === "already_original") return "Already original";
  if (outcome === "uncertain") return restore ? "Restoration uncertain" : "Uncertain · verify readback";
  if (outcome === "failed") return restore ? "Restoration failed" : "Failed · verify readback";
  if (outcome === "refused") return restore ? "Restoration refused" : "Refused · no command";
  return latestCommand.label || "Command result";
}

function renderStatus(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const restoration = manual.restoration || {};
  const budget = manual.command_budget || {
    available: auth.granted,
    total_authorized: auth.max_commands ?? null,
    commands_consumed: auth.commands_used ?? 0,
    commands_available_for_experiments: auth.commands_available_for_experiments ?? 0,
    commands_reserved_for_restoration: auth.commands_reserved_for_restoration ?? 0,
    restoration_commands_required: auth.restoration_commands_required ?? 0,
    total_remaining_capacity: auth.total_remaining_capacity ?? auth.commands_remaining ?? 0,
    restoration_only: Boolean(auth.restoration_only),
  };
  const permission = manual.command_permission || {};
  const applyPermission = permission.apply || {};
  const restorePermission = permission.restore || {};
  const latestCommand = manual.latest_command || {};
  const operator = manual.operator_status || {};
  if (!session && /^(Session active\b|Restoration-only authorization confirmed\b)/i
      .test(String(state.message || ""))) {
    state.message = "";
  }
  const allowed = Boolean(payload.control_allowed);
  const alerts = collectAlerts(payload, session);
  const seenCritical = new Set();
  e.criticalAlerts.replaceChildren();
  for (const item of alerts.critical) {
    const key = `${item.title}\u0000${item.detail}`;
    if (seenCritical.has(key)) continue;
    seenCritical.add(key);
    const node = el("div", {className: "control-critical-alert", role: "alert"});
    applyMessageSeverity(node, "error");
    node.append(el("strong", {}, `CRITICAL · ${item.title}`),
      el("span", {}, item.detail));
    e.criticalAlerts.append(node);
  }
  e.criticalAlerts.hidden = alerts.critical.length === 0;

  const presentation = operatorPresentation(payload, manual, session, auth, alerts);
  sameText(e.statusBadge, presentation.badge);
  e.statusBadge.dataset.state = presentation.badgeState;
  e.statusBand.dataset.operatorState = presentation.state;
  e.statusBand.dataset.tone = presentation.tone || "neutral";
  sameText(e.operatorState, presentation.label);
  sameText(e.operatorStateDetail, presentation.detail || "");
  e.operatorState.dataset.tone = presentation.tone || "neutral";
  e.operatorStateDetail.dataset.tone = presentation.tone || "neutral";
  e.commandItem.dataset.tone = presentation.tone || "neutral";
  e.commandItem.dataset.blockerCode = String(applyPermission.blocker_code || "");
  e.commandItem.title = [presentation.label, presentation.detail,
    applyPermission.reason].filter(Boolean).join(" · ");

  const capabilityNote = controlCapabilityNote(payload);
  sameText(e.statusText, payload.control_allowed
    ? (payload.device_name || payload.device_id)
    : (payload.control_forbidden_reason || "Physical control unavailable"));
  const verifiedMode = verifiedActualMode(payload, manual);
  if (verifiedMode !== null && [0, 3, 4].includes(Number(verifiedMode))) {
    state.lastKnownMode = Number(verifiedMode);
  }
  sameText(e.verifiedMode, verifiedMode === null
    ? (state.lastKnownMode !== null
      ? `Operating mode unverified · last ${modeOperatorLabel(state.lastKnownMode)}`
      : "Operating mode unverified")
    : modeOperatorLabel(verifiedMode));
  e.verifiedMode.dataset.mode = verifiedMode === null ? "" : String(verifiedMode);
  if (capabilityNote) e.statusText.title = capabilityNote;
  const transferAvailability = emsManualTransferAvailability();
  if (e.emsTransferOpen) {
    e.emsTransferOpen.disabled = Boolean(!transferAvailability.available);
    e.emsTransferOpen.title = transferAvailability.available
      ? "Save fresh verified inverter settings into the stored EMS profile " +
        "(no inverter command, activation or restoration change)"
      : transferAvailability.reason;
  }

  const sessionActive = Boolean(session);
  const sessionSeconds = auth.session_remaining_s === null ||
    auth.session_remaining_s === undefined ? null : Number(auth.session_remaining_s);
  const authorizationSeconds = auth.remaining_s === null ||
    auth.remaining_s === undefined ? null : Number(auth.remaining_s);
  sameText(e.sessionState, sessionActive
    ? `Active · ${formatRemaining(sessionSeconds)} remaining` : "Inactive");
  e.sessionState.dataset.tone = sessionActive ? "accent" : "neutral";
  e.sessionState.dataset.warning = String(Boolean(
    sessionActive && sessionSeconds !== null &&
    sessionSeconds <= authorizationWarningThreshold(manual)));

  sameText(e.authorizationState, auth.granted
    ? `${auth.purpose === "restore_only" ? "Restoration grant" : "Authorized"} · ${formatRemaining(authorizationSeconds)}`
    : (auth.error ? "Invalid" : manual.restoration_renewal_available ? "Restoration required" : "None"));
  e.authorizationState.dataset.tone = auth.granted ? "accent" : "neutral";

  const total = budget.total_authorized ?? auth.max_commands ?? 0;
  const consumed = budget.commands_consumed ?? auth.commands_used ?? 0;
  const experimental = budget.commands_available_for_experiments ?? 0;
  const reserved = budget.commands_reserved_for_restoration ?? 0;
  const remaining = budget.total_remaining_capacity ??
    budget.commands_remaining ?? auth.commands_remaining ?? 0;
  const showBudget = Boolean(sessionActive && auth.granted);
  // Keep the permanent operator header fields present even while locked or
  // inactive; values show an em dash until an authorized session exists.
  e.experimentItem.hidden = false;
  e.reserveItem.hidden = false;
  if (showBudget) {
    sameText(e.budgetState, emsGuardText(manual) ? `Manual ${experimental} · ${emsGuardText(manual)}` : `${experimental} available`);
    sameText(e.restorationReserve, String(reserved));
    e.budgetState.dataset.tone = (experimental <= 0 || reserved > 0) ? "warning" : "accent";
    e.budgetState.dataset.restorationOnly = String(Boolean(budget.restoration_only));
    e.restorationReserve.dataset.tone = reserved > 0 ? "warning" : "accent";
    e.budgetState.title =
      `Total authorized: ${total} commands · consumed: ${consumed} · ` +
      `available for experiments: ${experimental} · reserved for restoration: ${reserved} · ` +
      `total remaining capacity: ${remaining}`;
    e.restorationReserve.title = e.budgetState.title;
  } else {
    sameText(e.budgetState, "—");
    sameText(e.restorationReserve, "—");
    e.budgetState.dataset.tone = "neutral";
    e.restorationReserve.dataset.tone = "neutral";
    e.budgetState.dataset.restorationOnly = "false";
    e.budgetState.title = "";
    e.restorationReserve.title = "";
  }

  const readiness = readinessPresentation(payload, alerts);
  sameText(e.readinessState, readiness.text);
  e.readinessState.dataset.tone = readiness.tone;
  e.readinessState.title = readiness.title;

  const progress = progressText();
  const messageText = progress || state.message || (state.error
    ? "Temporary API failure — showing last valid state."
    : (!allowed ? (payload.control_forbidden_reason || "") : ""));
  sameText(e.message, messageText);
  e.message.title = messageText;
  applyMessageSeverity(e.message, progress ? "pending"
    : state.message ? state.messageSeverity
    : state.error ? "error"
    : (!allowed && messageText ? "error" : "info"));

  const warningThreshold = authorizationWarningThreshold(manual);
  const warningParts = [];
  if (session && auth.granted && authorizationSeconds !== null &&
      authorizationSeconds <= warningThreshold) {
    warningParts.push(`Authorization expires in ${formatRemaining(authorizationSeconds)} — ` +
      "reserve time to restore; experimental Apply stops on expiry.");
  }
  if (session && auth.granted && sessionSeconds !== null && sessionSeconds <= 0 &&
      !manual.restoration_renewal_available) {
    warningParts.push("Session duration reached — experimental Apply stopped; " +
      `restoration remains available until authorization expiry in ${formatRemaining(authorizationSeconds)}.`);
  } else if (session && sessionSeconds !== null && sessionSeconds <= warningThreshold &&
             !manual.restoration_renewal_available) {
    warningParts.push(`Experimental session time remaining ${formatRemaining(sessionSeconds)} — ` +
      "reserve time to restore; experimental Apply stops at the limit.");
  }
  warningParts.push(...alerts.warnings);
  const warningText = [...new Set(warningParts.filter(Boolean))].join(" ");
  sameText(e.warningBanner, warningText);
  applyMessageSeverity(e.warningBanner, "warning");
  e.warningBanner.hidden = !warningText;

  const evaluation = manual.grid_import_criteria?.evaluation || {};
  const strictPolicy = policyIsStrict(payload, manual, session);
  const breach = Boolean(strictPolicy && evaluation.breach);
  sameText(e.gridBreach, breach ? criteriaBreachText(evaluation) : "");
  applyMessageSeverity(e.gridBreach, "warning");
  e.gridBreach.hidden = !breach;

  const restorationDiff = restoration.differences || {};
  const diffKeys = Object.keys(restorationDiff);
  const diffLabels = diffKeys.map(restorationFieldLabel);
  const diffSummary = diffLabels.join(", ");
  const uncertainWrites = restoration.uncertain_writes || [];
  let restorationText;
  let restorationActionable = false;
  if (uncertainWrites.length) {
    restorationText = uncertainWrites.length === 1
      ? "Uncertain write" : `Uncertain writes (${uncertainWrites.length})`;
    restorationActionable = true;
  } else if (restoration.required) {
    restorationText = `Original differs · ${diffLabels.length} setting${diffLabels.length === 1 ? "" : "s"}`;
    restorationActionable = Boolean(
      restoration.gateway_unavailable ||
      manual.restoration_renewal_available ||
      restoration.restore_available === false ||
      budget.restoration_only);
  } else if (session?.recovery_requires_reconciliation) {
    restorationText = "Original verified";
    restorationActionable = true;
  } else if (session) {
    restorationText = "No setting differs";
  } else if (latestCommand.action === "restore" && latestCommand.outcome === "verified") {
    restorationText = "Original restored";
  } else {
    restorationText = "No manual session obligation";
  }
  e.restorationState.title = [
    restorationText, diffSummary ? `Differences: ${diffSummary}` : null,
    restoration.required
      ? (manual.restoration_renewal_available
        ? "Restoration authorization required"
        : restoration.restore_available === false
          ? "Restoration unavailable — open Details"
          : "Restore & finish available")
      : null,
  ].filter(Boolean).join(" · ");
  sameText(e.restorationState, restorationText);
  e.restorationState.dataset.required = String(Boolean(restoration.required));
  e.restorationState.dataset.actionable = String(restorationActionable);
  e.restorationState.dataset.renewal = String(Boolean(manual.restoration_renewal_available));
  e.restorationState.dataset.tone = restorationActionable ? "warning" :
    (restoration.verified_original && session ? "good" :
      (latestCommand.action === "restore" && latestCommand.outcome === "verified" ? "good" : "neutral"));

  const restoreHandoverReason = emsHandoverReason(manual);
  let restoreFinishReason = "";
  if (!allowed) {
    restoreFinishReason = payload.control_forbidden_reason ||
      "Control restricted for this device.";
  } else if (state.busy) {
    restoreFinishReason = "Command in progress.";
  } else if (!session) {
    restoreFinishReason = restorePermission.blocked && restorePermission.reason
      ? restorePermission.reason
      : "Start an authorized session to enable Restore & finish";
  } else if (restoreHandoverReason) {
    restoreFinishReason = `${restoreHandoverReason} Take over manual control first.`;
  } else if (restorePermission.blocked) {
    restoreFinishReason = restorePermission.reason ||
      "Restore & finish is blocked by the backend.";
  }
  const restoreRetainsPeak = Boolean(
    restoration.persistent_thresholds_retained ||
    restoration.peak_restoration_classification &&
    String(restoration.peak_restoration_classification).startsWith("B_"));
  const restoreFinishActionTitle = session
    ? (restoration.required
      ? (manual.restoration_renewal_available
        ? (restoreRetainsPeak
          ? "Confirm restoration-only authorization, restore the original mode only (persistent Peak Shaving thresholds retained) and close the session"
          : "Confirm restoration-only authorization, restore exact original settings and close the session")
        : (restoreRetainsPeak
          ? "Restore the original mode only (persistent Peak Shaving thresholds retained), verify readback and close the session"
          : "Restore exact original settings, verify readback and close the session"))
      : (restoreRetainsPeak
        ? "Verify original mode, retain persistent Peak Shaving thresholds, end session and remove authorization"
        : "Verify original configuration, end session and remove authorization"))
    : "Start an authorized session to enable Restore & finish";
  state.restorationAction = {
    kind: "manual",
    available: !restoreFinishReason,
    reason: restoreFinishReason || "",
    title: restoreFinishReason || restoreFinishActionTitle,
    actionTitle: restoreFinishActionTitle,
    destination: manualRestorationDestinationText(payload),
    sessionActive: Boolean(session),
    obligated: Boolean(restoration.required || restoration.uncertain_writes?.length ||
      session?.recovery_requires_reconciliation),
    retainsPeakThresholds: restoreRetainsPeak,
    renewalAvailable: Boolean(manual.restoration_renewal_available),
  };

  const latestAvailable = latestCommand.available === true ||
    Boolean(latestCommand.outcome || latestCommand.status);
  if (latestAvailable) {
    sameText(e.latestCommandState, compactLatestCommandLabel(latestCommand));
    const duration = latestCommand.duration_s !== null &&
      latestCommand.duration_s !== undefined && Number.isFinite(Number(latestCommand.duration_s))
      ? `${Number(latestCommand.duration_s).toFixed(2)} s` : null;
    const when = latestCommand.requested_at
      ? formatTimestamp(latestCommand.requested_at).slice(11) : null;
    sameText(e.latestCommandDetail,
      [duration, when].filter(Boolean).join(" · "));
    const outcome = String(latestCommand.outcome || "");
    e.latestCommandState.dataset.outcome = outcome;
    e.latestCommandState.dataset.tone = outcome === "verified" ? "good"
      : outcome === "uncertain" || outcome === "failed" ? "danger"
        : outcome === "refused" ? "warning" : "neutral";
    e.latestCommandState.title = [
      latestCommand.message || null,
      latestCommand.status ? `Status: ${latestCommand.status}` : null,
      (latestCommand.blocker_codes || []).length
        ? `Blockers: ${(latestCommand.blocker_codes || []).join(", ")}` : null,
    ].filter(Boolean).join(" · ");
  } else {
    sameText(e.latestCommandState, "No command yet");
    sameText(e.latestCommandDetail, "");
    e.latestCommandState.dataset.outcome = "";
    e.latestCommandState.dataset.tone = "neutral";
    e.latestCommandState.title = "";
  }

  const sections = [];
  sections.push(detailSection("State", [
    ["Operator state", operator.state || presentation.state],
    ["Context", `${presentation.label}${presentation.detail ? ` · ${presentation.detail}` : ""}`],
    ["Device", payload.device_name || payload.device_id],
    ["Verified operating mode",
      verifiedMode === null ? "Unverified" : modeOperatorLabel(verifiedMode)],
  ]));
  sections.push(detailSection("Authorization", [
    ["Status", auth.granted
      ? (auth.purpose === "restore_only" ? "Restoration grant" : "Authorized")
      : (auth.error ? "Invalid authorization" : "No authorization")],
    ["Expires", auth.expires_at ? formatTimestamp(auth.expires_at) : "—"],
    ["Remaining", auth.granted ? formatRemaining(authorizationSeconds) : "—"],
    ["Session bound", auth.granted
      ? (auth.session_authorization_bound === false ? "No" :
        auth.session_authorization_bound === true ? "Yes" : "—") : "—"],
    ["Authorization ID", auth.authorization_id || "—"],
    ["Error", auth.error || ""],
  ]));
  if (auth.granted) {
    sections.push(detailSection("Command budget", [
      ["Total authorized", `${total} commands`],
      ["Consumed", `${consumed} commands`],
      ["Available for experiments", `${experimental} commands`],
      ["Reserved for restoration", `${reserved} commands`],
      ["Restoration steps required", detailValue(budget.restoration_commands_required)],
      ["Total remaining capacity", `${remaining} commands`],
      ["Reserve basis", String(budget.reserve_basis || "—").replaceAll("_", " ")],
    ]));
  }
  sections.push(detailSection("Permissions", [
    ["Apply", applyPermission.blocked ? "Blocked" :
      "Available subject to preflight"],
    ["Apply restriction", applyPermission.reason || "—"],
    ["Apply blocker code", applyPermission.blocker_code || "—"],
    ["Preflight required", applyPermission.preflight_required === false ? "No" : "Yes"],
    ["Restore", restorePermission.blocked ? "Blocked" :
      "Available subject to authorization and readback preflight"],
    ["Restore restriction", restorePermission.reason || "—"],
    ["Restoration renewal", restorePermission.requires_renewal ? "Required" : "Not required"],
    ["Effective scopes", (permission.effective_scopes || []).map(item =>
      `${item.label} (${item.register_hex}/${item.width})`).join(", ") || "None"],
  ]));
  sections.push(detailSection("Latest command", latestAvailable ? [
    ["Result", latestCommand.label || "Command result"],
    ["Action", latestCommand.action || "—"],
    ["Outcome", latestCommand.outcome || "—"],
    ["Duration", latestCommand.duration_s !== null &&
      latestCommand.duration_s !== undefined
      ? `${Number(latestCommand.duration_s).toFixed(3)} s` : "—"],
    ["Status", latestCommand.status || "—"],
    ["Request status", latestCommand.request_status || "—"],
    ["Classification", latestCommand.result_classification || "—"],
    ["Readback match", detailValue(latestCommand.readback_match)],
    ["Message", latestCommand.message || "—"],
    ["Blockers", (latestCommand.blockers || []).map(item =>
      `${item.code || "blocker"}${item.detail ? ` — ${item.detail}` : ""}`).join("; ") || "None"],
    ["Requested", latestCommand.requested_at || "—"],
  ] : [["Status", "No physical command recorded"]]));
  sections.push(detailSection("Restoration", [
    ["Destination", restoration.destination_label ||
      String(restoration.destination || "captured_original").replaceAll("_", " ")],
    ["Obligation", restoration.required ? "Required" : "None"],
    ["Original verified", restoration.verified_original ? "Yes" : "No"],
    ["Restore available", restoration.restore_available ? "Yes" : "No"],
    ["Renewal available", manual.restoration_renewal_available ? "Yes" : "No"],
    ["Renewal reason", manual.restoration_renewal_reason || "—"],
    ["Differences", diffLabels.join(", ") || "None"],
    ["Uncertain writes", String(uncertainWrites.length)],
    ["Last restore status", restoration.last_restore_status || "—"],
  ]));
  e.operatorTechnical.replaceChildren(...sections);

  // Session-wide and current-setting energy remain separate and explicit.
  const energy = manual.integrated_energy || {};
  sameText(e.energySession, energySummaryLine("Session-wide energy", energy.session));
  sameText(e.energyWindow, energySummaryLine("Current setting energy",
    energy.current_setting, evaluation, true));
}

function remoteDisabledCheck(payload, session, auth, allowed, canControl) {
  const remote = payload?.remote_power_control || {};
  const remoteAuthReady = Boolean(
    auth.purpose !== "restore_only" && auth.granted &&
    payload?.physical_write_authorized &&
    auth.session_authorization_bound !== false && remote.authorization_bounds);
  const remoteComplete = Boolean(remote.physical_readback_complete);
  return Boolean(!canControl || !remoteAuthReady || !remoteComplete);
}

function syncSelectOptions(select, options) {
  if (!select) return;
  const signature = options.map(item => `${item.value}:${item.label}`).join("|");
  if (select.dataset.optionsSignature === signature) return;
  select.replaceChildren(...options.map(item =>
    el("option", {value: item.value}, item.label)));
  select.dataset.optionsSignature = signature;
}

function remoteModeTitle(mode) {
  const normalized = validRemoteMode(mode);
  return {
    reactive_q: "Reactive power target (Q)",
    power_factor: "Power factor target (PF)",
    export_limit: "Active output limit",
    import_limit: "Active input limit",
  }[normalized] || remoteModeSpec({}, normalized).title;
}

function remoteAuthorizationState(payload, session, auth, allowed, busy,
                                  applyBlockReason = "") {
  const remote = payload?.remote_power_control || {};
  const authReady = Boolean(
    auth.purpose !== "restore_only" && auth.granted &&
    payload?.physical_write_authorized &&
    auth.session_authorization_bound !== false && remote.authorization_bounds);
  const complete = Boolean(remote.physical_readback_complete);
  const disabled = Boolean(!allowed || !session || !authReady || !complete || busy ||
    applyBlockReason);
  let reason = "";
  if (!allowed) reason = payload?.control_forbidden_reason || "Control forbidden";
  else if (!(payload?.control_capabilities?.write_path?.available ?? true))
    reason = controlCapabilityNote(payload);
  else if (!session) reason = "Session required";
  else if (applyBlockReason) reason = applyBlockReason;
  else if (!authReady) reason = "Authorization required";
  else if (!complete) reason = "Readback incomplete";
  else if (busy) reason = "Command in progress";
  return {disabled, reason, authReady, complete};
}

function renderCommissioning(payload, manual, session) {
  const e = state.elements;
  if (!e.commissioning) return;
  const auth = manual.authorization || {};
  const allowed = Boolean(payload.control_allowed);
  const busy = state.busy;
  const applyBlockReason = definitiveApplyBlock(payload, manual);
  const canControl = Boolean(allowed && session && auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false && !busy && !applyBlockReason);
  const compatibility = operatingCompatibility(payload);
  const activeMode = compatibility.current_mode ?? verifiedActualMode(payload, manual);
  const hiddenOperating = new Set(["self_use_mode", "passive_mode"]);
  const passiveOnly = new Set(["gdes", "blo", "bup", "extended_passive_schedule"]);
  let functions = (compatibility.functions || []).filter(item =>
    !hiddenOperating.has(item.id) && item.status !== "applicable" &&
    !(passiveOnly.has(item.id) && Number(activeMode) !== 3));
  if (!(compatibility.functions || []).length) {
    functions = [
      ["power_factor_target", "Power factor target"],
      ["active_output_limit", "Active output limit"],
      ["active_input_limit", "Active input limit"],
      ["feed_in_limit", "Feed-in limitation"],
      ["remote_on_off", "Remote on/off control"],
      ["unbalanced_support", "Unbalanced Support"],
      ...(Number(activeMode) === 3
        ? [["extended_passive_schedule", "Extended Passive scheduling"]] : []),
    ].map(([id, label]) => ({id, label, status: functionOperatingStatus(payload, id)}));
  }
  sameText(e.commissioningCount,
    `${functions.length} not in normal operation · verified ${modeOperatorLabel(activeMode)}`);
  if (e.commissioningFunctions) {
    e.commissioningFunctions.replaceChildren();
    if (!functions.length) {
      e.commissioningFunctions.append(el("p", {className: "control-note"}, "No uncommissioned functions for this device."));
    }
    for (const item of functions) {
      const row = el("div", {className: "control-commissioning-row",
        dataset: {function: item.id, status: item.status || "applicability_not_verified"}});
      const label = el("span", {className: "control-commissioning-label"}, item.label || item.id);
      const capability = capabilityFunction(payload, item.id) || {};
      const gatewayMissing = gatewaySupportUnavailable(capability);
      const rowStatus = gatewayMissing ? "gateway_unavailable" : (item.status || "applicability_not_verified");
      const rowLabel = gatewayMissing ? "Gateway support unavailable"
        : (item.status_label || functionOperatingLabel(item.status));
      const status = el("span", {className: "control-commission-status",
        dataset: {status: rowStatus}}, rowLabel);
      const descriptionInfo = FUNCTION_DESCRIPTIONS[item.id];
      const details = [
        ...(Array.isArray(item.reasons) ? item.reasons : []),
        ...(capability.gateway_capability_reason ? [capability.gateway_capability_reason] : []),
        ...(descriptionInfo?.title ? [descriptionInfo.title] : []),
      ];
      if (details.length) row.title = details.join(", ");
      row.append(label, status);
      if (descriptionInfo?.text) {
        row.append(el("span", {className: "control-commissioning-desc"},
          descriptionInfo.text));
      }
      e.commissioningFunctions.append(row);
    }
  }

  // Explicit commissioning controls for non-normal remote-power functions.
  const commissioningModes = REMOTE_MODE_FUNCTIONS.filter(([, functionId]) => {
    const status = functionOperatingStatus(payload, functionId);
    return status !== "applicable" && status !== "unsupported";
  }).map(([mode]) => mode);
  if (e.commissioningRemote) e.commissioningRemote.hidden = commissioningModes.length === 0;
  if (commissioningModes.length) {
    const requested = validRemoteMode(state.commissioningRemoteMode);
    const mode = commissioningModes.includes(requested) ? requested : commissioningModes[0];
    if (state.commissioningRemoteMode !== mode) state.commissioningRemoteMode = mode;
    syncSelectOptions(e.commissioningRemoteMode,
      commissioningModes.map(item => ({value: item, label: remoteModeTitle(item)})));
    if (e.commissioningRemoteMode && document.activeElement !== e.commissioningRemoteMode)
      e.commissioningRemoteMode.value = mode;
    const functionId = REMOTE_MODE_FUNCTIONS.find(([item]) => item === mode)?.[1];
    const status = functionOperatingStatus(payload, functionId);
    const modeBlocked = ["applicability_not_verified", "not_applicable", "unsupported"].includes(status);
    const spec = remoteModeSpec(payload, mode);
    const targetValue = remoteEngineeringValue(payload, spec.key);
    const hasCommissioningDraft =
      state.commissioningRemoteDraftValue !== null &&
      state.commissioningRemoteDraftValue !== undefined;
    const draftValue = hasCommissioningDraft
      ? state.commissioningRemoteDraftValue
      : (document.activeElement === e.commissioningRemoteValue
        ? parseStrictNumber(e.commissioningRemoteValue.value) : targetValue);
    e.commissioningRemoteValue.min = String(spec.min);
    e.commissioningRemoteValue.max = String(spec.max);
    e.commissioningRemoteValue.step = String(spec.step);
    e.commissioningRemoteValue.setAttribute("aria-label",
      `${spec.title} in ${spec.unit}, ${spec.step} ${spec.unit} steps`);
    if (!hasCommissioningDraft &&
        document.activeElement !== e.commissioningRemoteValue) {
      e.commissioningRemoteValue.value = targetValue === null ? "" :
        String(Number(Number(targetValue).toFixed(spec.digits)));
    } else if (hasCommissioningDraft && state.commissioningRemoteDraftValue === "" &&
        document.activeElement !== e.commissioningRemoteValue) {
      e.commissioningRemoteValue.value = "";
    }
    e.commissioningRemoteValue.setAttribute("aria-invalid", String(
      hasCommissioningDraft && (state.commissioningRemoteDraftValue === "" ||
        draftValue === null)));
    sameText(e.commissioningRemoteUnit, spec.unit);
    sameText(e.commissioningRemoteStatus,
      `${spec.title} · ${functionOperatingLabel(status)}`);
    e.commissioningRemoteStatus.dataset.status = status || "applicability_not_verified";
    sameText(e.commissioningRemoteReadback,
      `Desired ${draftValue !== null && draftValue !== "" &&
        Number.isFinite(Number(draftValue))
        ? `${Number(Number(draftValue).toFixed(spec.digits))} ${spec.unit}` : "—"}` +
      ` · Verified ${formatRemoteTargetValue(spec, targetValue)}`);
    const remoteState = remoteAuthorizationState(
      payload, session, auth, allowed, busy, applyBlockReason);
    const reason = modeBlocked
      ? (status === "applicability_not_verified"
        ? `Not verified in operating mode ${modeOperatorLabel(verifiedActualMode(payload, manual))}.`
        : status === "not_applicable"
          ? `Not applicable in operating mode ${modeOperatorLabel(verifiedActualMode(payload, manual))}.`
          : "Unsupported by this device or firmware.")
      : remoteState.reason;
    e.commissioningRemoteMode.disabled = Boolean(modeBlocked);
    e.commissioningRemoteValue.disabled = Boolean(modeBlocked || remoteState.disabled);
    e.commissioningRemoteApply.disabled = Boolean(modeBlocked || Boolean(reason) ||
      remoteState.disabled);
    e.commissioningRemoteApply.title = reason;
    sameText(e.commissioningRemoteNote, reason);
    e.commissioningRemoteNote.hidden = !reason;
    e.commissioningRemoteApply.textContent = spec.applyLabel;
  }

  // Remote on/off 0x1104/1: once physically commissioned and applicable in
  // the verified mode it is exposed with normal Inverter AC controls; otherwise
  // unresolved/mode-limited/other-device status remains in Commissioning.
  const remoteOnOff = payload.remote_on_off_control || {};
  const remoteOnOffCapability = capabilityFunction(payload, "remote_on_off") || {};
  const remoteOnOffScope = (payload.physical_command?.authorization?.allowed_commands || [])
    .some(scope => scope.kind === "remote_on_off");
  const remoteOnOffStatus = functionOperatingStatus(payload, "remote_on_off");
  const remoteOnOffModeBlocked = ["applicability_not_verified", "not_applicable",
    "unsupported"].includes(remoteOnOffStatus);
  const remoteOnOffImplemented = remoteOnOff.software_implemented ??
    remoteOnOffCapability.software_implemented ?? true;
  const remoteOnOffGatewayOk = (remoteOnOff.gateway_capability_available ??
    remoteOnOffCapability.gateway_capability_available) === true;
  const remoteOnOffGatewayReason = remoteOnOff.gateway_capability_reason ||
    remoteOnOffCapability.gateway_capability_reason ||
    remoteOnOffCapability.gateway_capability_status || "gateway command rule missing";
  const remoteOnOffAuthorized = Boolean(remoteOnOff.available || remoteOnOffScope);
  const remoteOnOffVisible = Boolean(remoteOnOffImplemented &&
    remoteOnOffStatus !== "unsupported");
  const remoteOnOffNormal = Boolean(remoteOnOffVisible &&
    remoteOnOffStatus === "applicable");
  if (e.remoteOnOffBlock && e.remoteOnOffNormalSlot &&
      e.remoteOnOffCommissioningSlot) {
    const targetSlot = remoteOnOffNormal
      ? e.remoteOnOffNormalSlot : e.remoteOnOffCommissioningSlot;
    if (e.remoteOnOffBlock.parentElement !== targetSlot) {
      targetSlot.append(e.remoteOnOffBlock);
    }
    e.remoteOnOffNormalSlot.hidden = !remoteOnOffNormal;
    e.remoteOnOffCommissioningSlot.hidden = remoteOnOffNormal || !remoteOnOffVisible;
  }
  if (e.remoteOnOffBlock) e.remoteOnOffBlock.hidden = !remoteOnOffVisible;
  if (e.remoteOnOffTag) {
    const tagText = !remoteOnOffGatewayOk ? "Gateway support unavailable"
      : remoteOnOffStatus === "applicable" ? "Commissioned · Self-use"
      : functionOperatingLabel(remoteOnOffStatus);
    sameText(e.remoteOnOffTag, tagText);
    e.remoteOnOffTag.dataset.status = remoteOnOffGatewayOk
      ? remoteOnOffStatus : "gateway_unavailable";
  }
  if (remoteOnOffVisible) {
    const current = session?.current_verified_values?.["remote_on_off"] ??
      remoteOnOff.current_verified?.remote_on_off ?? remoteOnOff.actual;
    const numeric = Number.isInteger(Number(current)) ? Number(current) : 1;
    const value = state.remoteOnOffDraft !== null
      ? state.remoteOnOffDraft : ([0, 1].includes(numeric) ? numeric : 1);
    if (e.remoteOnOffSelect) e.remoteOnOffSelect.value = String(value);
    const remoteOnOffDisabled = Boolean(!canControl || !session ||
      !remoteOnOffAuthorized || !remoteOnOffGatewayOk || remoteOnOffModeBlocked);
    if (e.remoteOnOffSelect) e.remoteOnOffSelect.disabled = remoteOnOffDisabled;
    if (e.remoteOnOffApply) e.remoteOnOffApply.disabled = remoteOnOffDisabled;
    const reason = !remoteOnOffImplemented
      ? "Not implemented."
      : !remoteOnOffGatewayOk
        ? `Gateway support unavailable (${String(remoteOnOffGatewayReason).replaceAll("_", " ")}).`
        : remoteOnOffStatus === "applicability_not_verified"
          ? `Not verified in operating mode ${modeOperatorLabel(activeMode)}.`
          : remoteOnOffStatus === "not_applicable"
            ? `Not applicable in operating mode ${modeOperatorLabel(activeMode)}.`
            : remoteOnOffStatus === "unsupported"
              ? "Unsupported by this device or firmware."
              : !remoteOnOffAuthorized ? "Authorization required"
                : !session ? "Session required"
                  : applyBlockReason ? applyBlockReason
                    : !canControl ? "Authorization required"
                      : "";
    sameText(e.remoteOnOffNote, reason);
    if (e.remoteOnOffNote) e.remoteOnOffNote.hidden = !reason;
    if (e.remoteOnOffApply) e.remoteOnOffApply.title = reason;
    sameText(e.remoteOnOffReadback,
      `Verified: ${[0, 1].includes(numeric)
        ? `${numeric} · ${numeric === 1 ? "Power on" : "Power off (operational stop only)"}`
        : "—"} · not electrical isolation`);
  }
}

function computePendingPlan(payload, manual, session) {
  const changes = [];
  const steps = [];
  let error = "";
  const setError = message => { if (!error && message) error = message; };
  const verifiedMode = verifiedActualMode(payload, manual);
  if (verifiedMode !== null && [0, 3, 4].includes(Number(verifiedMode))) {
    state.lastKnownMode = Number(verifiedMode);
  }
  const stableMode = verifiedMode !== null
    ? Number(verifiedMode) : state.lastKnownMode;
  let selectedMode = state.modeDraft !== null
    ? Number(state.modeDraft) : stableMode;
  if (![0, 3, 4].includes(selectedMode)) selectedMode = 0;
  const modeChanged = verifiedMode === null
    ? state.modeDraft !== null : selectedMode !== Number(verifiedMode);

  // Passive schedule values (six-word 0x1187/6) and optional extended block.
  // Only explicit drafts form pending changes; an untouched editor must leave
  // Apply disabled even before a verified readback exists.
  const scheduleVerified = scheduleVerifiedValues(payload, manual, session);
  const scheduleValuesRaw = scheduleControlValues(payload, manual, session);
  const scheduleHasDraft = SCHEDULE_FIELDS.some(spec => {
    const draft = state.scheduleDrafts[spec.key];
    return draft !== null && draft !== undefined;
  });
  let scheduleChanged = false;
  let scheduleValues = {};
  if (selectedMode === 3 && scheduleHasDraft) {
    for (const spec of SCHEDULE_FIELDS) {
      const [min, max] = scheduleProposalBounds(payload, manual, spec.key);
      const desiredRaw = scheduleValuesRaw[spec.key];
      const verified = scheduleVerified[spec.key];
      if (verified === null || desiredRaw !== verified ||
          String(desiredRaw) !== String(verified)) {
        scheduleChanged = true;
        changes.push({
          group: "Passive", key: spec.key,
          label: spec.title,
          from: verified, to: desiredRaw, unit: "W",
        });
      }
      if (desiredRaw === "") {
        setError(`${spec.title} is empty — enter a whole number of watts.`);
      } else {
        const integer = parseStrictInteger(desiredRaw);
        if (integer === null) setError(`${spec.title} must be a whole number of watts.`);
        else if (integer < min || integer > max) {
          setError(`${spec.title} must be within ${min}..${max} W.`);
        } else scheduleValues[spec.key] = integer;
      }
    }
    if (Object.keys(scheduleValues).length === SCHEDULE_FIELDS.length) {
      if (scheduleValues.blo_w > scheduleValues.bup_w) {
        setError(`Battery minimum ${scheduleValues.blo_w} W must be <= maximum ${scheduleValues.bup_w} W.`);
      }
      if (scheduleChanged) {
        const passiveReason = scheduleApplyReason(
          payload, manual, session, scheduleValues, {requireVerifiedPassive: false});
        if (passiveReason) setError(passiveReason);
      }
    }
  }

  const extendedControl = manual?.extended_schedule_control || {};
  const extendedAvailable = Boolean(selectedMode === 3 && extendedControl.available);
  const extendedHasDraft = EXTENDED_SCHEDULE_FIELDS.some(spec => {
    const draft = state.extendedDrafts[spec.key];
    return draft !== null && draft !== undefined;
  });
  let extendedChanged = false;
  const extendedValues = {};
  if (extendedAvailable && extendedHasDraft) {
    const extendedBounds = extendedControl.authorized_bounds || extendedControl.bounds || {};
    const extendedVerifiedSource = session?.current_verified_values ||
      extendedControl.current_verified || {};
    for (const spec of EXTENDED_SCHEDULE_FIELDS) {
      const bounds = Array.isArray(extendedBounds[spec.key])
        ? extendedBounds[spec.key] : [-500, 500];
      const verifiedParam = parameterByKey(payload, spec.key).actual_physical_value;
      const verifiedRaw = extendedVerifiedSource?.[spec.key] ?? verifiedParam;
      const draft = state.extendedDrafts[spec.key];
      const desiredRaw = draft !== null && draft !== undefined
        ? draft : Number(verifiedRaw ?? 0);
      if (verifiedRaw === null || desiredRaw !== verifiedRaw ||
          String(desiredRaw) !== String(verifiedRaw)) {
        extendedChanged = true;
        changes.push({
          group: "Advanced", key: spec.key, label: spec.title,
          from: verifiedRaw, to: desiredRaw, unit: "W",
        });
      }
      if (desiredRaw === "") {
        setError(`${spec.title} is empty — enter a whole number of watts.`);
      } else {
        const integer = parseStrictInteger(desiredRaw);
        if (integer === null || integer < Number(bounds[0]) || integer > Number(bounds[1])) {
          setError(`${spec.title} must be an integer within ${bounds[0]}..${bounds[1]} W.`);
        } else extendedValues[spec.key] = integer;
      }
    }
    if (extendedChanged && Object.keys(extendedValues).length === EXTENDED_SCHEDULE_FIELDS.length && !scheduleHasDraft) {
      // Extended writes also include the three base Passive fields; validate
      // them from verified values when no base-field draft is active.
      const baseCheck = scheduleControlValues(payload, manual, session);
      for (const spec of SCHEDULE_FIELDS) {
        const [min, max] = scheduleProposalBounds(payload, manual, spec.key);
        const integer = parseStrictInteger(baseCheck[spec.key]);
        if (integer === null || integer < min || integer > max) {
          setError(`${spec.title} must be within ${min}..${max} W.`);
        } else scheduleValues[spec.key] = integer;
      }
    }
    if (extendedChanged && Object.keys(extendedValues).length === EXTENDED_SCHEDULE_FIELDS.length &&
        Object.keys(scheduleValues).length === SCHEDULE_FIELDS.length) {
      if (scheduleValues.blo_w > scheduleValues.bup_w) {
        setError(`Battery minimum ${scheduleValues.blo_w} W must be <= maximum ${scheduleValues.bup_w} W.`);
      }
      const passiveReason = scheduleApplyReason(
        payload, manual, session, scheduleValues, {requireVerifiedPassive: false});
      if (passiveReason) setError(passiveReason);
    }
  }

  // Peak Shaving thresholds (persistent 0x1130/4 block).
  const peak = payload.peak_shaving_control || {};
  const peakHasDraft = PEAK_SHAVING_FIELDS.some(spec => {
    const draft = state.peakShavingDrafts[spec.key];
    return draft !== null && draft !== undefined;
  });
  let peakChanged = false;
  const peakValues = {};
  const peakSource = session?.current_verified_values ||
    peak.current_verified || peak.actual || {};
  const peakFieldList = peak.fields || [];
  const peakVerified = {};
  for (const spec of PEAK_SHAVING_FIELDS) {
    const fieldObj = peakFieldList.find(item => item.key === spec.key) || {};
    peakVerified[spec.key] = peakSource?.[spec.key] ?? fieldObj.current_verified ??
      fieldObj.actual ?? null;
  }
  const peakConfigured = PEAK_SHAVING_FIELDS.every(spec => {
    const fieldObj = peakFieldList.find(item => item.key === spec.key) || {};
    const bounds = Array.isArray(fieldObj.bounds) ? fieldObj.bounds
      : (peak.authorized_bounds?.[spec.key] || peak.bounds?.[spec.key] || [100, 65535]);
    const value = parseStrictInteger(peakVerified[spec.key]);
    return value !== null && value >= Number(bounds[0] ?? 100) &&
      value <= Number(bounds[1] ?? 65535);
  });
  if (selectedMode === 4) {
    if (peakHasDraft) {
      for (const spec of PEAK_SHAVING_FIELDS) {
        const fieldObj = peakFieldList.find(item => item.key === spec.key) || {};
        const bounds = Array.isArray(fieldObj.bounds) ? fieldObj.bounds
          : (peak.authorized_bounds?.[spec.key] || peak.bounds?.[spec.key] || [100, 65535]);
        const minValue = Number(bounds[0] ?? 100);
        const maxValue = Number(bounds[1] ?? 65535);
        const verified = peakVerified[spec.key];
        const draft = state.peakShavingDrafts[spec.key];
        const desiredRaw = draft !== null && draft !== undefined
          ? draft : verified;
        if (verified === null || desiredRaw !== verified ||
            String(desiredRaw) !== String(verified)) {
          peakChanged = true;
          changes.push({
            group: "Peak Shaving", key: spec.key, label: spec.title,
            from: verified, to: desiredRaw, unit: "W",
          });
        }
        if (desiredRaw === "") {
          setError(`${spec.title} is empty — enter a whole number from ${minValue} to ${maxValue} W.`);
        } else {
          const integer = parseStrictInteger(desiredRaw);
          if (integer === null || integer < minValue || integer > maxValue) {
            setError(`${spec.title} must be a whole number from ${minValue} to ${maxValue} W.`);
          } else peakValues[spec.key] = integer;
        }
      }
    } else if (peakConfigured) {
      for (const spec of PEAK_SHAVING_FIELDS) {
        peakValues[spec.key] = parseStrictInteger(peakVerified[spec.key]);
      }
    }
    const finalPeakConfigured = PEAK_SHAVING_FIELDS.every(spec =>
      Number.isInteger(peakValues[spec.key]) && peakValues[spec.key] >= 100 &&
      peakValues[spec.key] <= 65535);
    if (!finalPeakConfigured && !error) {
      setError(peakThresholdUnavailableReason(payload) ||
        "Apply threshold settings first.");
    }
    if (peakChanged) {
      if (!peak.software_implemented) {
        setError("Peak Shaving thresholds are not implemented.");
      } else if (!peak.physical_threshold_writes_available) {
        setError("Peak Shaving writes disabled pending operator approval and an exact restoration procedure.");
      } else if (Number(verifiedMode) === 4 && selectedMode === 4) {
        const block = peakUpdateBlock(payload);
        if (block) setError(block);
      } else {
        if (peak.gateway_capability_available === false) {
          setError("Peak Shaving threshold writes unavailable — gateway support is missing.");
        }
        const scopes = payload.physical_command?.authorization?.allowed_commands || [];
        const allowedModes = scopes.find(scope => scope.kind === "operating_mode")?.allowed_values || [];
        if (verifiedMode !== 0 && !allowedModes.includes(0)) {
          setError("Authorization must include Self-use mode 0 to configure Peak Shaving thresholds.");
        }
        if (selectedMode !== 0 && !allowedModes.includes(selectedMode)) {
          setError(`Authorization must include operating mode ${modeOperatorLabel(selectedMode)}.`);
        }
      }
    }
  }

  // Advanced Inverter AC target (0x1105/5).
  const remote = payload.remote_power_control || {};
  const normalRemoteModes = REMOTE_MODE_FUNCTIONS
    .filter(([, functionId]) =>
      functionOperatingStatus(payload, functionId) === "applicable")
    .map(([mode]) => mode);
  let remoteChanged = false;
  let remotePlanValues = null;
  let remoteLabel = "";
  if (normalRemoteModes.length) {
    const requested = validRemoteMode(state.remoteDraftMode);
    const remoteMode = normalRemoteModes.includes(requested)
      ? requested : normalRemoteModes[0];
    const spec = remoteModeSpec(payload, remoteMode);
    const targetValue = remoteEngineeringValue(payload, spec.key);
    const hasDraft = state.remoteDraftValue !== null && state.remoteDraftValue !== undefined;
    const draftRaw = hasDraft ? state.remoteDraftValue : targetValue;
    const engineering = parseStrictNumber(draftRaw);
    if (!hasDraft && !state.remoteModeDirty) {
      // No pending Inverter AC target edit.
    } else if (draftRaw === "" || (hasDraft && engineering === null)) {
      setError(`${spec.title} is empty or invalid — enter a number.`);
    } else if (engineering !== null &&
        (engineering < spec.min - 1e-9 || engineering > spec.max + 1e-9)) {
      setError(`${spec.title} must be within ${spec.min}..${spec.max} ${spec.unit}.`);
    } else if (engineering !== null) {
      const rawSteps = engineering / spec.scale;
      if (Math.abs(rawSteps - Math.round(rawSteps)) > 1e-6) {
        setError(`${spec.title} resolution is ${spec.step} ${spec.unit}.`);
      } else {
        const proposal = buildRemoteProposal(payload, remoteMode, engineering);
        if (proposal) {
          const baseline = {
            power_control_flags: remoteRawValue(payload, "power_control_flags"),
            active_export_limit_raw: remoteRawValue(payload, "active_export_limit_raw"),
            active_import_limit_raw: remoteRawValue(payload, "active_import_limit_raw"),
            reactive_power_setpoint_raw: remoteRawValue(payload, "reactive_power_setpoint_raw"),
            power_factor_setpoint_raw: remoteRawValue(payload, "power_factor_setpoint_raw"),
          };
          const differing = Object.keys(proposal).filter(key =>
            proposal[key] !== baseline[key]);
          if (differing.length) {
            remoteChanged = true;
            remotePlanValues = proposal;
            const remotePrefix = {
              reactive_q: "Reactive Q", power_factor: "Power factor",
              export_limit: "Active output limit", import_limit: "Active import limit",
            }[remoteMode] || spec.title;
            remoteLabel = `${remotePrefix} ${Number(engineering.toFixed(spec.digits))} ${spec.unit}`;
            const verifiedDisplay = targetValue === null || targetValue === undefined ? "—"
              : `${Number(Number(targetValue).toFixed(spec.digits))} ${spec.unit}`;
            const desiredDisplay = `${Number(engineering.toFixed(spec.digits))} ${spec.unit}`;
            if (verifiedDisplay !== desiredDisplay || differing.some(key =>
              key !== spec.key && key !== "power_control_flags")) {
              changes.push({
                group: "Advanced", key: spec.key, label: spec.title,
                from: verifiedDisplay, to: desiredDisplay, unit: "",
              });
            } else if (differing.some(key => key === "power_control_flags")) {
              changes.push({
                group: "Advanced", key: spec.key, label: `${spec.title} mode`,
                from: "inactive/other mode", to: "active", unit: "",
              });
            }
            const remoteState = remoteAuthorizationState(
              payload, session, manual.authorization || {}, Boolean(payload.control_allowed),
              state.busy, definitiveApplyBlock(payload, manual));
            if (remoteState.reason) setError(remoteState.reason);
            else if (remoteDisabledCheck(payload, session, manual.authorization || {},
              Boolean(payload.control_allowed), true)) {
              setError("Authorization, session or readback prerequisite is missing for Inverter AC targets.");
            }
          }
        }
      }
    }
  }

  // Advanced Feed-in limitation (0x1023/2).
  const feedIn = payload.feed_in_limit_control || {};
  const feedInCapability = capabilityFunction(payload, "feed_in_limit") || {};
  const feedInStatus = functionOperatingStatus(payload, "feed_in_limit");
  const feedInVisible = Boolean((feedIn.software_implemented ?? feedInCapability.software_implemented ?? true) &&
    feedInStatus !== "unsupported" &&
    !["applicability_not_verified", "not_applicable"].includes(feedInStatus));
  let feedInChanged = false;
  let feedInPlanValues = null;
  let feedInLabel = "";
  if (feedInVisible) {
    const feedInCurrent = session?.current_verified_values ||
      feedIn.current_verified || feedIn.actual || {};
    const verifiedModeValue = Number(feedInCurrent.feed_in_limitation_mode ?? 0);
    const verifiedPower = Number(feedInCurrent.feed_in_power_limit_w ?? 0);
    const draftMode = state.feedInDraftMode;
    const draftPower = state.feedInDraftPower;
    const desiredModeRaw = draftMode !== null && draftMode !== undefined
      ? draftMode : verifiedModeValue;
    const desiredPowerRaw = draftPower !== null && draftPower !== undefined
      ? draftPower : verifiedPower;
    const desiredMode = parseStrictInteger(desiredModeRaw);
    const desiredPower = parseStrictInteger(desiredPowerRaw);
    const bounds = feedIn.authorized_bounds?.feed_in_power_limit_w ||
      feedIn.bounds?.feed_in_power_limit_w || [0, 500];
    if (desiredMode === null || ![0, 1].includes(desiredMode)) {
      setError("Feed-in mode must be 0 (disabled) or 1 (default feed-in / anti-backflow).");
    }
    if (desiredPower === null || desiredPower < Number(bounds[0]) ||
        desiredPower > Number(bounds[1]) || desiredPower % 100 !== 0) {
      setError(`Feed-in power limit must be a multiple of 100 W within ${bounds[0]}..${bounds[1]} W.`);
    }
    if (desiredModeRaw !== verifiedModeValue || desiredPowerRaw !== verifiedPower) {
      feedInChanged = true;
      if (desiredMode !== null && desiredPower !== null) {
        feedInPlanValues = {
          feed_in_limitation_mode: desiredMode,
          feed_in_power_limit_w: desiredPower,
        };
        feedInLabel = `Feed-in limit mode ${desiredMode} · ${desiredPower} W`;
        changes.push({
          group: "Advanced", key: "feed_in_power_limit_w",
          label: "Feed-in limitation",
          from: `mode ${verifiedModeValue} · ${verifiedPower} W`,
          to: `mode ${desiredMode} · ${desiredPower} W`, unit: "",
        });
      }
      const gatewayAvailable = (feedIn.gateway_capability_available ??
        feedInCapability.gateway_capability_available) === true;
      if (!gatewayAvailable) setError("Feed-in limitation not available — Gateway support unavailable.");
      else if (!(feedIn.available || (payload.physical_command?.authorization?.allowed_commands || [])
        .some(scope => scope.kind === "feed_in_limit"))) {
        setError("Feed-in limitation not available — Authorization required.");
      }
    }
  }

  // Advanced Remote start/stop (0x1104/1).
  const remoteOnOff = payload.remote_on_off_control || {};
  const remoteOnOffCapability = capabilityFunction(payload, "remote_on_off") || {};
  const remoteOnOffStatus = functionOperatingStatus(payload, "remote_on_off");
  const remoteOnOffVisible = Boolean((remoteOnOff.software_implemented ??
    remoteOnOffCapability.software_implemented ?? true) &&
    remoteOnOffStatus !== "unsupported");
  let remoteOnOffChanged = false;
  let remoteOnOffPlanValues = null;
  let remoteOnOffLabel = "";
  if (remoteOnOffVisible) {
    const currentRaw = session?.current_verified_values?.remote_on_off ??
      remoteOnOff.current_verified?.remote_on_off ?? remoteOnOff.actual;
    const current = Number.isInteger(Number(currentRaw)) ? Number(currentRaw) : 1;
    const desired = state.remoteOnOffDraft !== null ? state.remoteOnOffDraft : current;
    if (desired !== current) {
      remoteOnOffChanged = true;
      remoteOnOffPlanValues = {remote_on_off: desired};
      remoteOnOffLabel = desired === 0 ? "Remote power off (0)" : "Remote power on (1)";
      changes.push({
        group: "Advanced", key: "remote_on_off", label: "Remote start/stop",
        from: current === 0 ? "Off" : "On", to: desired === 0 ? "Off" : "On", unit: "",
      });
      const gatewayAvailable = (remoteOnOff.gateway_capability_available ??
        remoteOnOffCapability.gateway_capability_available) === true;
      if (!gatewayAvailable) setError("Remote start/stop not available — Gateway support unavailable.");
      else if (!remoteOnOff.available) setError("Remote start/stop not available — Authorization required.");
    }
  }

  // Order the required physical commands and preserve command families.
  // Independent Inverter AC / Grid / remote on-off commands run first while
  // the verified operating mode is unchanged; mode-dependent Passive/Peak
  // sequences then switch modes only where required. Every step remains a
  // separate propose -> review -> apply transaction.
  if (remoteChanged && remotePlanValues) {
    steps.push({
      kind: "remote_power_block", label: remoteLabel,
      summary: `Apply ${remoteLabel}`,
      values: remotePlanValues, address: 0x1105, width: 5,
    });
  }
  if (feedInChanged && feedInPlanValues) {
    steps.push({
      kind: "feed_in_limit", label: feedInLabel,
      summary: `Apply ${feedInLabel}`,
      values: feedInPlanValues, address: 0x1023, width: 2,
    });
  }
  if (remoteOnOffChanged && remoteOnOffPlanValues) {
    steps.push({
      kind: "remote_on_off", label: remoteOnOffLabel,
      summary: remoteOnOffLabel,
      values: remoteOnOffPlanValues, address: 0x1104, width: 1,
      rawWords: [Number(remoteOnOffPlanValues.remote_on_off)],
    });
  }
  if (scheduleChanged || extendedChanged) {
    if (Number(verifiedMode) !== 3) steps.push(modeStep(3));
    if (extendedChanged) {
      const values = {...scheduleValues, ...extendedValues};
      steps.push({
        kind: "passive_schedule_extended",
        label: "Extended schedule " + [
          `Grid power target ${values.gdes_w} W`,
          `Battery minimum ${values.blo_w} W`,
          `Maximum battery charging power ${values.bup_w} W`,
          `Allowed feed-in power ${values.allowed_feed_in_w} W`,
          `Allowed grid import power ${values.allowed_grid_import_w} W`,
        ].join(", "),
        summary: "Apply extended 10-word Passive schedule",
        values, address: 0x1187, width: 10,
      });
    } else {
      const values = {
        gdes_w: Number(scheduleValues.gdes_w),
        blo_w: Number(scheduleValues.blo_w),
        bup_w: Number(scheduleValues.bup_w),
      };
      steps.push({
        kind: "passive_schedule",
        label: scheduleChangeLabel(values, scheduleVerified),
        summary: "Apply Passive schedule (Grid power target, Battery minimum, " +
          "Maximum battery charging power atomic block)",
        values, address: 0x1187, width: 6,
        rawWords: passiveScheduleWords(values),
      });
    }
  } else if (peakChanged) {
    if (Number(verifiedMode) !== 0) steps.push(modeStep(0));
    const buy = Number(peakValues.peak_shaving_threshold_1_w);
    const sell = Number(peakValues.peak_shaving_threshold_2_w);
    const peakStep = {
      kind: "peak_shaving_thresholds",
      label: `Persistent Peak Shaving Import limit ${buy} W / Export limit ${sell} W`,
      summary: `Apply persistent Peak Shaving Import limit ${buy} W, Export limit ${sell} W`,
      values: {
        peak_shaving_threshold_1_w: buy,
        peak_shaving_threshold_2_w: sell,
      },
      address: 0x1130, width: 4, rawWords: [0, buy, 0, sell],
    };
    if (Number(verifiedMode) === 4 && selectedMode === 4) {
      peakStep.label = "Save limits";
    }
    steps.push(peakStep);
    if (selectedMode !== 0) steps.push(modeStep(selectedMode));
  } else if (modeChanged) {
    steps.push(modeStep(selectedMode));
  }

  if (modeChanged) {
    changes.unshift({
      group: "Mode", key: "energy_storage_mode", label: "Operating mode",
      from: verifiedMode === null ? "unverified" : modeOperatorLabel(verifiedMode),
      to: modeOperatorLabel(selectedMode), unit: "",
    });
  }

  const destination = {mode: selectedMode, schedule: null, peak: null};
  if (selectedMode === 3) {
    const schedule = {};
    for (const spec of SCHEDULE_FIELDS) {
      let value = null;
      if (scheduleChanged &&
          Object.prototype.hasOwnProperty.call(scheduleValues, spec.key)) {
        value = scheduleValues[spec.key];
      }
      if (value === null) value = parseStrictInteger(scheduleVerified[spec.key]);
      if (value === null) value = parseStrictInteger(scheduleValuesRaw[spec.key]);
      schedule[spec.key] = value;
    }
    destination.schedule = schedule;
  } else if (selectedMode === 4) {
    destination.peak = {
      import_w: parseStrictInteger(
        peakChanged && peakValues.peak_shaving_threshold_1_w !== undefined
          ? peakValues.peak_shaving_threshold_1_w
          : peakVerified.peak_shaving_threshold_1_w),
      export_w: parseStrictInteger(
        peakChanged && peakValues.peak_shaving_threshold_2_w !== undefined
          ? peakValues.peak_shaving_threshold_2_w
          : peakVerified.peak_shaving_threshold_2_w),
    };
  }
  return {
    changes, steps, error,
    hasChanges: changes.length > 0,
    verifiedMode, selectedMode, modeChanged,
    scheduleChanged, extendedChanged, peakChanged,
    remoteChanged, feedInChanged, remoteOnOffChanged,
    destination,
  };
}

function formatPlainWatts(value) {
  if (value === null || value === undefined || value === "") return "—";
  return Number.isFinite(Number(value)) ? `${Number(value)} W` : "—";
}

function operatingModeDestinationText(destination) {
  if (!destination) return "";
  const mode = Number(destination.mode);
  if (mode === 0) {
    return "Self-use (0) — inverter manages battery charging and grid exchange";
  }
  if (mode === 3) {
    const schedule = destination.schedule || {};
    return "Passive (3) — " +
      `Grid power target ${formatPlainWatts(schedule.gdes_w)} · ` +
      `Battery minimum ${formatPlainWatts(schedule.blo_w)} · ` +
      `Maximum battery charging power ${formatPlainWatts(schedule.bup_w)}`;
  }
  if (mode === 4) {
    const peak = destination.peak || {};
    return "Peak Shaving (4) — " +
      `Import limit ${formatPlainWatts(peak.import_w)} · ` +
      `Export limit ${formatPlainWatts(peak.export_w)}`;
  }
  return modeOperatorLabel(mode);
}

function formatPendingValue(value, unit = "") {
  if (value === null || value === undefined) return "—";
  if (value === "") return "empty";
  return unit === "W" ? `${value} W` : String(value);
}

function renderPendingChanges(payload, manual, session, pending) {
  const e = state.elements;
  if (!e?.applyChanges) return;
  const auth = manual.authorization || {};
  const allowed = Boolean(payload.control_allowed);
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  const canControl = Boolean(allowed && session && authorized && !state.busy &&
    !definitiveApplyBlock(payload, manual));
  const pendingText = pending.hasChanges
    ? pending.changes.map(item => `${item.label}: ` +
        `${formatPendingValue(item.from, item.unit)} → ${formatPendingValue(item.to, item.unit)}`).join(" · ")
    : "No pending changes";
  sameText(e.pendingSummary, pending.hasChanges
    ? `${pending.changes.length} pending change${pending.changes.length === 1 ? "" : "s"} · ${pendingText}`
    : pendingText);
  e.pendingSummary.dataset.hasChanges = String(Boolean(pending.hasChanges));
  const stepText = pending.steps.length
    ? "On Apply: " + pending.steps.map((step, index) =>
        `${index + 1}. ${step.summary || step.label}`).join(" → ")
    : "";
  sameText(e.pendingSteps, stepText);
  e.pendingSteps.hidden = !stepText;
  const destinationText = pending.modeChanged && pending.destination
    ? `Destination after confirmation: ${operatingModeDestinationText(pending.destination)}`
    : "";
  if (e.pendingDestination) {
    sameText(e.pendingDestination, destinationText);
    e.pendingDestination.hidden = !destinationText;
  }
  let reason = "";
  const handoverReason = emsHandoverReason(manual);
  if (state.reconciling) reason = "Reconciling fresh control state before enabling changes…";
  else if (!allowed) reason = payload.control_forbidden_reason || "Control is unavailable for this device.";
  else if (handoverReason) reason = `${handoverReason} Take over manual control first.`;
  else if (!session) reason = "Start an authorization session to apply changes.";
  else if (!authorized) reason = "Physical authorization missing, expired or not bound to this session.";
  else if (state.busy) reason = progressLabel() || "Command in progress.";
  else {
    const block = definitiveApplyBlock(payload, manual);
    if (block) reason = block;
    else if (pending.error) reason = pending.error;
    else if (!pending.hasChanges) reason = "No changes to apply.";
  }
  sameText(e.applyReason, reason);
  e.applyReason.dataset.blocked = String(Boolean(reason && pending.hasChanges));
  e.applyChanges.disabled = Boolean(manual.ems_guard?.blocked || !pending.hasChanges || Boolean(pending.error) ||
    !canControl);
  e.applyChanges.title = reason || (pending.steps.length
    ? stepText : "Apply pending changes with verified preflight and readback");
  e.applyChanges.textContent = "Apply changes";
  const discardReason = state.busy
    ? "Command in progress."
    : (!pending.hasChanges ? "No pending changes to discard." : "");
  e.discardChanges.disabled = Boolean(discardReason);
  e.discardChanges.title = discardReason ||
    "Discard pending draft edits without sending any command.";
  // Highlight modified parameters without inventing a value or transmitting.
  for (const spec of SCHEDULE_FIELDS) {
    const row = e.scheduleRows?.[spec.key]?.row;
    if (row) row.classList.toggle("is-modified",
      pending.changes.some(item => item.group === "Passive" && item.key === spec.key));
  }
  for (const spec of PEAK_SHAVING_FIELDS) {
    const row = e.peakRows?.[spec.key]?.row;
    if (row) row.classList.toggle("is-modified",
      pending.changes.some(item => item.group === "Peak Shaving" && item.key === spec.key));
  }
  if (e.remoteBlock) e.remoteBlock.classList.toggle("is-modified", pending.remoteChanged);
  if (e.feedInBlock) e.feedInBlock.classList.toggle("is-modified", pending.feedInChanged);
  if (e.remoteOnOffBlock) e.remoteOnOffBlock.classList.toggle("is-modified", pending.remoteOnOffChanged);
  if (e.extendedScheduleBlock) e.extendedScheduleBlock.classList.toggle("is-modified",
    pending.extendedChanged);
  if (e.changeBar) e.changeBar.dataset.hasChanges = String(Boolean(pending.hasChanges));
}

function renderSettings(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const allowed = Boolean(payload.control_allowed);
  const busy = state.busy;
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  const applyBlockReason = definitiveApplyBlock(payload, manual);
  const canControl = Boolean(allowed && session && authorized && !busy &&
    !applyBlockReason);
  const pending = computePendingPlan(payload, manual, session);
  const settingsCapabilityNote = controlCapabilityNote(payload);
  const handoverReason = emsHandoverReason(manual);
  sameText(e.settingsStatus, !allowed
    ? (payload.control_forbidden_reason || "Control restricted for this device.")
    : handoverReason
      ? `Controls locked — ${handoverReason} Take over manual control first.`
    : settingsCapabilityNote && !session
      ? `${settingsCapabilityNote} Actual verified settings remain visible; controls are locked.`
    : !session
      ? "Controls locked — start an authorized session to enable settings."
      : !authorized
        ? "Controls locked — authorization is missing, expired or not bound to this session."
        : busy
          ? "Control request in progress"
          : applyBlockReason
            ? `Apply blocked — ${applyBlockReason}`
            : "Session authorized — edit values, then press Apply. Each Apply runs fresh electrical/protection preflight.");
  const mode = manual.mode_control || {};
  const liveValues = manual.live?.values || {};
  const liveMode = liveValues.energy_management_mode;
  const actualPhysicalMode = mode.actual_physical_mode;
  const displayedActualMode = actualPhysicalMode ?? liveMode;
  const verifiedMode = verifiedActualMode(payload, manual);
  if (verifiedMode !== null && [0, 3, 4].includes(Number(verifiedMode))) {
    state.lastKnownMode = Number(verifiedMode);
  }
  const stableMode = verifiedMode !== null
    ? Number(verifiedMode) : state.lastKnownMode;
  const modeDraft = state.modeDraft !== null ? state.modeDraft : stableMode;
  const selectedMode = modeDraft !== null &&
    [0, 3, 4].includes(Number(modeDraft)) ? Number(modeDraft) : null;
  const peakControlForMode = payload.peak_shaving_control || {};
  const peakModeThresholds = session?.current_verified_values ||
    peakControlForMode.current_verified || peakControlForMode.actual || {};
  const peakModeThresholdsConfigured = [
    "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w",
  ].every(key => {
    const value = Number(peakModeThresholds?.[key]);
    return Number.isInteger(value) && value >= 100 && value <= 65535;
  });
  const peakModeThresholdsRequired = selectedMode === 4 &&
    !peakModeThresholdsConfigured;
  const pendingThresholdEdit = PEAK_SHAVING_FIELDS.some(spec => {
    const draft = state.peakShavingDrafts[spec.key];
    return draft !== null && draft !== undefined;
  });
  const peakThresholdUnavailable = peakModeThresholdsRequired
    ? peakThresholdUnavailableReason(payload) : "";
  const modeApplyReason = peakModeThresholdsRequired && !pendingThresholdEdit &&
    !pending.error
    ? (peakThresholdUnavailable || "Apply threshold settings first.")
    : (pending.error || applyBlockReason);
  const modeChangeLocked = Boolean(handoverReason);
  const modeCompatibility = operatingCompatibility(payload);
  const allowedModes = Array.isArray(modeCompatibility.allowed_operating_modes)
    ? modeCompatibility.allowed_operating_modes.map(Number)
    : [0, 3, 4];
  e.modeSelect.value = selectedMode === null ? "" : String(selectedMode);
  e.modeSelect.disabled = !allowed || state.busy || modeChangeLocked;
  for (const [value, segment] of Object.entries(e.modeSegments || {})) {
    const numeric = Number(value);
    const modeUnsupported = !allowedModes.includes(numeric);
    // Operating mode selection never transmits; keep all offered modes reviewable and
    // explain any apply restriction through the pending action bar instead
    // of hiding modes. A missing transient verification never fabricates
    // Self-use: retain the last known selection until fresh evidence returns.
    segment.disabled = Boolean(!allowed || state.busy || modeChangeLocked ||
      modeUnsupported);
    segment.classList.toggle("is-selected",
      selectedMode !== null && numeric === selectedMode);
    segment.classList.toggle("is-verified", verifiedMode !== null && numeric === Number(verifiedMode));
    segment.classList.toggle("is-pending", verifiedMode !== null &&
      numeric === selectedMode && numeric !== Number(verifiedMode));
    segment.setAttribute("aria-checked", String(
      selectedMode !== null && numeric === selectedMode));
    segment.title = modeUnsupported
      ? `${modeOperatorLabel(numeric)} · Not available for this device`
      : modeChangeLocked
        ? `${modeOperatorLabel(numeric)} · ${handoverReason} Take manual control first.`
        : verifiedMode !== null && numeric === Number(verifiedMode)
          ? `${modeOperatorLabel(numeric)} · current verified mode` +
            (numeric === selectedMode ? "" : " · select to keep or switch selected mode")
          : `${modeOperatorLabel(numeric)} · select operating mode (no write until review and confirm)`;
  }
  e.modeApply.disabled = Boolean(!canControl || Boolean(modeApplyReason));
  e.modeApply.title = modeApplyReason ||
    (canControl ? "Apply selected operating mode" : "Control is unavailable.");
  sameText(e.modeActual, verifiedMode === null
    ? (stableMode !== null
      ? `Operating mode unverified · last ${modeOperatorLabel(stableMode)}`
      : "Operating mode unverified")
    : modeOperatorLabel(verifiedMode));
  e.modeActual.dataset.mode = verifiedMode === null ? "" : String(verifiedMode);
  const pendingMode = state.modeDraft !== null &&
    Number(state.modeDraft) !== Number(verifiedMode);
  state.operatorSelectedMode = selectedMode;
  state.operatorVerifiedMode = verifiedMode === null ? null : Number(verifiedMode);
  state.operatorModePending = pendingMode;
  const modeDescriptions = {
    0: "Self-use (0) — the inverter manages battery charging and grid exchange on its own.",
    3: "Passive (3) — external schedule sets Grid power target, Battery minimum and Maximum battery charging power.",
    4: "Peak Shaving (4) — caps grid import/export using NVM-persistent thresholds; thresholds require verified Self-use configuration (ARI 2026-12-30 mode 3↔4 selection/restore verified with thresholds unchanged; electrical response untested).",
  };
  sameText(e.modeDescription, selectedMode !== null
    ? `${modeDescriptions[selectedMode] || ""} Operating mode selection alone never transmits. ` +
      (pendingMode ? "Selected operating mode is not applied yet; review destination and confirm before applying." : "")
    : "Select an operating mode. Operating mode selection alone never transmits.");
  sameText(e.modeVerified, pendingMode
    ? `Verified: ${modeOperatorLabel(verifiedMode)} · selected ${modeOperatorLabel(state.modeDraft)} · pending Apply changes`
    : `Verified: ${verifiedMode === null ? "unverified" : modeOperatorLabel(verifiedMode)}`);
  e.modeVerified.dataset.pending = String(pendingMode);
  if (e.selfUseBlock) e.selfUseBlock.hidden = selectedMode !== 0;
  if (e.modeNote) {
    sameText(e.modeNote, modeApplyReason || "");
    e.modeNote.hidden = !modeApplyReason;
  }
  if (e.scheduleHint) {
    sameText(e.scheduleHint, "");
    e.scheduleHint.hidden = true;
  }

  // Peak Shaving compact area (reused mode selector; resolved import/export labels).
  const peak = payload.peak_shaving_control || {};
  const peakVisible = selectedMode === 4;
  const peakCapability = capabilityFunction(payload, "peak_shaving_thresholds") || {};
  const peakGatewayOk = (peak.gateway_capability_available ??
    peakCapability.gateway_capability_available) === true;
  const peakWritesAvailable = peak.physical_threshold_writes_available === true;
  if (e.peakShavingBlock) e.peakShavingBlock.hidden = !peakVisible;
  if (peakVisible) {
    const peakSessionSource = session?.current_verified_values ||
      peak.current_verified || peak.actual || {};
    const peakProposedSource = session?.proposed_values || peak.proposed || {};
    const peakFieldList = peak.fields || [];
    let anyInvalid = false;
    for (const spec of PEAK_SHAVING_FIELDS) {
      const row = e.peakRows?.[spec.key];
      if (!row) continue;
      const fieldObj = peakFieldList.find(item => item.key === spec.key) || {};
      const bounds = Array.isArray(fieldObj.bounds) ? fieldObj.bounds
        : (peak.authorized_bounds?.[spec.key] || peak.bounds?.[spec.key] || [100, 65535]);
      const minValue = Number(bounds[0] ?? 100);
      const maxValue = Number(bounds[1] ?? 65535);
      const actual = fieldObj.actual ?? peak.actual?.[spec.key];
      const verified = peakSessionSource?.[spec.key] ?? fieldObj.current_verified;
      const draft = state.peakShavingDrafts[spec.key];
      const proposedSource = draft !== null && draft !== undefined ? draft
        : (peakProposedSource?.[spec.key] ?? fieldObj.proposed ?? verified ?? actual);
      const numericSource = Number(proposedSource);
      const proposed = proposedSource !== null && proposedSource !== undefined &&
        Number.isFinite(numericSource)
        ? Math.min(maxValue, Math.max(minValue, Math.trunc(numericSource)))
        : minValue;
      row.input.min = String(minValue);
      row.input.max = String(maxValue);
      row.input.step = "1";
      const editingDraft = draft !== null && draft !== undefined;
      if (document.activeElement !== row.input || editingDraft) {
        row.input.value = editingDraft ? String(draft) : String(proposed);
      }
      row.input.disabled = !canControl || !peakVisible;
      const rawValue = row.input.value;
      const parsedValue = Number(rawValue);
      const invalid = rawValue === "" || !Number.isInteger(parsedValue) ||
        parsedValue < minValue || parsedValue > maxValue;
      if (invalid) anyInvalid = true;
      row.input.setAttribute("aria-invalid", String(invalid));
      sameText(row.actual,
        actual === null || actual === undefined ? "—" : `${actual} W`);
      row.row.dataset.proposed = rawValue;
      row.row.dataset.verified = verified === null || verified === undefined
        ? "" : String(verified);
    }
    if (e.peakValidation) {
      sameText(e.peakValidation, anyInvalid
        ? "Enter whole numbers from 100 to 65535 W for both Import and Export limits." : "");
      e.peakValidation.hidden = !anyInvalid;
    }
    const restoration = peak.restoration || {};
    const restorationLabel = peakRestorationLabel(restoration);
    if (e.peakWarning) {
      const persistentAccepted = peak.persistent_configuration_accepted === true;
      const decision = peak.persistent_configuration_decision_reference;
      const classification = String(
        peak.restoration_classification || restoration.classification || "");
      const classB = classification.startsWith("B_") ||
        peak.persistent_thresholds_retained_on_restore ||
        restoration.retains_configured_thresholds;
      sameText(e.peakWarning,
        "Persistent configuration (distinct from temporary experimental commands): " +
        "applied thresholds remain stored after restart." +
        (classB
          ? " Accepted classification B: restore returns to the original mode only and retains these thresholds" +
            (decision ? ` (${decision})` : "") + "."
          : classification.startsWith("A_")
            ? " Captured original thresholds are restorable exactly by restoring the original mode first."
            : persistentAccepted && decision
              ? ` Device acceptance configured (${decision}).`
              : " Returning to Self-use does not clear stored thresholds."));
    }
    if (e.peakCurrentMode) {
      sameText(e.peakCurrentMode,
        `Current verified operating mode: ${verifiedMode === null
          ? "unverified" : modeOperatorLabel(verifiedMode)}` +
        `${selectedMode === 4 ? " · selected Peak Shaving (4)" : ""}`);
    }
    if (e.peakTag) {
      sameText(e.peakTag, !peak.software_implemented ? "Not implemented"
        : peakWritesAvailable ? "Persistent · ready for supervised commissioning"
          : "Not commissioned");
      e.peakTag.dataset.status = !peak.software_implemented
        ? "unavailable" : peakWritesAvailable ? "ready" : "unavailable";
    }
    if (e.peakRangeNote) {
      sameText(e.peakRangeNote,
        `Registers: Import limit 0x1130/2 · Export limit 0x1132/2 · atomic write ` +
        `0x1130/4 (high-word-first U32 pair, W; persistent NVM configuration). ` +
        (peak.manufacturer_safe_range_note ||
         `Validated range: ${peak.visible_min_w ?? 100}..` +
         `${peak.visible_max_w ?? 65535} W per threshold.`));
    }
    if (e.peakDirectionNote) {
      sameText(e.peakDirectionNote, peak.direction_sign_note ||
        "Direction reconciled: Import limit 0x1130 is grid import/purchase " +
        "(battery discharge); Export limit 0x1132 is grid export/sell " +
        "(battery charge). Electrical transient timing remains subject to " +
        "supervised verification.");
    }
    if (e.peakCapabilityNote) {
      const decision = peak.persistent_configuration_decision_reference;
      const classification = String(
        peak.restoration_classification || restoration.classification || "");
      const classB = classification.startsWith("B_") ||
        restoration.mode_only_restore ||
        restoration.retains_configured_thresholds;
      sameText(e.peakCapabilityNote,
        `${peak.persistence_note || "Thresholds persist in non-volatile memory; mode restore does not clear thresholds."} ` +
        (classB && peak.persistent_configuration_accepted
          ? `Accepted classification B device decision${decision ? ` (${decision})` : ""}: ` +
            "restoration restores the captured original mode only and intentionally retains configured persistent thresholds; original captured values remain preserved in audit history. "
          : "") +
        `Restoration: ${restorationLabel}. ${restoration.note || ""}`.trim());
    }
    if (e.peakOrderingNote) {
      sameText(e.peakOrderingNote, peak.mode_threshold_ordering_note ||
        "Configure thresholds in verified Self-use (mode 0) before entering Peak Shaving (mode 4); " +
        (restoration.mode_only_restore
          ? "restore the original mode only and retain configured persistent thresholds."
          : "restore original mode before restoring thresholds."));
    }
    let peakReason = "";
    if (!canControl) {
      peakReason = !session ? "Start an authorized session to enable settings."
        : !authorized ? "Authorization is required to enable settings."
          : applyBlockReason || "Control is unavailable.";
    } else if (!peak.software_implemented) {
      peakReason = "Peak Shaving thresholds are not implemented.";
    } else if (!peakWritesAvailable) {
      if (peak.physical_threshold_writes_enabled_by_operator_decision !== true) {
        peakReason = "Writes disabled pending operator approval and an exact restoration procedure.";
      } else if (!peakGatewayOk) {
        peakReason = "Writes unavailable — gateway support is missing.";
      } else {
        peakReason = "Writes unavailable.";
      }
    } else if (verifiedMode === 4) {
      peakReason = selectedMode === 4 ? peakUpdateBlock(payload)
        : "Select Peak Shaving to update its thresholds.";
    } else if (verifiedMode !== 0) {
      peakReason = "Switch to verified Self-use mode before applying thresholds.";
    }
    const updating = verifiedMode === 4;
    sameText(e.peakApply, updating ? "Update thresholds" : "Apply persistent settings");
    const updateHint = "Self-use → save and verify both limits → Peak Shaving";
    e.peakApply.disabled = Boolean(peakReason);
    e.peakApply.title = peakReason || (updating ? updateHint :
      "Apply both thresholds together in verified Self-use mode.");
    if (e.peakStatus) {
      sameText(e.peakStatus, !peak.software_implemented
        ? "Not commissioned — threshold writes are not implemented."
        : peakReason || (updating ? updateHint :
          "Supervised commissioning required — persistent thresholds apply only in verified Self-use mode; " +
          (restoration.mode_only_restore
            ? "restore returns to the original mode and retains them."
            : "restore the original mode before restoring thresholds.")));
      e.peakStatus.dataset.status = peakReason ? "unavailable" : "idle";
    }
    const lastApply = session?.last_apply || {};
    const peakApplyReadback = lastApply?.readback?.register_address === 0x1130
      ? lastApply : null;
    sameText(e.peakReadback, peakApplyReadback
      ? `Latest readback: ${describeReadbackValue(peakApplyReadback.readback.decoded ?? peakApplyReadback.readback.value)} · ` +
        `${peakApplyReadback.readback.match === true ? "verified" : "not verified"}`
      : `Latest readback: ${PEAK_SHAVING_FIELDS.map(spec => {
          const fieldObj = peakFieldList.find(item => item.key === spec.key) || {};
          const verified = peakSessionSource?.[spec.key] ?? fieldObj.current_verified ??
            peak.actual?.[spec.key];
          return `${spec.title} ${verified === null || verified === undefined
            ? "—" : `${verified} W`}`;
        }).join(" · ")}`);
  }

  const passiveSelected = selectedMode === 3;
  const passiveVerified = Number(verifiedMode) === 3;
  e.scheduleBlock.dataset.applicable = String(passiveSelected);
  // Mode-specific settings follow the desired mode. Selecting Passive never
  // transmits; the unified Apply workflow orders mode changes before writes.
  e.scheduleBlock.hidden = !passiveSelected;
  if (e.scheduleBody) e.scheduleBody.hidden = !passiveSelected;
  if (e.gdesGroup) e.gdesGroup.hidden = !passiveSelected;
  if (e.gridBlock) e.gridBlock.dataset.passive = String(passiveSelected);
  const displayValues = scheduleControlValues(payload, manual, session, {clamp: true});
  const rawValues = scheduleControlValues(payload, manual, session);
  const scheduleReadback = scheduleVerifiedReadback(payload, manual, session);
  const verifiedValues = scheduleReadback.values;
  for (const spec of SCHEDULE_FIELDS) {
    const row = e.scheduleRows[spec.key];
    const [min, max] = scheduleProposalBounds(payload, manual, spec.key);
    const parameter = parameterByKey(payload, spec.key);
    const draft = state.scheduleDrafts[spec.key];
    const hasDraft = draft !== null && draft !== undefined;
    const value = displayValues[spec.key];
    const rawValue = rawValues[spec.key];
    const numericValue = parseStrictInteger(rawValue);
    const validNumeric = numericValue !== null;
    const verifiedValue = verifiedValues[spec.key];
    row.slider.min = String(min);
    row.slider.max = String(max);
    row.number.min = String(min);
    row.number.max = String(max);
    row.slider.value = String(validNumeric
      ? Math.min(max, Math.max(min, numericValue))
      : Math.min(max, Math.max(min, verifiedValue ?? min)));
    if (hasDraft) {
      row.number.value = String(draft);
    } else if (document.activeElement !== row.number) {
      row.number.value = String(validNumeric ? numericValue : (value ?? ""));
    }
    row.slider.disabled = !canControl || !passiveSelected;
    row.number.disabled = !canControl || !passiveSelected;
    const disabledTitle = handoverReason
      ? `${handoverReason} Take over manual control first.`
      : !session ? "Start an authorized session to enable settings."
      : !authorized ? "Authorization is required to enable settings."
      : !canControl ? "Control is currently unavailable."
      : "";
    row.number.title = disabledTitle ||
      `Precise ${spec.title} target in W (${min}..${max}, integer)`;
    row.slider.title = disabledTitle || `${spec.title} slider`;
    const invalidNumber = hasDraft && (draft === "" || !validNumeric ||
      numericValue < min || numericValue > max);
    row.number.setAttribute("aria-invalid", String(invalidNumber));
    row.row.classList.toggle("is-modified",
      pending.changes.some(item => item.group === "Passive" && item.key === spec.key));
    sameText(row.actual, `Measured ${formatNumber(parameter.actual_physical_value, "W")}`);
    sameText(row.proposed, `Desired ${!hasDraft || draft === "" ? "—" :
      (validNumeric ? `${numericValue} W` : "—")}`);
    sameText(row.verified,
      `Verified ${verifiedValue === null || verifiedValue === undefined ? "—" : `${verifiedValue} W`}`);
    const verifiedEvidence = scheduleReadback.evidence?.[spec.key];
    row.verified.title = verifiedEvidence
      ? `Fresh FC03 readback · ${formatTimestamp(verifiedEvidence.observed_at)} · ` +
        `${verifiedEvidence.source} · raw [${verifiedEvidence.raw_words.join(", ")}]`
      : (verifiedValue === null || verifiedValue === undefined
        ? "No fresh verified readback available; desired values are not substituted."
        : "Session-verified readback");
    row.row.dataset.proposed = hasDraft && draft === "" ? "" : String(rawValue);
    row.row.dataset.verified = verifiedValue === null ? "" : String(verifiedValue);
  }
  const scheduleReason = !passiveVerified
    ? "Apply changes will switch to Passive first."
    : scheduleApplyReason(payload, manual, session, rawValues);
  e.bupApply.disabled = Boolean(scheduleReason || !canControl);
  e.bupApply.title = scheduleReason ||
    "Apply Grid power target, Battery minimum and Maximum battery charging power together in one atomic six-word FC16 0x1187/6 block";
  sameText(e.bupModeHint, passiveSelected ? scheduleReason : "");
  e.bupModeHint.dataset.required = String(Boolean(passiveSelected && scheduleReason));
  const lastApply = session?.last_apply || {};
  if (lastApply.readback) {
    const readbackValue = lastApply.readback.decoded ?? lastApply.readback.value;
    sameText(e.bupReadback,
      `Last readback: ${describeReadbackValue(readbackValue)} · ` +
      `${lastApply.readback.match === true ? "verified" : "not verified"}`);
    e.bupReadback.title = `Observed ${formatTimestamp(lastApply.readback.observed_at)}`;
  } else {
    sameText(e.bupReadback, "Verified: " + SCHEDULE_FIELDS.map(spec => {
      const rb = parameterByKey(payload, spec.key).latest_verified_readback || {};
      return `${spec.title} ${formatNumber(rb.value, "W")}`;
    }).join(" · "));
    e.bupReadback.title = "";
  }

  // Extended ten-word Passive scheduling block (separate explicit scope).
  const extendedControl = manual?.extended_schedule_control || {};
  const extendedAvailable = Boolean(extendedControl.available);
  const extendedBounds = extendedControl.authorized_bounds || extendedControl.bounds || {};
  const extendedVerifiedSource = session?.current_verified_values ||
    extendedControl.current_verified || {};
  const extendedVisible = Boolean(passiveSelected && extendedAvailable);
  if (e.extendedScheduleBlock) e.extendedScheduleBlock.hidden = !extendedVisible;
  let extendedReason = "";
  if (passiveSelected && extendedAvailable) {
    extendedReason = scheduleApplyReason(payload, manual, session,
      scheduleControlValues(payload, manual, session, {clamp: true}),
      {requireVerifiedPassive: false});
    if (!extendedReason) {
      for (const spec of EXTENDED_SCHEDULE_FIELDS) {
        const bounds = Array.isArray(extendedBounds[spec.key])
          ? extendedBounds[spec.key] : [-500, 500];
        const value = state.extendedDrafts[spec.key] !== null
          ? state.extendedDrafts[spec.key]
          : Number(extendedVerifiedSource?.[spec.key] ?? 0);
        if (!Number.isInteger(value) || value < Number(bounds[0]) ||
            value > Number(bounds[1])) {
          extendedReason = `${spec.title} must be an integer within ` +
            `${bounds[0]}..${bounds[1]} W.`;
          break;
        }
      }
    }
  }
  if (e.extendedRows) {
    for (const spec of EXTENDED_SCHEDULE_FIELDS) {
      const row = e.extendedRows[spec.key];
      if (!row) continue;
      const bounds = Array.isArray(extendedBounds[spec.key])
        ? extendedBounds[spec.key] : [-500, 500];
      const verified = extendedVerifiedSource?.[spec.key] ??
        parameterByKey(payload, spec.key).actual_physical_value;
      const rawDraft = state.extendedDrafts[spec.key];
      const hasDraft = rawDraft !== null && rawDraft !== undefined;
      const value = hasDraft ? rawDraft : Number(verified ?? 0);
      row.number.min = String(bounds[0]);
      row.number.max = String(bounds[1]);
      row.number.step = "1";
      if (document.activeElement !== row.number || hasDraft) {
        row.number.value = hasDraft && rawDraft === "" ? "" :
          String(Number.isFinite(Number(value)) ? value : 0);
      }
      const actual = parameterByKey(payload, spec.key).actual_physical_value;
      sameText(row.actual,
        `Measured ${actual === null || actual === undefined ? "—" : `${actual} W`}`);
      sameText(row.verified,
        `Verified ${verified === null || verified === undefined ? "—" : `${verified} W`}`);
      row.number.disabled = Boolean(!canControl || !passiveSelected || !extendedAvailable);
    }
  }
  if (e.extendedApply) {
    e.extendedApply.disabled = Boolean(extendedReason || !canControl ||
      !passiveSelected || !extendedAvailable);
    e.extendedApply.title = extendedReason ||
      (extendedAvailable ? "Apply the exact ten-word extended 0x1187/10 block" :
        "No ten-word extended scheduling scope in active authorization");
  }
  if (e.extendedReadback) {
    const extApply = (session?.last_apply?.readback?.register_width === 10)
      ? session.last_apply : null;
    sameText(e.extendedReadback, extApply
      ? `Latest 10-word readback: ${describeReadbackValue(extApply.readback.decoded ?? extApply.readback.value)} · ` +
        `${extApply.readback.match === true ? "verified" : "not verified"}`
      : extendedAvailable
        ? "Ten-word scope active · exact 0x1187/10 restoration"
        : "Ten-word scope not authorized");
  }

  // AC power regulation: one explicit target function per reviewed 0x1105/5 block.
  const remote = payload.remote_power_control || {};
  const remoteAuthReady = Boolean(
    auth.purpose !== "restore_only" && auth.granted &&
    payload.physical_write_authorized &&
    auth.session_authorization_bound !== false && remote.authorization_bounds);
  const remoteComplete = Boolean(remote.physical_readback_complete);
  const flags = remoteRawValue(payload, "power_control_flags");
  const qRaw = remoteRawValue(payload, "reactive_power_setpoint_raw");
  const qValue = remoteEngineeringValue(payload, "reactive_power_setpoint_raw");
  const pfValue = remoteEngineeringValue(payload, "power_factor_setpoint_raw");
  const exportValue = remoteEngineeringValue(payload, "active_export_limit_raw");
  const importValue = remoteEngineeringValue(payload, "active_import_limit_raw");
  const normalRemoteModes = REMOTE_MODE_FUNCTIONS
    .filter(([, functionId]) =>
      functionOperatingStatus(payload, functionId) === "applicable")
    .map(([mode]) => mode);
  const normalRemoteAvailable = normalRemoteModes.length > 0;
  if (e.remoteBlock) e.remoteBlock.hidden = !normalRemoteAvailable;
  syncSelectOptions(e.remoteModeSelect,
    normalRemoteModes.map(mode => ({value: mode, label: remoteModeTitle(mode)})));
  if (normalRemoteModes.length &&
      !normalRemoteModes.includes(validRemoteMode(state.remoteDraftMode))) {
    state.remoteDraftMode = normalRemoteModes[0];
  }
  const remoteMode = normalRemoteModes.includes(validRemoteMode(state.remoteDraftMode))
    ? validRemoteMode(state.remoteDraftMode)
    : (normalRemoteModes[0] || validRemoteMode(state.remoteDraftMode));
  if (e.remoteModeSelect && document.activeElement !== e.remoteModeSelect) {
    e.remoteModeSelect.value = remoteMode;
  }
  const spec = remoteModeSpec(payload, remoteMode);
  if (e.remoteDescription) sameText(e.remoteDescription, spec.description || "");
  if (e.remoteModeSelect) e.remoteModeSelect.title = spec.tooltip || "";
  if (e.remoteValue) e.remoteValue.title = spec.tooltip || "";
  const targetValue = remoteEngineeringValue(payload, spec.key);
  const hasRemoteDraft = state.remoteDraftValue !== null &&
    state.remoteDraftValue !== undefined;
  const qDraft = hasRemoteDraft
    ? (state.remoteDraftValue === "" ? null : parseStrictNumber(state.remoteDraftValue))
    : (document.activeElement === e.remoteValue
      ? parseStrictNumber(e.remoteValue.value) : targetValue);
  const anchor = targetValue !== null && targetValue !== undefined && Number.isFinite(Number(targetValue))
    ? Number(targetValue) : 0;
  const fineHalfWindow = Number((spec.step * 50).toFixed(6));
  let fineMin = Math.max(spec.min, Number((anchor - fineHalfWindow).toFixed(6)));
  let fineMax = Math.min(spec.max, Number((anchor + fineHalfWindow).toFixed(6)));
  if (fineMax - fineMin < spec.step) { fineMin = spec.min; fineMax = spec.max; }
  e.remoteSlider.min = String(fineMin);
  e.remoteSlider.max = String(fineMax);
  e.remoteSlider.step = String(spec.step);
  e.remoteValue.min = String(spec.min);
  e.remoteValue.max = String(spec.max);
  e.remoteValue.step = String(spec.step);
  e.remoteValue.setAttribute("aria-label",
    `${spec.title} in ${spec.unit}, ${spec.step} ${spec.unit} steps`);
  if (!hasRemoteDraft && document.activeElement !== e.remoteValue &&
      document.activeElement !== e.remoteSlider) {
    e.remoteValue.value = targetValue === null ? "" :
      String(Number(Number(targetValue).toFixed(spec.digits)));
    e.remoteSlider.value = String(Math.min(fineMax, Math.max(fineMin, targetValue ?? anchor)));
  } else if (hasRemoteDraft && state.remoteDraftValue === "" &&
      document.activeElement !== e.remoteValue) {
    e.remoteValue.value = "";
  } else if (qDraft !== null && Number.isFinite(Number(qDraft))) {
    e.remoteSlider.value = String(Math.min(fineMax, Math.max(fineMin, Number(qDraft))));
  }
  e.remoteValue.setAttribute("aria-invalid", String(hasRemoteDraft &&
    (state.remoteDraftValue === "" || qDraft === null)));
  const remoteReason = !normalRemoteAvailable
    ? "Not available in the current operating mode"
    : !allowed ? (payload.control_forbidden_reason || "Control forbidden")
    : !(payload.control_capabilities?.write_path?.available ?? true)
      ? controlCapabilityNote(payload)
    : !session ? "Session required"
    : applyBlockReason ? applyBlockReason
    : !remoteAuthReady ? "Authorization required"
    : !remoteComplete ? "Readback incomplete"
    : busy ? "Command in progress"
    : "";
  const remoteDisabled = Boolean(remoteDisabledCheck(
    payload, session, auth, allowed, canControl) || !normalRemoteAvailable);
  if (e.remoteModeSelect) e.remoteModeSelect.disabled = remoteDisabled;
  e.remoteSlider.disabled = remoteDisabled;
  e.remoteValue.disabled = remoteDisabled;
  if (e.remoteMinus) e.remoteMinus.disabled = remoteDisabled;
  if (e.remotePlus) e.remotePlus.disabled = remoteDisabled;
  e.remoteApply.disabled = Boolean(remoteReason || remoteDisabled);
  e.remoteApply.title = remoteReason || spec.tooltip || "";
  e.remoteApply.textContent = spec.applyLabel;
  sameText(e.remoteUnit, spec.unit);
  const flagValue = Number(flags ?? 0);
  const reactiveActive = Boolean(flagValue & 2);
  const pfModeActive = Boolean(flagValue & 4);
  const activeLimitsEnabled = Boolean(flagValue & 1);
  sameText(e.remoteState,
    `Active regulation: ${reactiveActive
      ? (pfModeActive
        ? "PF mode (Q/PF mutually exclusive; Q target inactive)"
        : "Q mode (Q/PF mutually exclusive; PF target inactive)")
      : "none (reactive control disabled)"}` +
    ` · Active limits: ${activeLimitsEnabled
      ? `enabled (out ${exportValue ?? "—"} % / in ${importValue ?? "—"} %)`
      : "inactive"}` +
    ` · ${modeOperatorLabel(displayedActualMode)}`);
  sameText(e.fineLabel,
    `Fine adjustment around verified ${Number(anchor.toFixed(spec.digits))} ${spec.unit} ` +
    `(${Number(fineMin.toFixed(spec.digits))}…${Number(fineMax.toFixed(spec.digits))} ${spec.unit})`);
  e.fineLabel.title = `Authorized ${spec.min}…${spec.max} ${spec.unit} · ${spec.step} ${spec.unit} steps`;

  renderKpiValue(e.remoteProposed, `Desired ${spec.kpiLabel}`,
    qDraft !== null && Number.isFinite(Number(qDraft))
      ? `${Number(Number(qDraft).toFixed(spec.digits))} ${spec.unit}` : "—",
    `requested target · ${state.remoteDraftValue === null ? "matches verified" : "edited"}` +
    ` · ${spec.step} ${spec.unit} steps`);
  renderKpiValue(e.remoteVerified, `Verified ${spec.kpiLabel}`,
    formatRemoteTargetValue(spec, targetValue),
    `verified command target · command ${spec.unit} sign · readback verified`);
  if (remoteMode === "reactive_q" || remoteMode === "power_factor") {
    const measuredQ = manual.live?.values?.inverter_reactive_power_total_var;
    const qBaseline = baselineForField("inverter_reactive_power_total");
    const baselineQText = qBaseline.baseline === null
      ? "Baseline Q: — · Δ from baseline: —"
      : `Baseline Q: ${formatNumber(qBaseline.baseline, "var")} · Δ from baseline: ` +
        `${qBaseline.difference === null ? "—" : formatSigned(qBaseline.difference, "var")}`;
    const measuredQText = measuredQ === null || measuredQ === undefined ? "—" :
      formatSigned(measuredQ, "var");
    renderKpiValue(e.remoteActual, "Measured inverter Q total (reported sign)",
      measuredQText,
      `actual electrical measurement · ${baselineQText}`,
      electricalPresentation("inverter_reactive_power_total", measuredQ, null, {
        valueText: measuredQText, unit: "var",
      }));
    e.remoteActual.append(el("span", {className: "sr-only"},
      "Command % sign separate from reported sign · power base not established"));
  } else {
    const measuredP = manual.live?.values?.inverter_active_power_total_w;
    const pBaseline = baselineForField("inverter_active_power_total");
    const baselinePText = pBaseline.baseline === null
      ? "Baseline P: — · Δ from baseline: —"
      : `Baseline P: ${formatNumber(pBaseline.baseline, "W")} · Δ from baseline: ` +
        `${pBaseline.difference === null ? "—" : formatSigned(pBaseline.difference, "W")}`;
    const measuredPText = measuredP === null || measuredP === undefined ? "—" :
      formatSigned(measuredP, "W");
    renderKpiValue(e.remoteActual, "Measured inverter P total (reported sign)",
      measuredPText,
      `actual electrical measurement · ${baselinePText}`,
      electricalPresentation("inverter_active_power_total", measuredP, null, {
        valueText: measuredPText, unit: "W",
      }));
    e.remoteActual.append(el("span", {className: "sr-only"},
      "Aggregate percentage limit · not a PCC watt target or battery charge command"));
  }
  const proposedRaw = Number.isFinite(Number(qDraft))
    ? Math.round(Number(qDraft) / spec.scale) : null;
  sameText(e.remoteNote, remoteReason);
  e.remoteNote.hidden = !remoteReason;
  e.remoteNote.title = "";
  if (e.remoteTechnicalBody) {
    const exportRaw = remoteRawValue(payload, "active_export_limit_raw");
    const importRaw = remoteRawValue(payload, "active_import_limit_raw");
    const pfRaw = remoteRawValue(payload, "power_factor_setpoint_raw");
    e.remoteTechnicalBody.textContent = [
      "Register block: 0x1105–0x1109 (five-word FC16 command / FC03 readback)",
      `Flags: ${flags === null ? "—" : `${formatRemoteRaw(flags)} (${flags})`}` +
        ` · active limits ${(Number(flags) & 1) ? "enabled" : "inactive"}` +
        ` · reactive ${(Number(flags) & 2) ? "enabled" : "inactive"}` +
        `${(Number(flags) & 4) ? " · PF mode" : " · Q mode"}`,
      `Raw readback: flags ${flags ?? "—"} · export ${exportRaw ?? "—"} · ` +
        `import ${importRaw ?? "—"} · Q ${qRaw ?? "—"} · PF ${pfRaw ?? "—"}`,
      `Raw proposed ${spec.short}: ${proposedRaw ?? "—"} · PF ${pfValue ?? "—"} p.u. · ` +
        `export ${exportValue ?? "—"} % · import ${importValue ?? "—"} %`,
    ].join("\n");
  }
  if (e.preparedInputs) {
    sameText(e.preparedInputs["control-pf"], pfValue === null ? "—" : pfValue.toFixed(2));
    sameText(e.preparedInputs["control-import"], importValue === null ? "—" : String(importValue));
    sameText(e.preparedInputs["control-export"], exportValue === null ? "—" : String(exportValue));
  }
  // Feed-in limitation — software implementation, deployed gateway rule,
  // operating-mode applicability, physical commissioning and active
  // authorization are separate capability dimensions.
  const feedIn = payload.feed_in_limit_control || {};
  const feedInCapability = capabilityFunction(payload, "feed_in_limit") || {};
  const feedScope = (payload.physical_command?.authorization?.allowed_commands || [])
    .some(scope => scope.kind === "feed_in_limit");
  const feedInStatus = functionOperatingStatus(payload, "feed_in_limit");
  const feedInModeBlocked = ["applicability_not_verified", "not_applicable",
    "unsupported"].includes(feedInStatus);
  const feedInImplemented = feedIn.software_implemented ??
    feedInCapability.software_implemented ?? true;
  const feedInQualification = feedIn.operating_mode_qualification ||
    feedInCapability.operating_mode_qualification || null;
  const feedInExperimental = Boolean(
    feedInQualification && feedInQualification.experimental === true);
  const feedInQualificationNote = feedInQualification?.note || "";
  const feedInGatewayOk = (feedIn.gateway_capability_available ??
    feedInCapability.gateway_capability_available) === true;
  const feedInGatewayReason = feedIn.gateway_capability_reason ||
    feedInCapability.gateway_capability_reason ||
    feedInCapability.gateway_capability_status || "gateway command rule missing";
  const feedInAuthorized = Boolean(feedIn.available || feedScope);
  const feedInSupported = feedInStatus !== "unsupported" &&
    !["applicability_not_verified", "not_applicable"].includes(feedInStatus);
  const feedInVisible = Boolean(feedInImplemented && feedInSupported);
  if (e.feedInBlock) e.feedInBlock.hidden = !feedInVisible;
  if (e.gridBlock) e.gridBlock.hidden = !feedInVisible;
  if (e.feedInTag) {
    const tagText = !feedInGatewayOk ? "Gateway support unavailable"
      : feedInStatus === "applicable"
        ? (feedInExperimental
          ? "Commissioned (experimental Passive) · readback verified; effect unverified"
          : `Commissioned · ${modeOperatorLabel(verifiedMode)}`)
        : functionOperatingLabel(feedInStatus);
    sameText(e.feedInTag, tagText);
    e.feedInTag.dataset.status = feedInGatewayOk
      ? (feedInExperimental ? "applicable_experimental" : feedInStatus)
      : "gateway_unavailable";
  }
  if (feedInVisible) {
    const feedCurrent = session?.current_verified_values ||
      feedIn.current_verified || feedIn.actual || {};
    const powerBounds = feedIn.authorized_bounds?.feed_in_power_limit_w ||
      feedIn.bounds?.feed_in_power_limit_w || [0, 500];
    const modeValue = state.feedInDraftMode !== null
      ? state.feedInDraftMode
      : Number(feedCurrent.feed_in_limitation_mode ?? 0);
    const powerValue = state.feedInDraftPower !== null
      ? state.feedInDraftPower
      : Number(feedCurrent.feed_in_power_limit_w ?? 0);
    if (document.activeElement !== e.feedInMode) {
      e.feedInMode.value = String([0, 1].includes(Number(modeValue)) ? Number(modeValue) : 0);
    }
    if (document.activeElement !== e.feedInPower && state.feedInDraftPower === null) {
      e.feedInPower.value = String(Number.isFinite(powerValue) ? powerValue : 0);
    } else if (document.activeElement !== e.feedInPower &&
        state.feedInDraftPower === "") {
      e.feedInPower.value = "";
    }
    e.feedInPower.min = String(Number(powerBounds[0]));
    e.feedInPower.max = String(Number(powerBounds[1]));
    e.feedInPower.step = "100";
    e.feedInPower.setAttribute("aria-invalid", String(state.feedInDraftPower === "" ||
      (state.feedInDraftPower !== null && state.feedInDraftPower !== undefined &&
       !Number.isFinite(Number(state.feedInDraftPower)))));
    const feedDisabled = Boolean(!canControl || !session || !feedInAuthorized ||
      !feedInGatewayOk || feedInModeBlocked);
    e.feedInMode.disabled = feedDisabled;
    e.feedInPower.disabled = feedDisabled;
    e.feedInApply.disabled = feedDisabled;
    let reason = !feedInImplemented
      ? "Not implemented."
      : !feedInGatewayOk
        ? `Gateway support unavailable (${String(feedInGatewayReason).replaceAll("_", " ")}).`
        : feedInStatus === "applicability_not_verified"
          ? `Not verified in operating mode ${modeOperatorLabel(verifiedMode)}.`
          : feedInStatus === "not_applicable"
            ? `Not applicable in operating mode ${modeOperatorLabel(verifiedMode)}.`
            : feedInStatus === "unsupported"
              ? "Unsupported by this device or firmware."
              : !feedInAuthorized ? "Authorization required"
                : !session ? "Session required"
                  : applyBlockReason ? applyBlockReason
                    : !canControl ? "Authorization required"
                      : "";
    if (!reason && feedInExperimental) {
      reason = "Experimental Passive control: command/readback/restore verified for this exact ARI identity, but electrical effectiveness is unverified — not proven curtailment.";
    } else if (feedInExperimental && feedInQualificationNote &&
        !reason.includes("Experimental")) {
      reason = `${reason} ${feedInQualificationNote}`;
    }
    sameText(e.feedInNote, reason);
    e.feedInNote.hidden = !reason;
    e.feedInApply.title = reason ||
      "Apply Grid (PCC) feed-in limitation as one 0x1023/2 block";
  }
  renderCommissioning(payload, manual, session);
  renderPendingChanges(payload, manual, session, pending);
}

function renderLiveValues(manual, payload = null) {
  const values = manual.live?.values || {};
  const normalized = manual.live?.normalized || {};
  const electricalLive = {
    battery_power_w: "battery_power_w",
    pcc_total_w: "pcc_active_power_total_w",
    inverter_active_power_total_w: "inverter_active_power_total_w",
    pv_power_w: "pv_power_w",
  };
  for (const [key, , unit] of LIVE_FIELDS) {
    const node = state.liveNodes.get(key);
    if (!node) continue;
    const value = values[key];
    const numeric = value !== null && value !== undefined && Number.isFinite(Number(value));
    const text = numeric ? formatNumber(Number(value), unit) : "—";
    sameText(node, text);
    node.classList.toggle("unavailable", !numeric);
    const sourceName = electricalLive[key];
    if (sourceName) {
      const measurement = normalized[key] || normalized[sourceName] || null;
      const presentation = electricalPresentation(
        key, numeric ? Number(value) : null, measurement,
        {valueText: text, unit: "W"});
      applyElectricalValue(node, presentation, {dataset: true});
      node.title = [
        measurement?.quality ? `Quality: ${measurement.quality}` : "Quality: unavailable",
        measurement?.semantic_status ? `Semantics: ${measurement.semantic_status}` : null,
        measurement?.observed_at ? `Observed: ${formatTimestamp(measurement.observed_at)}` : null,
        presentation.direction?.accessibleLabel || null,
      ].filter(Boolean).join(" · ");
    }
  }
  const energy = manual.integrated_energy || {};
  const energyText = (item) => {
    if (!item) return "—";
    const wh = item.energy_wh || {};
    const fmt = value => formatWh(value);
    return `${item.duration_s || 0}s / ${item.sample_count || 0} samples · battery charge ${fmt(wh.battery_charge_power_w)} · ` +
      `DC input ${fmt(wh.pv_power_w)} · grid import ${fmt(wh.grid_import_power_w)} · export ${fmt(wh.grid_export_power_w)} · ` +
      `inverter ${fmt(wh.inverter_ac_power_w)} · load ${fmt(wh.load_power_w)}`;
  };
  sameText(state.elements.energyOne, `Session integrated energy: ${energyText(energy.session)}`);
  sameText(state.elements.energyTwo, `Current setting integrated energy: ${energyText(energy.current_setting)}`);
  const remote = payload?.remote_power_control || {};
  const qRaw = remoteRawValue(payload, "reactive_power_setpoint_raw");
  const qVerified = remoteEngineeringValue(payload, "reactive_power_setpoint_raw");
  const flags = remoteRawValue(payload, "power_control_flags");
  const qRequested = state.remoteDraftMode === "reactive_q" && state.remoteDraftValue !== null
    ? state.remoteDraftValue : qVerified;
  sameText(state.elements.reactiveObservation,
    `Q target requested ${qRequested ?? "—"} % · verified ${qVerified ?? "—"} % ` +
    `(raw ${qRaw ?? "—"}) · flags ${formatRemoteRaw(flags)} · ` +
    "direct per-phase Q/PCC direct Q registers are mask-unsupported (—); |Q|est are unsigned estimates");
}

function appendSample(payload, manual) {
  const live = manual.live || {};
  const key = live.cycle_id || live.timestamp;
  if (!key || key === state.lastSampleKey) return;
  const parsed = Date.parse(live.timestamp || "");
  const at = Number.isFinite(parsed) ? parsed : Date.now();
  if (state.samples.length && at <= state.samples[state.samples.length - 1].at) return;
  const values = live.values || {};
  state.samples.push({at, values: {...values}});
  state.lastSampleKey = key;
  if (state.samples.length > MAX_SAMPLES) state.samples.splice(0, state.samples.length - MAX_SAMPLES);
}

function drawChart(svg, specs, samples, events = []) {
  const series = specs.map(([key, label, cls]) => ({
    key, label, cls,
    points: samples.map(sample => ({
      time: sample.at,
      value: sample.values?.[key],
    })),
  }));
  renderTimeSeriesChart(svg, {
    series,
    events,
    unit: "W",
    gapSeconds: 6,
    emptyMessage: "Waiting for live electrical samples…",
  });
}

function verifiedChangeEvents(payload) {
  return (payload?.recent_events || []).filter(event => {
    if (event?.event_type !== "physical_command_completed") return false;
    const detail = event.payload || {};
    if (event.physical_transmission !== true && detail.physical_transmission !== true) return false;
    const readback = detail.readback || {};
    if (readback.match !== true) return false;
    const changes = detail.parameter_changes || {};
    return Object.keys(changes).length > 0;
  }).map(event => {
    const detail = event.payload || {};
    const changes = detail.parameter_changes || {};
    const parts = Object.entries(changes).map(([key, change]) =>
      `${key} ${change?.from ?? "—"} → ${change?.to ?? "—"}`);
    return {
      at: Date.parse(event.created_at),
      eventId: event.event_id || "",
      eventType: event.event_type,
      label: event.label || event.display_label || detail.change_label || event.event_type,
      summary: parts.join(", "),
      parameterChange: true,
    };
  }).filter(event => Number.isFinite(event.at));
}

function renderCharts(payload) {
  const e = state.elements;
  const events = verifiedChangeEvents(payload);
  const signature = `${state.lastSampleKey || ""}:${events.map(event => event.eventId).join(",")}`;
  if (state.chartSignature === signature) return;
  state.chartSignature = signature;
  drawChart(e.powerPlot, POWER_SERIES, state.samples, events);
  drawChart(e.phasePlot, PHASE_SERIES, state.samples, events);
}

function formatTimingSeconds(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${Number(value).toFixed(3)} s`;
}

function formatCommandTiming(timing) {
  if (!timing || typeof timing !== "object") return ["No timing data."];
  const lines = [];
  const commandLabel = `${timing.action || "command"} ${timing.register_hex || ""} ${timing.command_type || ""}`.trim();
  lines.push(`Command: ${commandLabel} · total ${formatTimingSeconds(timing.total_s)}`);
  lines.push(`Review: ${formatTimingSeconds(timing.review_s)} · request preparation: ${formatTimingSeconds(timing.request_preparation_s)} · preflight total: ${formatTimingSeconds(timing.preflight_s)}`);
  const waits = timing.preflight_waits || [];
  if (!waits.length) {
    lines.push("Preflight waits: none recorded.");
  } else {
    for (const wait of waits) {
      const blockers = (wait.blocker_codes || []).join(", ") || "(none)";
      lines.push(`  Preflight wait #${wait.attempt ?? "?"} (${wait.check || "preflight"}): ` +
        `evidence=${wait.evidence_source || "acquisition"} · requested=${Boolean(wait.acquisition_requested)} · ` +
        `waited ${formatTimingSeconds(wait.waited_s)} · evaluation ${formatTimingSeconds(wait.preflight_evaluation_s)} ` +
        `(frame ${formatTimingSeconds(wait.preflight_frame_s)}, evidence ${formatTimingSeconds(wait.preflight_evidence_s)}, ` +
        `validation ${formatTimingSeconds(wait.preflight_validation_s)}) · ` +
        `ready=${wait.ready} · blockers=${blockers} · ` +
        `diagnostics=${JSON.stringify(wait.requested_diagnostics || [])} · ` +
        `blocks=${JSON.stringify(wait.requested_diagnostic_blocks || {})} · ` +
        `optional=${JSON.stringify(wait.requested_optional || [])}`);
      for (const item of wait.freshness_blockers || []) {
        lines.push(`    ${item.measurement || "?"}: source ${item.source || "unknown"} · ` +
          `observed ${item.observed_at || "—"} · age(ref) ${formatTimingSeconds(item.age_at_frame_reference_s)} · ` +
          `control limit ${formatTimingSeconds(item.control_max_age_s)} · ` +
          `${item.quality || "?"}/${item.classification || "?"}`);
      }
      const observations = Object.values(wait.diagnostic_observations || {});
      if (observations.length) {
        lines.push(`    Diagnostic observations: ` + observations.map(item =>
          `${item.plan}/${item.block}=${item.outcome}${item.latency_ms != null ? ` ${Number(item.latency_ms).toFixed(1)} ms` : ""}`).join(" · "));
      }
    }
  }
  lines.push(`Pre-write readback: ${formatTimingSeconds(timing.pre_write_readback_s)} · ` +
    `gate pause: ${formatTimingSeconds(timing.gate_pause_s)} · ` +
    `Write (FC16 + immediate gateway FC03 readback): ${formatTimingSeconds(timing.write_s)} · ` +
    `Readback verification: ${formatTimingSeconds(timing.readback_s)}`);
  lines.push(`Post-write refresh: request ${formatTimingSeconds(timing.post_write_refresh_s)} ` +
    `(asynchronous; requested=${timing.post_write_refresh_requested}, pending=${timing.post_write_refresh_pending}) · ` +
    `post-write cycle wait: ${formatTimingSeconds(timing.post_write_cycle_wait_s)}`);
  if (timing.gateway_timing) {
    lines.push(`Gateway reported timing: ${JSON.stringify(timing.gateway_timing)}`);
    const gateway = timing.gateway_timing;
    if (gateway.write_transmission_ack_ms !== undefined ||
        gateway.readback_verified_ms !== undefined) {
      lines.push(`Gateway write acknowledgement: ${formatTimingSeconds(
        (gateway.write_transmission_ack_ms ?? 0) / 1000)} · ` +
        `verified register readback: ${formatTimingSeconds(
          (gateway.readback_verified_ms ?? 0) / 1000)}`);
    }
  }
  if (timing.readback_timing_note) lines.push(`Timing note: ${timing.readback_timing_note}`);
  return lines;
}

function renderAdvanced(payload, manual, session) {
  const e = state.elements;
  const lines = [];
  lines.push(`Device: ${payload.device_id} · ${payload.device_name} · firmware ${payload.firmware || "—"} · protocol ${payload.protocol_version || "—"}`);
  lines.push(`Control allowed: ${payload.control_allowed}${payload.control_forbidden_reason ? " · " + payload.control_forbidden_reason : ""}`);
  lines.push(`Control capabilities: ${JSON.stringify(payload.control_capabilities || payload.capabilities || {})}`);
  if (session) {
    lines.push(`Session: ${session.session_id} · audit ${session.audit_session_id || "—"} · ${session.status}`);
    lines.push(`Operator: ${session.operator} · experiment: ${session.experiment_id}`);
    lines.push(`Started: ${session.started_at} · baseline: ${session.baseline?.captured_at || session.baseline?.timestamp || "—"}`);
    lines.push(`Snapshot complete: ${session.snapshot_complete} · integrity sha256: ${session.snapshot_integrity_sha256 || "—"}`);
    lines.push(`Original values: ${JSON.stringify(session.original_values)}`);
    lines.push(`Current verified values: ${JSON.stringify(session.current_verified_values)}`);
    lines.push(`Proposed values: ${JSON.stringify(session.proposed_values)}`);
    lines.push(`Ownership: ${JSON.stringify(session.ownership)}`);
    lines.push(`Physical execution: ${JSON.stringify(session.physical_execution)}`);
    lines.push(`Authorization: ${JSON.stringify(session.authorization)}`);
  } else {
    lines.push("No active session. Authorize and start a bounded session to capture the immutable original snapshot.");
  }
  lines.push("", `Authorization status: ${JSON.stringify(manual.authorization || {})}`);
  lines.push(`Authorization setup: ${JSON.stringify(manual.authorization_setup || {})}`);
  lines.push(`Continuous acquisition: ${JSON.stringify(manual.continuous_acquisition || {})}`);
  sameText(e.sessionPre, lines.join("\n"));

  const diagnosticLines = [
    `Overall readiness: ${payload.readiness?.overall_status || "—"}`,
    `Readiness reasons: ${JSON.stringify(payload.readiness?.readiness_reasons || [])}`,
    `Physical control locked: ${payload.readiness?.physical_control_locked}`,
    `Physical write authorized: ${payload.readiness?.physical_write_authorized}`,
    `Blockers: ${JSON.stringify(payload.readiness?.blockers || [])}`,
    "",
  ];
  for (const category of payload.command_readiness || []) {
    diagnosticLines.push(`${category.label} [${category.category}] · status=${category.status} · physical_executable=${category.physical_executable}`);
    diagnosticLines.push(`  registers: ${(category.registers || []).join("; ")}`);
    diagnosticLines.push(`  applicable blockers: ${(category.applicable_blocker_codes || []).join(", ") || "(none)"}`);
    for (const item of category.conditional_blockers || []) diagnosticLines.push(`  conditional: ${item.code} — ${item.when}`);
    for (const item of category.missing_evidence || []) diagnosticLines.push(`  missing evidence: ${item}`);
    if (category.notes) diagnosticLines.push(`  note: ${category.notes}`);
  }
  sameText(e.readinessPre, diagnosticLines.join("\n"));
  const restrictionLines = ["Exact unresolved restrictions:"];
  for (const item of payload.restrictions || []) {
    const label = (payload.categories || []).find(cat => cat.key === item.category)?.label || item.category;
    restrictionLines.push(`[${label}] ${item.code}: ${item.detail}`);
  }
  if (restrictionLines.length === 1) restrictionLines.push("(none reported)");
  sameText(e.restrictionsPre, restrictionLines.join("\n"));

  const reviewLines = [];
  if (session) {
    if (session.last_review) {
      const review = session.last_review;
      reviewLines.push(`Review: ${review.status} · executed=${review.executable} · commands=${review.command_count}`);
      if (review.timing) reviewLines.push(`Review timing: ${formatTimingSeconds(review.timing.review_s)} (${review.timing.scope || "persisted evidence only"})`);
      reviewLines.push(`Changes: ${JSON.stringify(review.changes)}`);
      for (const command of review.commands || []) {
        reviewLines.push(`  [${command.width_candidate || "n/a"}] ${command.command_type || "unknown"} ` +
          `0x${Number(command.register_address || 0).toString(16).toUpperCase()}/${command.register_width} ` +
          `raw=${JSON.stringify(command.raw_encoded_words)} firmware_write_applicability=${command.firmware_write_applicability || "unverified"} executable=${command.executable}`);
        if (command.restrictions?.length) reviewLines.push(`    restrictions: ${command.restrictions.join(", ")}`);
      }
    } else {
      reviewLines.push("Review: not yet requested for this session.");
    }
    if (session.last_apply) {
      reviewLines.push("", `Last apply: ${session.last_apply.status} · error_category=${session.last_apply.error_category || "—"} · result_classification=${session.last_apply.result_classification || "—"} · executed=${session.last_apply.executed} · physical_transmission=${session.last_apply.physical_transmission}`);
      reviewLines.push(`Message: ${session.last_apply.message || ""}`);
      if (session.last_apply.readback_error_category)
        reviewLines.push(`Readback error category: ${session.last_apply.readback_error_category}`);
      if (session.last_apply.blockers?.length)
        reviewLines.push(`Blockers: ${JSON.stringify(session.last_apply.blockers)}`);
      if (session.last_apply.pre_write_readback)
        reviewLines.push(`Pre-write readback: ${JSON.stringify(session.last_apply.pre_write_readback)}`);
      if (session.last_apply.readback) reviewLines.push(`Readback: ${JSON.stringify(session.last_apply.readback)}`);
      if (session.last_apply.verification_record)
        reviewLines.push(`Verification record: ${JSON.stringify(session.last_apply.verification_record)}`);
    }
    if (session.last_restore) {
      reviewLines.push("", `Last restore: ${session.last_restore.status} · error_category=${session.last_restore.error_category || "—"} · result_classification=${session.last_restore.result_classification || "—"} · executed=${session.last_restore.executed} · physical_transmission=${session.last_restore.physical_transmission}`);
      if (session.last_restore.message) reviewLines.push(`Message: ${session.last_restore.message}`);
      if (session.last_restore.readback) reviewLines.push(`Readback: ${JSON.stringify(session.last_restore.readback)}`);
      if (session.last_restore.uncertain_write_reconciliation)
        reviewLines.push(`Uncertain-write reconciliation: ${JSON.stringify(session.last_restore.uncertain_write_reconciliation)}`);
      if (session.last_restore.verification_record)
        reviewLines.push(`Verification record: ${JSON.stringify(session.last_restore.verification_record)}`);
      if (session.last_restore.restoration_steps?.length) {
        reviewLines.push(`Restoration steps: ${JSON.stringify(session.last_restore.restoration_steps.map(step => ({kind: step.kind, status: step.status, result_classification: step.result_classification, readback: step.readback})))}`);
      }
    }
    if (session.uncertain_physical_writes?.length) {
      reviewLines.push("", `Uncertain physical writes: ${JSON.stringify(session.uncertain_physical_writes)}`);
    }
    if (session.restoration_plan_preview) reviewLines.push("", `Restoration plan: ${JSON.stringify(session.restoration_plan_preview)}`);
  } else {
    reviewLines.push("No active session review.");
  }
  sameText(e.reviewPre, reviewLines.join("\n"));

  const timingLines = [];
  if (session?.last_review?.timing) {
    timingLines.push(`Last review: ${formatTimingSeconds(session.last_review.timing.review_s)} · ` +
      `${session.last_review.timing.scope || "persisted evidence only"}`);
  } else {
    timingLines.push("Last review timing: no review recorded in this session.");
  }
  if (session?.last_apply?.timing) {
    timingLines.push("", "Last apply command phase timing:", ...formatCommandTiming(session.last_apply.timing));
  } else {
    timingLines.push("", "Last apply timing: no apply recorded in this session.");
  }
  const restoreSteps = session?.last_restore?.restoration_steps || [];
  if (restoreSteps.length) {
    for (const step of restoreSteps) {
      if (!step.timing) continue;
      timingLines.push("", `Restore step ${step.kind} phase timing:`,
        ...formatCommandTiming(step.timing));
    }
  } else if (session?.last_restore?.timing) {
    timingLines.push("", "Last restore command phase timing:",
      ...formatCommandTiming(session.last_restore.timing));
  }
  sameText(e.timingPre, timingLines.join("\n"));

  // Parameter table
  for (const spec of payload.parameters || []) {
    let row = state.parameterRows.get(spec.key);
    if (!row) {
      row = el("tr", {dataset: {controlParameter: spec.key}});
      row.append(el("td"), el("td"), el("td"), el("td"), el("td"), el("td"));
      e.paramBody.append(row);
      state.parameterRows.set(spec.key, {row, cells: Array.from(row.children)});
    }
    const [name, actual, proposed, range, availability, readback] = row.cells;
    sameText(name, `${spec.label} · ${spec.register}`);
    const actualValue = spec.actual_physical_value === null || spec.actual_physical_value === undefined
      ? "—" : `${spec.actual_physical_value} ${spec.unit}`;
    sameText(actual, `${actualValue} · raw ${JSON.stringify(spec.actual_raw_words)} (${(spec.actual_raw_hex || []).join(" ") || "—"}) · ${spec.actual_observed_at || "—"} · ${spec.actual_source || "—"} · ${spec.actual_semantic_status || "—"}`);
    sameText(proposed, spec.proposal_editable ? String(spec.proposed_value ?? "—") : "Read-only");
    const dRange = spec.documented_range || {};
    sameText(range, `${dRange.min ?? "—"} … ${dRange.max ?? "—"} ${spec.unit} · ${spec.sign_convention} · ${spec.range_evidence} · ${spec.evidence_source}`);
    sameText(availability, `${spec.restriction || "—"} · physical command availability: ${JSON.stringify(spec.command_availability || {})}`);
    const rb = spec.latest_verified_readback || {};
    sameText(readback, rb.value === null || rb.value === undefined ? "—" :
      `${rb.value} ${spec.unit} · raw ${JSON.stringify(rb.raw_words)} (${(rb.raw_hex || []).join(" ") || "—"}) · ${rb.observed_at || "—"} · ${rb.source || "—"} · ${rb.freshness_note || ""}`);
  }
  // AC regulation evidence table
  for (const spec of payload.ac_power_regulation || []) {
    let row = state.acRows.get(spec.key);
    if (!row) {
      row = el("tr", {dataset: {acParameter: spec.key}});
      row.append(el("td"), el("td"), el("td"), el("td"), el("td"), el("td"));
      e.acBody.append(row);
      state.acRows.set(spec.key, {row, cells: Array.from(row.children)});
    }
    const [name, ari, labor, meaning, proposal, avail] = row.cells;
    sameText(name, `${spec.label} · ${spec.register}`);
    const actualText = (value, unit, rawHex, observedAt) => value === null || value === undefined ? "—" :
      `${value} ${unit || ""} · raw ${Array.isArray(rawHex) ? rawHex.join(" ") : "—"} · ${observedAt || "—"}`;
    sameText(ari, actualText(spec.ari_actual_physical_value, spec.unit, spec.ari_actual_raw_hex, spec.ari_actual_observed_at));
    sameText(labor, actualText(spec.labor_actual_physical_value, spec.unit, spec.labor_actual_raw_hex, spec.labor_actual_observed_at));
    const range = spec.documented_range || {};
    sameText(meaning, `${spec.documented_meaning} | Range ${range.min ?? "—"}..${range.max ?? "—"} ${spec.unit || ""} | ${spec.evidence_source} | ${spec.firmware_applicability}`);
    sameText(proposal, spec.proposal_editable ? `${spec.proposed_value ?? "—"} (preparation-only; changes require session proposal)` : "Read-only");
    sameText(avail, `${spec.restriction || "—"} | mask ${JSON.stringify(spec.capability_mask || {})}`);
  }
  // Criteria
  const criteria = manual.grid_import_criteria || {};
  const envelope = criteria.envelope || {};
  const evaluation = criteria.evaluation || {};
  if (!state.criteriaDirty) {
    for (const [key, input] of Object.entries(e.criteriaInputs || {})) {
      if (envelope[key] !== undefined) input.value = String(envelope[key]);
      const limits = envelope.hard_limits?.[key] || {};
      if (limits.min !== undefined) input.min = String(limits.min);
      if (limits.max !== undefined) input.max = String(limits.max);
      input.title = `Bounded session envelope: ${limits.min ?? "—"}..${limits.max ?? "—"} ${limits.unit || ""}`;
    }
  }
  e.criteriaSave.disabled = !session || state.busy;
  e.baselineRecapture.disabled = !session || state.busy;
  if (evaluation.thresholds) {
    const thresholds = evaluation.thresholds;
    const current = evaluation.current || {};
    const observation = evaluation.observation || {};
    const active = Boolean(observation.active);
    sameText(e.gridEvaluation,
      `Experimental grid-import criteria (experimental abort criteria relative to the captured baseline, not an inverter protection or fault): ${active ? (evaluation.breach ? "BREACH — STOP/ABORT" : "OK") : "baseline phase — not evaluated (no verified physical change yet)"} · ` +
      `phase ${observation.phase || "baseline"} (baseline samples ${observation.baseline_sample_count ?? 0}, observation samples ${observation.observation_sample_count ?? 0}) · ` +
      `relative to captured baseline total ${evaluation.baseline_total_import_w ?? "—"} W, phases ${JSON.stringify(evaluation.baseline_phase_import_w || [])} W · ` +
      `limits total ≤ ${thresholds.total_import_w} W, ` +
      `phases ≤ ${JSON.stringify(thresholds.phase_import_w)} W, rolling total ≤ ${thresholds.rolling_total_import_w} W, ` +
      `rolling phases ≤ ${JSON.stringify(thresholds.rolling_phase_import_w)} W, window import ≤ ${thresholds.window_import_energy_wh} Wh · ` +
      `current total ${current.pcc_total_w ?? "—"} W, phases ${JSON.stringify(current.pcc_phase_w || [])} W, window import ${current.window_grid_import_wh} Wh` +
      (evaluation.breaches?.length ? ` · ${evaluation.breaches.map(item => item.detail).join("; ")}` : "") +
      (active && evaluation.breach ? ` · ${evaluation.explanation || breachExplanation}` : ""));
    e.gridEvaluation.dataset.breach = String(Boolean(evaluation.breach));
    e.gridEvaluation.dataset.phase = observation.phase || "baseline";
  } else {
    sameText(e.gridEvaluation, criteria.note || "No active criteria evaluation.");
  }
  // Audit events: rebuild rows only when the underlying event list changed.
  const events = payload.recent_events || [];
  const eventSignature = events.slice(0, 40).map(event => [
    event.event_id || event.created_at || "", event.event_type || "",
    event.label || event.display_label || "",
    event.physical_transmission === true ? "1" : "0",
  ].join(":")).join("|");
  if (eventSignature !== state.eventSignature) {
    e.eventBody.replaceChildren();
    if (!events.length) {
      const row = el("tr");
      const cell = el("td", {colspan: "5"}, "No recorded control events yet.");
      row.append(cell);
      e.eventBody.append(row);
    } else {
      for (const event of events.slice(0, 40)) {
        const row = el("tr");
        row.append(
          el("td", {}, event.created_at || "—"),
          el("td", {}, event.event_type || "—"),
          el("td", {}, event.label || event.display_label || "—"),
          el("td", {}, event.physical_transmission === true ? "true" : "false"),
          el("td", {}, JSON.stringify(event.payload || {})),
        );
        e.eventBody.append(row);
      }
    }
    state.eventSignature = eventSignature;
  }
}

function renderExperiment(payload, manual, session) {
  const e = state.elements;
  const criteria = manual.grid_import_criteria || {};
  const envelope = criteria.envelope || {};
  const evaluation = criteria.evaluation || null;
  const current = evaluation?.current || {};
  const observation = evaluation?.observation || {};
  const restoration = manual.restoration || {};
  const busy = state.busy;
  const allowed = Boolean(payload.control_allowed);
  const lastApply = session?.last_apply || null;
  const lastRestore = session?.last_restore || null;
  const liveValues = manual.live?.values || {};
  const policy = selectedPolicyId(payload, manual, session);
  const policyInfo = policyMeta(payload, policy);
  const strictPolicy = policy === POLICY_STRICT;
  sameText(e.experimentPolicy,
    `Policy · ${policyInfo.short_label || policyInfo.label || policy}` +
    `${strictPolicy ? " · strict acceptance" : " · observational"}`);
  e.experimentPolicy.dataset.policy = policy;
  e.experimentPolicy.title = `${policyInfo.label || policy}: ${policyInfo.purpose || ""}`;
  sameText(e.policySummary,
    `${policyInfo.label || policy} · ${strictPolicy
      ? "strict acceptance · additional import ≤ 0.25 Wh"
      : "observational margins · not blocking"}`);
  sameText(e.policyDetails,
    [policyInfo.purpose, policyInfo.description, policyInfo.limits_summary]
      .filter(Boolean).join(" "));
  sameText(e.baselineRecapture, session
    ? "Recapture research baseline" : "Capture research baseline");
  e.experimentPolicy.dataset.tone = strictPolicy ? "strict" : "characterization";
  sameText(e.criteriaConfigSummary, strictPolicy
    ? "Criteria margins & research baseline limits"
    : "Observation reference margins & baseline");
  const formatCriterionValue = (value, unit) => {
    if (value === null || value === undefined) return "—";
    return unit === "Wh" ? formatWh(value) : formatNumber(value, unit);
  };
  const setSummary = (key, valueText, metaText, tone = "neutral", signValue = null,
                      presentation = null) => {
    const cell = e.summaryCells?.[key];
    if (!cell) return;
    sameText(cell.value, valueText);
    sameText(cell.meta, metaText);
    cell.cell.dataset.tone = tone;
    cell.value.classList.remove(...ELECTRICAL_CLASSES);
    cell.value.removeAttribute("title");
    cell.value.removeAttribute("aria-label");
    if (presentation) {
      applyElectricalValue(cell.value, presentation);
      cell.value.dataset.quantity = presentation.quantity;
      if (presentation.boundary) cell.cell.dataset.powerBoundary = presentation.boundary;
      else delete cell.cell.dataset.powerBoundary;
      if (presentation.direction) {
        cell.cell.dataset.direction = presentation.direction.state;
        cell.cell.dataset.directionUnvalidated =
          presentation.direction.unvalidated ? "true" : "false";
        const directionalTitle = presentation.direction.accessibleLabel;
        cell.value.title = directionalTitle;
        cell.value.setAttribute("aria-label", `${valueText}; ${directionalTitle}`);
      } else {
        delete cell.cell.dataset.direction;
        delete cell.cell.dataset.directionUnvalidated;
      }
    } else {
      delete cell.cell.dataset.powerBoundary;
      delete cell.cell.dataset.direction;
      delete cell.cell.dataset.directionUnvalidated;
    }
    if (signValue === null || signValue === undefined) delete cell.cell.dataset.sign;
    else cell.cell.dataset.sign = signValue > 0 ? "positive"
      : signValue < 0 ? "negative" : "zero";
  };

  for (const [key] of CRITERIA_SPECS) {
    const input = e.criteriaInputs[key];
    if (!input) continue;
    const limits = envelope.hard_limits?.[key] || {};
    if (limits.min !== undefined) input.min = String(limits.min);
    if (limits.max !== undefined) input.max = String(limits.max);
    input.title = `Bounded session envelope: ${limits.min ?? "—"}..${limits.max ?? "—"} ${limits.unit || ""}`;
    if (!state.criteriaDirty && session && envelope[key] !== undefined) {
      input.value = String(envelope[key]);
    }
    input.disabled = Boolean(!session || busy || !allowed);
  }
  e.criteriaSave.disabled = Boolean(!session || busy || !allowed);
  e.baselineRecapture.disabled = Boolean(!session || busy || !allowed);

  sameText(e.protectionsNote, strictPolicy
    ? "Experimental baseline-relative acceptance/abort criteria are separate from mandatory " +
      "electrical/BMS/freshness protections and the fresh gateway preflight required for every Apply."
    : "Characterization policy: grid-import/export reference margins are informational only and " +
      "separate from mandatory electrical/BMS/freshness protections and the fresh gateway preflight " +
      "required for every Apply.");

  // Live summary values that are useful even before a session starts.
  // Show the original signed SOFAR PCC value exactly as the instrument does.
  // Direction is unvalidated; the normalized backend value is only shown in
  // the explicitly labelled criteria area.
  const pccTelemetry = pccSignedTelemetry(manual);
  const livePccRaw = pccTelemetry.raw;
  const livePccNormalized = pccTelemetry.normalized ??
    finiteNumber(liveValues.pcc_total_w);
  const pccText = livePccRaw === null ? "—" : formatSigned(livePccRaw, "W");
  setSummary("now",
    pccText,
    livePccRaw === null
      ? (livePccNormalized === null ? "no sample" : "SOFAR sign unavailable")
      : "SOFAR instrument sign · unvalidated",
    "neutral", livePccRaw,
    electricalPresentation("pcc_active_power_total", livePccRaw, null, {
      valueText: pccText, unit: "W",
    }));
  if (e.summaryCells?.now?.cell) {
    const direction = electricalPresentation("pcc_active_power_total", livePccRaw, null, {
      valueText: pccText, unit: "W",
    });
    e.summaryCells.now.cell.title =
      "Original signed SOFAR PCC active power, matching the Grid (PCC) instrument. " +
      "Physical import/export direction has not been validated locally; " +
      "directional color withheld (neutral). " +
      `${direction.direction?.qualification || ""} ` +
      `Backend normalized criteria value (+ import / − export): ` +
      `${livePccNormalized === null ? "—" : formatSigned(livePccNormalized, "W")}.`;
  }
  const batteryPower = finiteNumber(liveValues.battery_power_w);
  const batteryBaseline = baselineForField("battery1_power");
  const batteryDelta = batteryPower === null || batteryBaseline.baseline === null
    ? null : (batteryBaseline.difference ??
      Number((batteryPower - batteryBaseline.baseline).toFixed(3)));
  const batteryText = batteryPower === null ? "—" : formatSigned(batteryPower, "W");
  const batteryPresentation = electricalPresentation("battery1_power", batteryPower, null, {
    valueText: batteryText, unit: "W",
  });
  setSummary("battery", batteryText,
    batteryPower === null ? "no sample"
      : `${batteryPower > 0 ? "charging" : batteryPower < 0 ? "discharging" : "idle"} · Δ ` +
        `${batteryDelta === null ? "—" : formatSigned(batteryDelta, "W")}`,
    "neutral", batteryPower, batteryPresentation);
  if (e.summaryCells?.battery?.value) {
    const direction = batteryPresentation.direction;
    e.summaryCells.battery.value.title = direction ? direction.accessibleLabel : "";
  }
  const pvPower = finiteNumber(liveValues.pv_power_w);
  const pvText = pvPower === null ? "—" : formatNumber(pvPower, "W");
  const pvPresentation = electricalPresentation("pv_power_w", pvPower, null, {
    valueText: pvText, unit: "W",
  });
  setSummary("pv", pvText,
    pvPower === null ? "no sample" : "experimental DC input", "neutral", pvPower, pvPresentation);
  if (e.summaryCells?.pv?.value) {
    const direction = pvPresentation.direction;
    e.summaryCells.pv.value.title = direction ? direction.accessibleLabel : "";
  }
  const loadPower = finiteNumber(liveValues.load_active_power_total_w);
  const loadText = loadPower === null ? "—" : formatSigned(loadPower, "W");
  const loadPresentation = electricalPresentation("load_active_power_total", loadPower, null, {
    valueText: loadText, unit: "W",
  });
  setSummary("load", loadText,
    loadPower === null ? "no sample" : "signed AC load · direction unvalidated",
    "neutral", loadPower, loadPresentation);
  if (e.summaryCells?.load?.value) {
    const direction = loadPresentation.direction;
    e.summaryCells.load.value.title = direction ? direction.accessibleLabel : "";
  }

  const flowParts = [];
  if (livePccNormalized !== null) {
    flowParts.push("Normalized grid criteria input (+ import / − export; backend inverts " +
      "SOFAR PCC telemetry, physical direction unvalidated): " +
      formatSigned(livePccNormalized, "W"));
  } else {
    flowParts.push("Normalized grid criteria input: —");
  }
  if (evaluation) {
    const rollingPhases = Array.isArray(current.rolling_phase_w) ? current.rolling_phase_w : [];
    flowParts.push(`Rolling 3-sample mean: total ${formatNumber(current.rolling_total_w, "W")} · ` +
      `phases ${rollingPhases.map((value, index) =>
        `L${index + 1} ${formatNumber(value, "W")}`).join(" / ")}`);
    const windowEnergy = evaluation.energy?.window || {};
    if ((observation.observation_sample_count || 0) > 0) {
      flowParts.push(`Current setting window (${formatSeconds(windowEnergy.duration_s)}, ` +
        `${windowEnergy.sample_count ?? 0} samples): gross import ${formatWh(windowEnergy.gross_import_wh)}` +
        ` · gross export ${formatWh(windowEnergy.gross_export_wh)}` +
        ` · net (import−export) ${formatWh(windowEnergy.net_grid_wh)}` +
        ` · baseline-equivalent import ${formatWh(windowEnergy.baseline_equivalent_import_wh)}` +
        ` · additional import vs baseline ${formatWh(windowEnergy.additional_import_vs_baseline_wh)}`);
    } else {
      flowParts.push("Current setting window: no experimental observation samples yet.");
    }
  }
  sameText(e.flowEnergy, flowParts.join(" · "));

  const observationActive = Boolean(observation.active);
  const sampleCount = observation.observation_sample_count ?? 0;
  const rolling = current.rolling_total_w;
  const rollingPhases = Array.isArray(current.rolling_phase_w) ? current.rolling_phase_w : [];
  setSummary("rolling",
    rolling === null || rolling === undefined ? "—" : formatNumber(rolling, "W"),
    rolling === null || rolling === undefined
      ? (observationActive ? "normalized · needs 3 samples"
        : (session ? "normalized · not started" : "normalized · no session"))
      : `normalized mean · phases ${rollingPhases.map((value, index) =>
        `L${index + 1} ${formatNumber(value, "W")}`).join(" / ")}`,
    "neutral");

  const windowEnergy = evaluation?.energy?.window || {};
  const additional = evaluation?.current?.additional_import_wh;
  const hasAdditional = observationActive && sampleCount > 0 &&
    additional !== null && additional !== undefined;
  const energyBreach = (evaluation?.breaches || []).some(
    item => item.code === "grid_import_energy_threshold");
  setSummary("additional",
    hasAdditional ? formatWh(additional) : "—",
    hasAdditional
      ? "normalized import+ vs baseline"
      : (session ? "normalized · waiting" : "no session"),
    energyBreach ? "warning" : "neutral");

  if (!session) {
    e.workflow.replaceChildren();
    sameText(e.workflowSummary,
      "No active session — start an authorized session to capture the baseline and " +
      "evaluate experimental criteria.");
    setSummary("observation", "No session", "Start an authorized session", "neutral");
    setSummary("criteria", "Inactive", "No active session", "neutral");
    sameText(e.criteriaCurrent, "");
    e.criteriaRows.replaceChildren(el("p",
      {className: "control-note control-note-compact"},
      "Grid-import criteria are evaluated only after a verified physical change in an active session."));
    sameText(e.criteriaDetailsSummary,
      `Criteria, policy & energy details (${strictPolicy ? "strict acceptance" : "observational reference"}) · ` +
      "inactive until a session is active");
    e.criteriaDetails.open = false;
    e.criteriaDetails.dataset.breach = "false";
    state.lastBreach = null;
    return;
  }

  const workflowPhase = observation.workflow_phase ||
    (observationActive ? "observing" : "baseline");
  const restoringBusy = busy && /restore/i.test(state.message || "");
  const applyingBusy = busy && !restoringBusy;
  const restoreVerified = lastRestore?.restoration_verified === true ||
    lastRestore?.status === "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED";
  const lastVerifiedValue = observation.last_verified_at ||
    (lastApply?.request_status === "success" ? lastApply.requested_at : null);
  const settlingRemaining = observation.settling_active
    ? Math.max(0, Number(observation.settling_window_s ?? 10) -
      Number(observation.since_verified_s ?? 0)) : null;
  const phaseItems = [
    {
      id: "baseline", label: "1 Baseline acquisition", full: "Baseline acquisition",
      state: observationActive ? "done" : "active",
      detail: `${observation.baseline_sample_count ?? 0} samples`,
      fullDetail: `${observation.baseline_sample_count ?? 0} samples / ` +
        `${formatSeconds(observation.baseline_duration_s)}`,
    },
    {
      id: "application", label: "2 Verified application", full: "Verified application",
      state: applyingBusy ? "active" : (observationActive ? "done" : "pending"),
      detail: lastVerifiedValue ? "Verified" : "Pending",
      fullDetail: lastVerifiedValue
        ? `Verified ${formatTimestamp(lastVerifiedValue)}` : "No verified write yet",
    },
    {
      id: "settling", label: "3 Settling", full: "Settling",
      state: observation.settling_active ? "active" :
        (observationActive ? "done" : "pending"),
      detail: observation.settling_active ? `${formatSeconds(settlingRemaining)} left`
        : (observationActive ? "Done" : "Pending"),
      fullDetail: observation.settling_active
        ? `${formatSeconds(settlingRemaining)} remaining ` +
          `(window ${formatSeconds(observation.settling_window_s ?? 10)})`
        : (observationActive ? "Complete" : "Starts after verified application"),
    },
    {
      id: "observation", label: "4 Observation", full: "Observation",
      state: workflowPhase === "observing" && !restoringBusy ? "active" :
        (observationActive && sampleCount > 0 ? "done" : "pending"),
      detail: `${sampleCount} samples`,
      fullDetail: `${sampleCount} samples / ` +
        `${formatSeconds(observation.observation_duration_s)} ` +
        `(covered ${formatSeconds(observation.observation_covered_s)})`,
    },
    {
      id: "restoration", label: "5 Restoration", full: "Restoration",
      state: restoringBusy ? "active" :
        (restoreVerified && !restoration.required ? "done" :
          (restoration.required ? "available" : "pending")),
      detail: restoringBusy ? "Restoring" :
        (restoration.required ? "Available" :
          (restoreVerified ? "Verified" : "Original")),
      fullDetail: restoringBusy ? "Restoring exact original configuration…" :
        restoration.required
          ? `${Object.keys(restoration.differences || {}).length} setting(s) differ — ` +
            "Restore & finish available"
          : (restoreVerified ? "Exact original restored and verified" :
            "Original configuration matches"),
    },
  ];
  e.workflow.replaceChildren();
  for (const item of phaseItems) {
    const node = el("div", {
      className: `control-phase is-${item.state}`,
      dataset: {phase: item.id, state: item.state},
      title: `${item.full}: ${item.fullDetail}`,
    });
    node.append(el("span", {className: "control-phase-label"}, item.label),
      el("span", {className: "control-phase-detail"}, item.detail));
    e.workflow.append(node);
  }

  const baselineCaptured = envelope.baseline_captured_at ||
    session.baseline?.captured_at;
  const baselineWindowText = envelope.baseline_window_duration_s !== undefined &&
    envelope.baseline_window_duration_s !== null
    ? `${formatSeconds(envelope.baseline_window_duration_s)} / ` +
      `${envelope.baseline_sample_count ?? 0} samples`
    : `${formatSeconds(observation.baseline_duration_s)} / ` +
      `${observation.baseline_sample_count ?? 0} samples`;
  const observationText = observationActive
    ? `Observation ${sampleCount} samples / ` +
      `${formatSeconds(observation.observation_duration_s)} ` +
      `(covered ${formatSeconds(observation.observation_covered_s)})`
    : `Baseline acquisition ${observation.baseline_sample_count ?? 0} samples / ` +
      `${formatSeconds(observation.baseline_duration_s)}`;
  const shortTime = value => {
    if (!value) return "—";
    const parsed = Date.parse(value);
    return Number.isFinite(parsed)
      ? new Date(parsed).toISOString().slice(11, 19) + " UTC" : String(value);
  };
  const verifiedText = observation.last_verified_at
    ? `Last verified ${shortTime(observation.last_verified_at)}`
    : "No verified write yet";
  const settleText = observation.settling_active
    ? ` · Settling ${formatSeconds(Math.max(0,
      Number(observation.settling_window_s ?? 10) -
      Number(observation.since_verified_s ?? 0)))} left`
    : "";
  const summaryText = observationActive
    ? `Baseline captured ${shortTime(baselineCaptured)} · ${sampleCount} samples / ` +
      `${formatSeconds(observation.observation_duration_s)} · ${verifiedText}${settleText}`
    : `Baseline captured ${shortTime(baselineCaptured)} · ${observation.baseline_sample_count ?? 0} ` +
      `samples / ${formatSeconds(observation.baseline_duration_s)} · ${verifiedText}${settleText}`;
  sameText(e.workflowSummary, summaryText);
  e.workflowSummary.title =
    `Baseline captured ${formatTimestamp(baselineCaptured)} · baseline window ` +
    `${baselineWindowText} · ${observationText} · ` +
    (observation.last_verified_at
      ? `Last verified ${formatTimestamp(observation.last_verified_at)}` : verifiedText);

  const phaseLabel = workflowPhase === "baseline" ? "Baseline acquisition"
    : workflowPhase === "settling" ? "Settling" : "Observing";
  setSummary("observation",
    formatSeconds(observationActive ? observation.observation_duration_s
      : observation.baseline_duration_s),
    observationActive
      ? `${sampleCount} samples`
      : `${observation.baseline_sample_count ?? 0} samples`,
    "neutral");

  const rows = Array.isArray(evaluation?.criteria_rows) ? evaluation.criteria_rows : [];
  const breaches = evaluation?.breaches || [];
  const observedAbove = evaluation?.observed_above_reference || [];
  const historical = rows.some(row => row.previously_exceeded || row.historical_violation);
  let criteriaValue = "Not evaluated";
  let criteriaMeta = "No criteria evaluation available";
  let criteriaTone = "neutral";
  if (evaluation) {
    if (!observationActive) {
      criteriaValue = "Baseline";
      criteriaMeta = "not evaluated";
      criteriaTone = "baseline";
    } else if (!strictPolicy) {
      criteriaValue = "Informational";
      criteriaMeta = observedAbove.length
        ? `above strict reference (${observedAbove.length}) · not blocking`
        : "within reference · not blocking";
      criteriaTone = "neutral";
    } else if (evaluation.breach) {
      criteriaValue = "BREACH";
      criteriaMeta = `${breaches.length} active — act`;
      criteriaTone = "warning";
    } else if (historical) {
      criteriaValue = "Within limits";
      criteriaMeta = "historical only";
      criteriaTone = "limited";
    } else {
      criteriaValue = "Within limits";
      criteriaMeta = "no violation";
      criteriaTone = "good";
    }
  }
  setSummary("criteria", criteriaValue, criteriaMeta, criteriaTone);

  const baselineTotal = evaluation?.baseline_total_import_w ??
    envelope.baseline_total_import_w;
  const baselinePhases = evaluation?.baseline_phase_import_w ??
    envelope.baseline_phase_import_w ?? [];
  sameText(e.criteriaCurrent,
    `Normalized import+ criteria · baseline total ${formatNumber(baselineTotal, "W")} · phases ` +
    `${baselinePhases.map((value, index) =>
      `L${index + 1} ${formatNumber(value, "W")}`).join(" / ")} · ` +
    `phase ${observation.phase || "baseline"} (workflow ${workflowPhase})`);

  const breachNow = Boolean(strictPolicy && evaluation?.breach);
  const detailsStatus = !evaluation || !rows.length
    ? "No criteria data"
    : !observationActive
      ? "Baseline phase · not evaluated"
      : !strictPolicy
        ? (observedAbove.length
          ? `Observation reference · ${observedAbove.length} above strict reference (not blocking)`
          : "Observation reference · within strict reference (not blocking)")
        : breachNow
          ? `CURRENT VIOLATION · ${breaches.length} active`
          : historical ? "Within thresholds · historical violation recorded"
            : "Within thresholds · no active violation";
  const shortDetailsStatus = !evaluation || !rows.length
    ? "no data"
    : !observationActive ? "baseline phase"
      : !strictPolicy
        ? (observedAbove.length
          ? `observation reference · above strict reference (${observedAbove.length}) · not blocking`
          : "observation reference · within strict reference · not blocking")
        : breachNow ? `CURRENT violation · ${breaches.length} active`
          : historical ? "within limits · historical violation"
            : "within limits";
  sameText(e.criteriaDetailsSummary,
    `Criteria, policy & energy details (${rows.length}) · ${shortDetailsStatus}`);
  e.criteriaDetails.dataset.breach = String(breachNow);
  e.criteriaDetails.dataset.policy = policy;
  state.lastBreach = breachNow;

  if (!evaluation || !rows.length) {
    e.criteriaRows.replaceChildren(el("p",
      {className: "control-note control-note-compact"},
      criteria.note || "No active criteria evaluation."));
    return;
  }
  const table = el("table", {className: "control-criteria-table"});
  const headRow = el("tr");
  for (const heading of ["Criterion", "Actual", "Threshold", "Baseline",
                         "Interval", strictPolicy
                           ? "Current / historical violation"
                           : "Observation reference status (not blocking)"]) {
    headRow.append(el("th", {}, heading));
  }
  const thead = el("thead");
  thead.append(headRow);
  const tbody = el("tbody");
  for (const row of rows) {
    const tr = el("tr", {
      dataset: {
        code: row.code,
        violation: row.violation_state || "none",
        evaluated: String(Boolean(row.evaluated)),
      },
    });
    const labelCell = el("td", {}, row.label);
    labelCell.title = row.criterion || row.label;
    let violation;
    if (!row.evaluated) {
      violation = row.status || "not evaluated";
    } else if (!strictPolicy) {
      violation = row.status || (row.observed_above_reference
        ? "above strict reference — informational (not blocking)"
        : "within strict reference — informational");
      if (row.first_observed_at) {
        violation += ` · first observed ${formatTimestamp(row.first_observed_at)}`;
      }
      if (row.cleared_at) {
        violation += ` · cleared ${formatTimestamp(row.cleared_at)}`;
      }
    } else if (row.current_violation) {
      violation = "CURRENT violation" +
        (row.first_exceeded_at ? ` · first ${formatTimestamp(row.first_exceeded_at)}` : "");
    } else if (row.previously_exceeded) {
      violation = "Historical only (now within)" +
        (row.first_exceeded_at ? ` · first ${formatTimestamp(row.first_exceeded_at)}` : "") +
        (row.cleared_at ? ` · cleared ${formatTimestamp(row.cleared_at)}` : "");
    } else if (row.historical_violation) {
      violation = "Historical violation" +
        (row.first_exceeded_at ? ` · first ${formatTimestamp(row.first_exceeded_at)}` : "");
    } else {
      violation = "Within threshold (no violation)";
    }
    tr.append(
      labelCell,
      el("td", {}, formatCriterionValue(row.actual, row.unit)),
      el("td", {}, formatCriterionValue(row.threshold, row.unit)),
      el("td", {}, formatCriterionValue(row.baseline, row.unit)),
      el("td", {}, row.interval || "—"),
      el("td", {}, violation));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  e.criteriaRows.replaceChildren(table);
}

function publishUnifiedManualState(payload = null) {
  const e = state.elements || {};
  updateUnifiedManualState({
    deviceId: payload?.device_id || state.deviceId || null,
    payload,
    verifiedMode: e.verifiedMode?.textContent || "",
    verifiedModeNumber: payload ? (state.operatorVerifiedMode ?? null) : null,
    selectedMode: payload ? (state.operatorSelectedMode ?? null) : null,
    modeDraft: payload ? (state.modeDraft ?? null) : null,
    modePending: payload ? Boolean(state.operatorModePending) : false,
    operatorState: e.operatorState?.textContent || "",
    operatorStateDetail: e.operatorStateDetail?.textContent || "",
    statusBadge: e.statusBadge?.textContent || "",
    message: e.message?.textContent || state.message || "",
    pendingSummary: e.pendingSummary?.textContent || "",
    applyReason: e.applyReason?.textContent || "",
    sessionState: e.sessionState?.textContent || "",
    authorizationState: e.authorizationState?.textContent || "",
    budgetState: e.budgetState?.textContent || "",
    readinessState: e.readinessState?.textContent || "",
    restorationState: e.restorationState?.textContent || "",
    restorationAction: payload ? (state.restorationAction || null) : null,
    statusText: e.statusText?.textContent || "",
  });
}

function render() {
  if (!state.mounted) return;
  renderQueued = false;
  const e = state.elements;
  const payload = currentPayload();
  if (!payload) {
    sameText(e.statusBadge, state.error ? "Unavailable" : "Loading");
    sameText(e.statusText, state.error
      ? "Inverter control state temporarily unavailable — showing last valid state."
      : "Loading inverter control…");
    sameText(e.message, state.message || "");
    applyMessageSeverity(e.message, state.error ? "error" : state.messageSeverity);
    for (const key of ["authorizeStart", "authorizeRestore", "startSession",
                       "cancelAuth", "modeSelect", "modeApply", "bupApply",
                       "restoreFinish", "remoteApply", "feedInApply",
                       "remoteMinus", "remotePlus", "criteriaSave",
                       "baselineRecapture", "applyChanges", "discardChanges",
                       "emsTransferOpen"]) {
      if (e[key]) {
        e[key].disabled = true;
        e[key].title = "Control state unavailable — wait for a fresh control response.";
      }
    }
    for (const segment of Object.values(e.modeSegments || {})) segment.disabled = true;
    if (e.remoteValue) e.remoteValue.disabled = true;
    if (e.remoteSlider) e.remoteSlider.disabled = true;
    for (const row of Object.values(e.scheduleRows || {})) {
      row.slider.disabled = true;
      row.number.disabled = true;
    }
    for (const row of Object.values(e.peakRows || {})) row.input.disabled = true;
    publishUnifiedManualState(null);
    return;
  }
  const manual = payload.manual_research || {};
  const session = payload.session;
  updateControlDeviceLabels(payload.device_id, payload);
  renderStatus(payload, manual, session);
  renderAuthorization(payload, manual, session);
  renderSettings(payload, manual, session);
  renderExperiment(payload, manual, session);
  renderLiveValues(manual, payload);
  publishUnifiedManualState(payload);
}

// The browser clock spans the whole click, including all HTTP requests.
// Other tabs can only measure the current server operation.
const SLOW_COMMAND_MS = 5000;
const localOperations = new Map();
const remoteOperations = new Map();
const sequences = new Map();
const ownTraces = new Set();
let progressTimer = null;

function activeProgress() {
  const local = localOperations.get(state.deviceId);
  if (local) return local;
  const remote = remoteOperations.get(state.deviceId);
  return remote && currentPayload()?.session?.session_id === remote.session_id ? remote : null;
}

function progressLabel() {
  const op = activeProgress();
  if (!op) return "";
  const name = ({
    passive_schedule: "battery schedule", operating_mode: "operating mode",
    remote_power_block: "remote power", feed_in_limit: "feed-in limit",
    remote_on_off: "remote on/off", unbalanced_support: "unbalanced support",
  })[op.kind] || op.kind?.replaceAll("_", " ");
  if (!name || !op.step) return op.stage;
  if (op.stage.startsWith("Transmitting command")) {
    return `Restoring ${name} · ${op.step}/${op.steps} · transmission, acknowledgement and readback`;
  }
  const stage = op.stage === "Verifying register readback" ? `Verifying ${name}`
    : op.stage === "Preparing restoration" ? `Restoring ${name}`
    : `${op.stage} · ${name}`;
  return `${stage} · ${op.step}/${op.steps}`;
}

function progressText() {
  const op = activeProgress();
  if (!op) return "";
  const ms = performance.now() - op.start;
  return `${progressLabel()} · ${(ms / 1000).toFixed(1)} s` +
    (ms >= SLOW_COMMAND_MS ? " · taking longer than usual" : "");
}

function updateTimer() {
  clearInterval(progressTimer);
  if (state.active && activeProgress()) {
    progressTimer = setInterval(() => {
      const text = progressText();
      if (text) {
        sameText(state.elements.message, text);
        applyMessageSeverity(state.elements.message, "pending");
      }
    }, 100);
  }
}

function startOperation(deviceId, stage) {
  const op = {stage, start: performance.now(),
    generation: state.generation,
    session_id: currentPayload()?.session?.session_id};
  localOperations.set(deviceId, op);
  state.controller?.abort();
  updateTimer();
  return label => {
    let trace = null;
    try {
      trace = Array.from(crypto.getRandomValues(new Uint8Array(16)),
        n => n.toString(16).padStart(2, "0")).join("");
      ownTraces.add(trace);
    } catch { /* Correlation is optional; the POST remains authoritative. */ }
    if (ownTraces.size > 64) ownTraces.delete(ownTraces.values().next().value);
    Object.assign(op, {trace, stage: label, step: null});
    return trace;
  };
}

function finishOperation(deviceId) {
  const op = localOperations.get(deviceId);
  localOperations.delete(deviceId);
  if (state.deviceId !== deviceId) return;
  if (op?.generation !== undefined && op.generation !== state.generation) {
    updateTimer();
    if (state.active) queueRender();
    return;
  }
  state.busy = false;
  if (op) {
    const severity = state.messageSeverity;
    state.message += ` · ${((performance.now() - op.start) / 1000).toFixed(2)} s total`;
    state.messageSeverity = severity;
  }
  updateTimer();
  if (state.active) render();
}

function receiveProgress({detail: event}) {
  const id = event.device_id;
  if (!event.operation_id || !event.session_id ||
      event.sequence <= (sequences.get(id) || 0)) return;
  sequences.set(id, event.sequence);
  const local = localOperations.get(id);
  if (ownTraces.has(event.trace)) {
    if (!local || event.trace !== local.trace || event.session_id !== local.session_id) return;
    Object.assign(local, event);
    if (id === state.deviceId && state.active) {
      sameText(state.elements.message, progressText());
      applyMessageSeverity(state.elements.message, "pending");
      if (!state.elements.scheduleBody.hidden) sameText(state.elements.bupModeHint, progressLabel());
    }
    return;
  } else if (event.finished) {
    remoteOperations.delete(id);
    if (!local && id === state.deviceId && event.session_id === currentPayload()?.session?.session_id) {
      state.message = `${event.stage} · ${event.elapsed_s.toFixed(2)} s backend`;
    }
  } else {
    remoteOperations.set(id, {...event, start: performance.now() - event.elapsed_s * 1000});
  }
  if (id !== state.deviceId || !state.active) return;
  updateTimer();
  queueRender();
}

function mergeControlSummary(previous, summary) {
  if (!previous || previous.device_id !== summary.device_id ||
      !previous.manual_research || !summary.manual_research) {
    return summary;
  }
  const merged = {...previous, ...summary};
  merged.manual_research = {
    ...previous.manual_research,
    ...summary.manual_research,
  };
  // Summary omits static detail tables; retain the last full values only for
  // those display-only sections. Dynamic safety evidence and live telemetry
  // always come from the fresh summary response.
  for (const key of summary.summary_omitted_keys || []) {
    if (key in previous && !(key in summary)) merged[key] = previous[key];
  }
  return merged;
}

async function refresh({signal = undefined, forceFull = false} = {}) {
  if (!state.active || !state.deviceId || state.inFlight) return false;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight = true;
  const ownController = signal ? null : new AbortController();
  const activeSignal = signal || ownController.signal;
  if (ownController) state.controller = ownController;
  try {
    const full = Boolean(
      forceFull || state.forceFullRefresh || !state.fullLoaded);
    let data;
    if (full) {
      data = await interactiveControlState(deviceId, activeSignal);
      if (activeSignal.aborted || generation !== state.generation ||
          deviceId !== state.deviceId || !state.active) return false;
      if (!data || data.contract !== "interactive_physical_control_v1" ||
          data.device_id !== deviceId || !Array.isArray(data.parameters)) {
        throw new Error("Invalid or mismatched interactive control response");
      }
      state.forceFullRefresh = false;
      state.fullLoaded = true;
    } else {
      const result = await interactiveControlSummary(
        deviceId, activeSignal, {force: false});
      if (activeSignal.aborted || generation !== state.generation ||
          deviceId !== state.deviceId || !state.active) return false;
      const summary = result?.data;
      if (!summary || summary.summary !== true ||
          summary.contract !== "interactive_physical_control_v1" ||
          summary.device_id !== deviceId || !summary.manual_research) {
        state.forceFullRefresh = true;
        throw new Error("Invalid or mismatched interactive control summary");
      }
      data = mergeControlSummary(currentPayload(), summary);
    }
    state.control = data;
    state.controlDeviceId = deviceId;
    state.error = false;
    if (state.reconciling) state.reconciling = false;
    notifyControlState(data);
    updateTimer();
    queueRender();
    return true;
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return false;
    state.error = true;
    queueRender();
    return false;
  } finally {
    if (state.controller === ownController) {
      state.inFlight = false;
      state.controller = null;
    } else if (!ownController) {
      state.inFlight = false;
    }
  }
}

async function runAction(label, fn) {
  if (!state.active || !state.deviceId || state.busy) return;
  const deviceId = state.deviceId;
  const generation = state.generation;
  state.busy = true;
  setControlMessage(`${label}…`, "pending");
  render();
  try {
    const result = await fn(deviceId);
    if (!isCurrent(deviceId, generation)) return null;
    if (!applyControlResult(result, {deviceId, generation})) return null;
    return result;
  } catch (error) {
    if (isCurrent(deviceId, generation))
      setControlMessage(`${label} failed: ${error?.message || error}`, "error");
    return null;
  } finally {
    if (isCurrent(deviceId, generation)) {
      state.busy = false;
      render();
    }
  }
}

async function authorizeRestoration() {
  const e = state.elements;
  if (!state.active || !state.deviceId || state.busy) return;
  const acknowledged = Boolean(e.authorizeAck?.checked);
  if (!acknowledged) {
    setControlMessage("Explicit on-site restoration acknowledgment is required.", "error");
    render();
    return;
  }
  const body = {
    operator: e.operatorInput.value.trim() || "owner-on-site",
    operator_on_site: acknowledged,
    independent_shutdown_ready: acknowledged,
    explicit_write_authorization: acknowledged,
  };
  const result = await runAction("Authorize exact-original restoration", id =>
    interactiveControlRestorationAuthorization(id, body));
  if (result?.request_status === "success") {
    state.authDialogOpen = false;
    e.authorizeAck.checked = false;
    setControlMessage("Restoration-only authorization confirmed. Restoring the exact " +
      "captured original settings; experimental changes remain disabled…", "pending");
    render();
    await restoreAndFinish();
    return;
  }
  if (result) {
    setControlMessage(`Restoration authorization refused: ${result.error_message || result.error_category}`, "error");
  }
  render();
}

async function authorizeAndStart() {
  if (!state.active || !state.deviceId || state.busy) return;
  const e = state.elements;
  const deviceId = state.deviceId;
  const generation = state.generation;
  const sameContext = () => isCurrent(deviceId, generation);
  const compatibility = authorizationCompatibility(currentPayload());
  if (compatibility.incompatible) {
    setControlMessage(compatibility.note, "error");
    render();
    return;
  }
  const acknowledged = Boolean(e.authorizeAck?.checked);
  if (!acknowledged) {
    setControlMessage("Explicit on-site authorization acknowledgment is required.", "error");
    render();
    return;
  }
  const durationMinutes = Number(e.durationInput.value);
  const maxMinutes = Number(e.durationInput.max);
  if (!Number.isInteger(durationMinutes) || durationMinutes < 1 ||
      !Number.isInteger(maxMinutes) || durationMinutes > maxMinutes) {
    setControlMessage(`Session duration must be an integer from 1 to ${Number.isFinite(maxMinutes) ? maxMinutes : 1} minutes.`, "error");
    render();
    return;
  }
  const maxCommands = Number(e.maxCommandsInput.value);
  if (!Number.isInteger(maxCommands) || maxCommands < 1) {
    setControlMessage("Maximum physical commands must be a positive integer.", "error");
    render();
    return;
  }
  const body = {
    operator: e.operatorInput.value.trim() || "owner-on-site",
    experiment_id: e.experimentInput.value.trim() || "manual-research-control",
    max_commands: maxCommands,
    max_session_duration_s: durationMinutes * 60,
    experimental_policy: POLICY_CHARACTERIZATION,
    operator_on_site: acknowledged,
    independent_shutdown_ready: acknowledged,
    explicit_write_authorization: acknowledged,
  };
  if (compatibility.supportsExtendedField) {
    body.extended_passive_schedule = Boolean(compatibility.extendedAvailable &&
      scopeOptionSelected(e.extendedScopeInput));
  }
  const setup = currentPayload()?.manual_research?.authorization_setup || {};
  if (setup.feed_in_limit?.available) {
    body.feed_in_limit = scopeOptionSelected(e.feedInScopeInput);
  }
  if (setup.remote_on_off?.available) {
    body.remote_on_off = scopeOptionSelected(e.remoteOnOffScopeInput);
  }
  if (setup.peak_shaving_thresholds?.available) {
    body.peak_shaving_thresholds = scopeOptionSelected(e.peakShavingScopeInput);
  }
  if (setup.peak_shaving_mode?.available) {
    body.peak_shaving_mode = Boolean(
      scopeOptionSelected(e.peakShavingModeScopeInput));
  }
  state.busy = true;
  setControlMessage("Creating short-lived owner-only authorization and starting session…", "pending");
  render();
  try {
    const authResult = await interactiveControlAuthorization(deviceId, body);
    if (!sameContext()) return;
    if (!applyControlResult(authResult, {deviceId, generation})) return;
    if (authResult.request_status !== "success") {
      setControlMessage(`Authorization refused: ${authResult.error_message || authResult.error_category || "invalid request"}`, "error");
      return;
    }
    const sessionResult = await interactiveControlSession(deviceId, {
      operator: body.operator, experiment_id: body.experiment_id,
      experimental_policy: body.experimental_policy,
      note: "Operator manual control via Inverter Control workspace",
    });
    if (!sameContext()) return;
    if (!applyControlResult(sessionResult, {deviceId, generation})) return;
    if (sessionResult.request_status !== "success") {
      setControlMessage(`Session start refused: ${sessionResult.error_message || sessionResult.error_category || "failure"}`, "error");
      try {
        const revoke = await interactiveControlAuthorizationRevoke(deviceId);
        if (sameContext()) {
          applyControlResult(revoke, {deviceId, generation});
        }
      } catch (error) {
        if (sameContext()) {
          const severity = state.messageSeverity;
          state.message += ` · authorization cleanup failed: ${error?.message || error}`;
          state.messageSeverity = severity;
        }
      }
      return;
    }
    clearAllDrafts();
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    e.authorizeAck.checked = false;
    setControlMessage("Session active — original configuration captured; no physical command written.", "success");
  } catch (error) {
    if (sameContext()) setControlMessage(`Authorize & start failed: ${error?.message || error}`, "error");
  } finally {
    if (sameContext()) {
      state.busy = false;
      render();
    }
  }
}

async function startAuthorizedSession() {
  const e = state.elements;
  const operator = e.operatorInput.value.trim() || "owner-on-site";
  const experimentId = e.experimentInput.value.trim() || "manual-research-control";
  const policy = selectedPolicyId(currentPayload(), currentPayload()?.manual_research || {}, null);
  const result = await runAction("Start authorized session", deviceId =>
    interactiveControlSession(deviceId, {operator, experiment_id: experimentId,
      experimental_policy: policy,
      note: "Operator manual control via Inverter Control workspace"}));
  if (result?.request_status === "success") {
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    setControlMessage("Session active — original configuration captured; no physical command written.", "success");
  } else if (result) {
    setControlMessage(`Session start refused: ${result.error_message || result.error_category || "failure"}`, "error");
  }
}

async function cancelAuthorization() {
  const result = await runAction("Cancel authorization", deviceId =>
    interactiveControlAuthorizationRevoke(deviceId));
  if (result?.request_status === "success") {
    setControlMessage("Authorization removed. No physical write was transmitted.", "success");
    state.authFormInitialized = false;
  } else if (result) {
    setControlMessage(`Cancel authorization refused: ${result.error_message || result.error_category || "failure"}`, "error");
  }
}

async function runPhysicalSequence(values, label) {
  if (!state.active || !state.deviceId || state.busy) return;
  const payload = currentPayload();
  const permissionBlock = definitiveApplyBlock(payload, payload?.manual_research || {});
  if (permissionBlock) {
    setControlMessage(permissionBlock, "error");
    render();
    return;
  }
  const deviceId = state.deviceId;
  const generation = state.generation;
  const sessionId = payload?.session?.session_id;
  const sameContext = () => isCurrent(deviceId, generation);
  state.busy = true;
  const phase = startOperation(deviceId, "Preparing command");
  setControlMessage(`${label}: validating and reviewing…`, "pending");
  render();
  let verifiedOutcome = false;
  try {
    const proposed = await interactiveControlPropose(deviceId, values, phase("Preparing command"));
    if (!sameContext()) return;
    if (!applyControlResult(proposed, {deviceId, generation})) return;
    if (proposed.request_status !== "success") {
      setControlMessage(`${label} proposal refused: ${proposed.error_message || proposed.error_category || "validation failed"}`, "error");
      return;
    }
    const reviewed = await interactiveControlReview(deviceId, phase("Requesting command review"));
    if (!sameContext()) return;
    if (!applyControlResult(reviewed, {deviceId, generation})) return;
    const review = reviewed.review;
    if (review?.executable !== true) {
      const reason = reviewRefusalReason(reviewed)
        .replace(/[.\s]+$/, "");
      setControlMessage(`Command refused — ${label} not applied — ${reason}. No write sent.`, "error");
      return;
    }
    if (!review.review_id ||
        (review.session_id && review.session_id !== sessionId) ||
        (review.device_id && review.device_id !== deviceId)) {
      throw new Error("Review is not bound to the current session and device. Review again.");
    }
    if (!sessionId) throw new Error("Active session identifier is missing. Review again.");
    const applied = await interactiveControlApply(
      deviceId, phase("Submitting command"), {
        expected_review_id: review.review_id,
        expected_session_id: sessionId,
      });
    if (!sameContext()) return;
    if (!applyControlResult(applied, {deviceId, generation})) return;
    verifiedOutcome = applied.request_status === "success" &&
      applied.readback?.match === true;
    if (applied.outcome_unknown) {
      setControlMessage(`Transmission uncertain — verification required · ${applied.status || label}`, "error");
    } else if (applied.result_classification === "readback_mismatch") {
      setControlMessage("Command failed — acknowledged but readback differs; verification required. No automatic retry.", "error");
    } else if (applied.request_status !== "success" &&
        ["communication_failure", "inverter_rejection"].includes(applied.result_classification)) {
      setControlMessage(`Command failed — ${applied.error_category || applied.status}. No automatic retry.`, "error");
    } else if (applied.physical_transmission && applied.readback?.match !== true) {
      setControlMessage("Readback unverified — verification required. No automatic retry.", "error");
    } else if (applied.request_status === "success" && applied.physical_transmission === true) {
      clearScheduleDrafts();
      state.modeDraft = null;
      if (values && ["reactive_power_setpoint_raw",
                     "power_factor_setpoint_raw",
                     "active_export_limit_raw",
                     "active_import_limit_raw"].some(key =>
        Object.prototype.hasOwnProperty.call(values, key))) {
        state.remoteDraftValue = null;
        state.commissioningRemoteDraftValue = null;
      }
      if (values && ["feed_in_limitation_mode",
                     "feed_in_power_limit_w"].some(key =>
        Object.prototype.hasOwnProperty.call(values, key))) {
        state.feedInDraftMode = null;
        state.feedInDraftPower = null;
      }
      if (values && Object.prototype.hasOwnProperty.call(values, "remote_on_off")) {
        state.remoteOnOffDraft = null;
      }
      if (values && (Object.prototype.hasOwnProperty.call(values, "peak_shaving_threshold_1_w") ||
          Object.prototype.hasOwnProperty.call(values, "peak_shaving_threshold_2_w"))) {
        state.peakShavingDrafts = {peak_shaving_threshold_1_w: null,
                                   peak_shaving_threshold_2_w: null};
      }
      const readback = applied.readback || {};
      const value = readback.decoded !== undefined ? readback.decoded : readback.value;
      setControlMessage(`${label} applied and verified · verified readback ` +
        `${describeReadbackValue(value)} · observed ${formatTimestamp(readback.observed_at)} · ` +
        `readback ${readback.match === true ? "verified" : "not verified"}`, "success");
    } else if (applied.request_status === "success") {
      setControlMessage(`${label} completed without physical transmission (${applied.status || "already original"}).`, "success");
    } else {
      setControlMessage((applied.status === "PHYSICAL_WRITE_FAILED" ? "Command failed — " : "Command refused — ") +
        conciseRefusal(label, applied), "error");
    }
  } catch (error) {
    if (sameContext()) setControlMessage(`Command response unavailable — verify outcome · ${error?.message || error}`, "error");
  } finally {
    window.dispatchEvent(new CustomEvent("ari:control-command-completed", {
      detail: {deviceId, verified: verifiedOutcome},
    }));
    finishOperation(deviceId);
  }
}

function peakUpdateBlock(payload) {
  const manual = payload.manual_research || {};
  const session = payload.session;
  const scopes = payload.physical_command?.authorization?.allowed_commands || [];
  const modes = scopes.find(s => s.kind === "operating_mode")?.allowed_values || [];
  if (!session?.session_id || !session.peak_restoration_classification?.startsWith("B_") ||
      !payload.peak_shaving_control?.physical_threshold_writes_available ||
      !modes.includes(0) || !modes.includes(4)) {
    return "Authorize persistent thresholds and Peak Shaving mode.";
  }
  const budget = manual.command_budget || manual.authorization;
  if (!(budget?.commands_available_for_experiments >= 3)) {
    return "Three experimental commands required, plus restoration reserve.";
  }
  return definitiveApplyBlock(payload, manual);
}

// Three independent reviewed commands. Never issue a compensating write
// after an error, even if a previous step was verified.
async function updateActivePeak(payload, limits) {
  const {deviceId, generation} = state;
  if (state.busy || !state.active || !deviceId || peakUpdateBlock(payload)) return;
  const sessionId = payload.session.session_id;
  const old = payload.session.current_verified_values;
  const keys = PEAK_SHAVING_FIELDS.map(spec => spec.key);
  if (old?.energy_storage_mode !== 4 || keys.some(k => !Number.isInteger(old[k]))) return;
  if (keys.every(k => limits[k] === old[k])) {
    setControlMessage("Thresholds unchanged. No write sent.", "info");
    render();
    return;
  }
  const [buy, sell] = keys.map(k => limits[k]);
  const previousBuy = old.peak_shaving_threshold_1_w;
  const previousSell = old.peak_shaving_threshold_2_w;
  const confirmed = await requestControlConfirmation({
    title: "Update persistent Peak Shaving thresholds?",
    eyebrow: "Persistent threshold update",
    actionLabel: "Save thresholds",
    cancelLabel: "Keep thresholds",
    tone: "warning",
    message: "Switch to Self-use, save import " + buy + " W and export " +
      sell + " W, verify both, then return to Peak Shaving. Limits persist " +
      "after Restore & finish. A failure can leave Self-use active.",
    table: {
      title: "Current verified settings vs destination after update",
      columns: ["Setting", "Current verified", "Destination"],
      rows: [
        {
          key: "energy_storage_mode", label: "Operating mode",
          values: ["Peak Shaving (4)",
            "Peak Shaving (4) · temporary Self-use during write"],
          changed: [false, true],
        },
        {
          key: "peak_shaving_threshold_1_w", label: "Import limit",
          values: [`${previousBuy} W`, `${buy} W`],
          changed: [false, previousBuy !== buy],
        },
        {
          key: "peak_shaving_threshold_2_w", label: "Export limit",
          values: [`${previousSell} W`, `${sell} W`],
          changed: [false, previousSell !== sell],
        },
      ],
    },
    steps: [
      "Switch to Self-use (0)",
      `Save persistent import ${buy} W / export ${sell} W`,
      "Return to Peak Shaving (4)",
    ],
    warnings: [
      "Thresholds are persistent NVM configuration and remain stored after Restore & finish.",
      "The sequence temporarily switches to Self-use; a failure can leave Self-use active.",
      "Three supervised commands are verified and read back in order; no automatic retry.",
    ],
    details: [
      "1. Switch to Self-use (mode 0) · register 0x1110/1 · words [0]",
      `2. Save persistent thresholds · register 0x1130/4 · words [0, ${buy}, 0, ${sell}]`,
      "3. Return to Peak Shaving (mode 4) · register 0x1110/1 · words [4]",
      "Each step is separately reviewed and verified; execution stops on failure or uncertainty.",
    ],
    detailsSummary: "Technical details — register sequence",
  });
  if (!confirmed) return;

  const steps = [
    ["Self-use", {energy_storage_mode: 0}, 0x1110, [0]],
    ["Save limits", limits, 0x1130, [0, buy, 0, sell]],
    ["Peak Shaving", {energy_storage_mode: 4}, 0x1110, [4]],
  ];
  state.busy = true;
  const phase = startOperation(deviceId, "Updating thresholds");
  const deadline = performance.now() + 30000;
  const expected = {...old};
  const active = () => state.active && state.deviceId === deviceId &&
    state.generation === generation && currentPayload()?.session?.session_id === sessionId;
  function check(result) {
    if (!active() || !result?.state ||
        result.state.device_id !== deviceId ||
        result.state?.session?.session_id !== sessionId) {
      throw new Error("Session or device changed.");
    }
    if (!applyControlResult(result, {deviceId, generation})) {
      throw new Error("Session or device changed.");
    }
    if (result.request_status !== "success" || result.outcome_unknown) {
      throw new Error(result.error_message || result.error_category || "Verify command outcome.");
    }
    const current = result.state.session.current_verified_values;
    if (["energy_storage_mode", ...keys].some(k => current?.[k] !== expected[k])) {
      throw new Error("Verified values changed.");
    }
  }
  let stage;
  let verified = false;
  try {
    for (const [index, [name, values, address, words]] of steps.entries()) {
      stage = `${index + 1}/3 ${name}`;
      setControlMessage(stage, "pending");
      render();
      if (!active()) throw new Error("Control workspace changed.");
      if (performance.now() > deadline) throw new Error("Update timed out.");
      check(await interactiveControlPropose(deviceId, values, phase(stage)));
      if (performance.now() > deadline) throw new Error("Update timed out.");
      const response = await interactiveControlReview(deviceId, phase(stage));
      check(response);
      const review = response.review;
      if (!review?.executable) throw new Error(reviewRefusalReason(response));
      const command = review.commands?.[0];
      if (!review.review_id || review.commands?.length !== 1 ||
          command.register_address !== address ||
          JSON.stringify(command.raw_encoded_words) !== JSON.stringify(words)) {
        throw new Error("Reviewed command differs from confirmed update.");
      }
      if (performance.now() > deadline) throw new Error("Update timed out.");
      const result = await interactiveControlApply(deviceId, phase(stage), {
        expected_review_id: review.review_id, expected_session_id: sessionId,
      });
      Object.assign(expected, values);
      check(result);
      if (result.physical_transmission !== true || result.readback?.match !== true ||
          result.readback.register_address !== address ||
          JSON.stringify(result.readback.raw_words) !== JSON.stringify(words)) {
        throw new Error("Readback unverified.");
      }
    }
    verified = true;
    state.modeDraft = null;
    for (const k of keys) state.peakShavingDrafts[k] = null;
    setControlMessage(`Peak Shaving verified · import ${buy} W · export ${sell} W`, "success");
  } catch (error) {
    if (state.deviceId === deviceId) {
      setControlMessage(`Stopped at ${stage} · ${error.message} Check mode and limits before Restore & finish.`, "error");
    }
  } finally {
    window.dispatchEvent(new CustomEvent("ari:control-command-completed", {
      detail: {deviceId, verified},
    }));
    finishOperation(deviceId);
  }
}

async function applyPeakShaving() {
  const payload = currentPayload();
  if (!payload) return;
  const peak = payload.peak_shaving_control || {};
  if (!peak.physical_threshold_writes_available) {
    setControlMessage("Peak Shaving thresholds not applied — threshold writes are " +
      "disabled pending operator approval and an exact restoration procedure. No write sent.", "error");
    render();
    return;
  }
  const values = {};
  for (const spec of PEAK_SHAVING_FIELDS) {
    const row = state.elements.peakRows?.[spec.key];
    const raw = row?.input?.value;
    const value = raw === "" || raw === null || raw === undefined ? NaN : Number(raw);
    if (!Number.isInteger(value) || value < 100 || value > 65535) {
      setControlMessage(`${spec.title} must be a whole number from 100 to 65535 W ` +
        "(both persistent thresholds are applied together).", "error");
      render();
      return;
    }
    values[spec.key] = value;
    state.peakShavingDrafts[spec.key] = value;
  }
  if (verifiedActualMode(payload, payload.manual_research) === 4) {
    return updateActivePeak(payload, values);
  }
  await runPhysicalSequence(values,
    `Persistent Peak Shaving Import limit ${values.peak_shaving_threshold_1_w} W / ` +
    `Export limit ${values.peak_shaving_threshold_2_w} W`);
}

function discardPendingChanges() {
  if (!state.active || state.busy) return;
  clearAllDrafts();
  setControlMessage("Changes discarded — displayed verified values restored; no write sent.", "info");
  render();
}

function applyPlanModalOptions(plan, payload) {
  const header = plan.steps.length > 1
    ? `Apply ${plan.steps.length} supervised commands in this order?`
    : "Apply this change?";
  const rows = plan.changes.map(item => {
    const from = formatPendingValue(item.from, item.unit);
    const to = formatPendingValue(item.to, item.unit);
    return {
      key: item.key, label: item.label,
      values: [from, to],
      changed: [false, String(item.from) !== String(item.to)],
    };
  });
  const table = rows.length ? {
    title: "Current verified settings vs destination after apply",
    columns: ["Setting", "Current verified", "Destination"],
    rows,
  } : null;
  const warnings = [];
  const peakStep = plan.steps.find(step => step.kind === "peak_shaving_thresholds");
  if (peakStep) {
    warnings.push("Peak Shaving thresholds are persistent and may remain stored after returning to Self-use.");
  }
  if (plan.steps.some(step => step.kind === "remote_on_off" &&
      Number(step.values.remote_on_off) === 0)) {
    warnings.push("Remote power off is an operational stop only, not electrical isolation; expected RemoteShutdown fault 162 may appear while stopped and must clear after restore.");
  }
  if (plan.steps.length > 1) {
    warnings.push("Each command is separately reviewed, verified and read back; execution stops immediately on failure or uncertainty.");
  }
  let transition = "";
  if (plan.modeChanged && plan.destination) {
    const current = plan.verifiedMode === null || plan.verifiedMode === undefined
      ? "unverified" : modeOperatorLabel(plan.verifiedMode);
    transition = `Operating-mode transition: ${current} → ` +
      operatingModeDestinationText(plan.destination) + ". ";
  }
  const details = plan.steps.map((step, index) => {
    const address = Number(step.address);
    const register = Number.isFinite(address)
      ? `0x${address.toString(16).padStart(4, "0")}` : "—";
    const width = step.width !== undefined ? `/${step.width}` : "";
    const values = step.values && typeof step.values === "object"
      ? Object.entries(step.values)
        .map(([key, value]) => `${key}=${value}`).join(", ") : "—";
    const words = Array.isArray(step.rawWords)
      ? ` · words [${step.rawWords.join(", ")}]` : "";
    return `${index + 1}. ${step.summary || step.label} · ` +
      `register ${register}${width} · values ${values}${words}`;
  });
  details.push("No automatic retry; each command is separately reviewed, " +
    "verified and read back.");
  return {
    title: header,
    eyebrow: "Apply pending changes",
    actionLabel: plan.steps.length > 1
      ? `Apply ${plan.steps.length} changes` : "Apply change",
    cancelLabel: "Cancel — no command sent",
    tone: plan.steps.some(step => step.kind === "remote_on_off" &&
      Number(step.values.remote_on_off) === 1) ? "danger" : "warning",
    message: transition +
      "Review the changed values and exact ordered steps before confirming. " +
      "No command is sent until you confirm.",
    table,
    steps: plan.steps.map(step => step.summary || step.label),
    warnings,
    details,
    detailsSummary: "Technical details — registers, values and raw words",
  };
}

async function executeApplyPlan(plan) {
  if (!state.active || !state.deviceId || state.busy) return;
  const payload = currentPayload();
  if (!payload?.session) return;
  const deviceId = state.deviceId;
  const generation = state.generation;
  const sessionId = payload.session.session_id;
  const originalMode = verifiedActualMode(payload, payload.manual_research);
  const steps = plan.steps;
  let verifiedSnapshot = {
    ...(payload.session.current_verified_values ||
        payload.session.original_values || {}),
  };
  state.busy = true;
  const phase = startOperation(deviceId, "Applying changes");
  const deadline = performance.now() + Math.max(45000, steps.length * 15000);
  let verified = false;
  let lastApplied = null;
  let currentStep = null;
  let currentIndex = -1;
  const active = () => state.active && state.deviceId === deviceId &&
    state.generation === generation &&
    currentPayload()?.session?.session_id === sessionId;
  function checkState(result) {
    if (!result) throw new Error("No response from the control API.");
    if (!result.state || result.state.device_id !== deviceId ||
        (result.state?.session?.session_id &&
         result.state.session.session_id !== sessionId)) {
      throw new Error("Session or device changed.");
    }
    if (!applyControlResult(result, {deviceId, generation})) {
      throw new Error("Control workspace changed.");
    }
  }
  try {
    for (let index = 0; index < steps.length; index += 1) {
      const step = steps[index];
      currentStep = step;
      currentIndex = index;
      const stage = steps.length > 1
        ? `${index + 1}/${steps.length} ${step.label}` : step.label;
      setControlMessage(`${stage}…`, "pending");
      render();
      if (!active()) throw new Error("Control workspace changed.");
      if (performance.now() > deadline) throw new Error("Apply timed out.");
      const proposalValues = stepProposalValues(currentPayload(), step,
        verifiedSnapshot);
      const proposed = await interactiveControlPropose(
        deviceId, proposalValues, phase(stage));
      checkState(proposed);
      if (proposed.request_status !== "success") {
        throw new Error(proposed.error_message || proposed.error_category ||
          "Proposal validation failed.");
      }
      if (performance.now() > deadline) throw new Error("Apply timed out.");
      const reviewed = await interactiveControlReview(deviceId, phase(stage));
      checkState(reviewed);
      if (reviewed.request_status !== "success") {
        throw new Error(reviewed.error_message || reviewed.error_category ||
          "Command review failed.");
      }
      const review = reviewed.review;
      if (!review?.executable) throw new Error(reviewRefusalReason(reviewed));
      const commands = review.commands || [];
      const executableCommands = commands.filter(item => item.executable === true);
      if (executableCommands.length !== 1) {
        throw new Error("Review did not resolve to one exact executable command.");
      }
      const command = executableCommands[0];
      if (!review.review_id ||
          command.register_address !== step.address ||
          (step.width !== undefined && command.register_width !== step.width)) {
        throw new Error("Reviewed command differs from the planned command.");
      }
      if (step.rawWords &&
          JSON.stringify(command.raw_encoded_words) !== JSON.stringify(step.rawWords)) {
        throw new Error("Reviewed command encoding differs from the planned values.");
      }
      if (performance.now() > deadline) throw new Error("Apply timed out.");
      const applied = await interactiveControlApply(deviceId, phase(stage), {
        expected_review_id: review.review_id, expected_session_id: sessionId,
      });
      if (!applied) throw new Error("No apply response from the control API.");
      if (!active() || !applied.state ||
          applied.state.device_id !== deviceId ||
          (applied.state?.session?.session_id &&
           applied.state.session.session_id !== sessionId)) {
        throw new Error("Session or device changed.");
      }
      if (!applyControlResult(applied, {deviceId, generation})) {
        throw new Error("Control workspace changed.");
      }
      if (applied.outcome_unknown) {
        throw new Error("Transmission uncertain — verification required.");
      }
      if (applied.request_status !== "success") {
        const reason = applied.error_message || applied.error_category ||
          applied.status || "failure";
        if (["communication_failure", "inverter_rejection"].includes(
            applied.result_classification)) {
          throw new Error(`Command failed — ${reason}. No automatic retry.`);
        }
        if (applied.error_category === "review_changed" ||
            /review changed/i.test(String(reason))) {
          throw new Error(String(reason));
        }
        throw new Error(conciseRefusal(step.label, applied)
          .replace(/^.*? — /, "").replace(/ No write sent\.$/, ""));
      }
      if (applied.result_classification === "readback_mismatch") {
        throw new Error("Acknowledged but readback differs; verification required. No automatic retry.");
      }
      const readback = applied.readback || {};
      if (applied.physical_transmission !== true &&
          !["ALREADY_ORIGINAL_NO_WRITE", "ALREADY_ORIGINAL"].includes(applied.status)) {
        throw new Error("No physical transmission occurred for the planned change.");
      }
      if (applied.physical_transmission === true && readback.match !== true) {
        throw new Error("Readback unverified — verification required. No automatic retry.");
      }
      if (readback.register_address !== undefined &&
          readback.register_address !== step.address) {
        throw new Error("Readback address differs from the planned command.");
      }
      if (step.rawWords && Array.isArray(readback.raw_words) &&
          JSON.stringify(readback.raw_words) !== JSON.stringify(step.rawWords)) {
        throw new Error("Readback words differ from the planned values.");
      }
      const appliedVerified = applied.state?.session?.current_verified_values;
      if (appliedVerified && typeof appliedVerified === "object") {
        verifiedSnapshot = {...verifiedSnapshot, ...appliedVerified};
      }
      for (const [key, value] of Object.entries(step.values || {})) {
        if (value !== null && value !== undefined && Number.isInteger(value)) {
          verifiedSnapshot[key] = value;
        }
      }
      lastApplied = applied;
    }
    verified = true;
    clearAllDrafts();
    const lastReadback = lastApplied?.readback || {};
    const lastValue = lastReadback.decoded !== undefined
      ? lastReadback.decoded : lastReadback.value;
    const peakStep = steps.find(step => step.kind === "peak_shaving_thresholds");
    if (steps.length > 1 && plan.peakChanged && peakStep &&
        Number(originalMode) === 4 && plan.selectedMode === 4) {
      setControlMessage(`Peak Shaving verified · import ` +
        `${peakStep.values.peak_shaving_threshold_1_w} W · export ` +
        `${peakStep.values.peak_shaving_threshold_2_w} W`, "success");
    } else if (steps.length === 1) {
      setControlMessage(`${steps[0].label} applied and verified · verified readback ` +
        `${describeReadbackValue(lastValue)} · observed ` +
        `${formatTimestamp(lastReadback.observed_at)} · readback ` +
        `${lastReadback.match === true ? "verified" : "not verified"}`, "success");
    } else {
      setControlMessage(`Applied ${steps.length} changes and verified · ` +
        steps.map(step => step.label).join(" → "), "success");
    }
  } catch (error) {
    if (state.deviceId === deviceId) {
      const detail = error?.message || String(error);
      const prefix = steps.length > 1 && currentStep
        ? `Stopped at ${currentIndex + 1}/${steps.length} ${currentStep.label}`
        : `Command refused — ${currentStep?.label || "Apply"} not applied`;
      let text = `${prefix} · ${detail}`;
      if (steps.length > 1 && !/Restore & finish|No write sent|No automatic retry|verification required/i.test(detail)) {
        text += " Check mode and limits before Restore & finish.";
      }
      setControlMessage(text, "error");
    }
  } finally {
    window.dispatchEvent(new CustomEvent("ari:control-command-completed", {
      detail: {deviceId, verified},
    }));
    finishOperation(deviceId);
  }
}

async function applyPendingChanges() {
  if (!state.active || !state.deviceId || state.busy) return;
  const payload = currentPayload();
  if (!payload) return;
  const manual = payload.manual_research || {};
  const session = payload.session;
  const plan = computePendingPlan(payload, manual, session);
  if (!plan.hasChanges) {
    setControlMessage("No changes to apply.", "info");
    render();
    return;
  }
  if (plan.error) {
    setControlMessage(`Apply blocked — ${plan.error}`, "error");
    render();
    return;
  }
  const auth = manual.authorization || {};
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  const permissionBlock = definitiveApplyBlock(payload, manual);
  if (!payload.control_allowed || !session || !authorized || permissionBlock) {
    setControlMessage("Apply blocked — " +
      (permissionBlock || (!session ? "start an authorized session."
        : !authorized ? "authorization is missing, expired or not bound to this session."
          : payload.control_forbidden_reason || "control unavailable for this device.")), "error");
    render();
    return;
  }
  if (plan.steps.length > 1 || plan.modeChanged ||
      plan.steps.some(step => step.kind === "remote_on_off" &&
        Number(step.values.remote_on_off) === 0)) {
    const confirmed = await requestControlConfirmation(
      applyPlanModalOptions(plan, payload));
    if (!confirmed) {
      setControlMessage("Apply cancelled — no command sent.", "info");
      render();
      return;
    }
    if (!state.active || !state.deviceId || state.busy) return;
  }
  await executeApplyPlan(plan);
}

async function applyMode() {
  const e = state.elements;
  const value = state.modeDraft !== null ? state.modeDraft : Number(e.modeSelect.value);
  if (![0, 3, 4].includes(Number(value))) {
    setControlMessage("Mode rejected: select Self-use (0), Passive (3) or Peak Shaving (4).", "error");
    render();
    return;
  }
  const payload = currentPayload();
  const peak = payload?.peak_shaving_control || {};
  const session = payload?.session || {};
  const current = session.current_verified_values ||
    peak.current_verified || peak.actual || {};
  if (Number(value) === 4) {
    const configured = ["peak_shaving_threshold_1_w",
      "peak_shaving_threshold_2_w"].every(key => {
        const threshold = Number(current?.[key]);
        return Number.isInteger(threshold) && threshold >= 100 &&
          threshold <= 65535;
      });
    if (!configured) {
      setControlMessage(peakThresholdUnavailableReason(payload) ||
        "Apply threshold settings first.", "error");
      render();
      return;
    }
  }
  const values = {energy_storage_mode: Number(value)};
  // Mode Apply is an explicit single mode command. Hidden Peak Shaving
  // threshold edits from an earlier draft must not contaminate it; reset any
  // pending threshold proposal to its verified current value (proposal update
  // only, no threshold write). Explicit threshold changes use Apply persistent
  // settings first.
  const proposed = session.proposed_values || {};
  for (const key of ["peak_shaving_threshold_1_w",
    "peak_shaving_threshold_2_w"]) {
    const verifiedValue = Number(current?.[key]);
    const proposedValue = Number(proposed?.[key]);
    if (Number.isInteger(verifiedValue) && Number.isInteger(proposedValue) &&
        proposedValue !== verifiedValue) {
      values[key] = verifiedValue;
    }
  }
  const label = `Operating mode ${modeOperatorLabel(value)}`;
  await runPhysicalSequence(values, label);
}

function remoteBounds(payload, mode = state.remoteDraftMode) {
  const spec = remoteModeSpec(payload || {}, mode);
  return {min: spec.min, max: spec.max, scale: spec.scale, digits: spec.digits};
}

function nudgeRemote(steps) {
  const e = state.elements;
  const payload = currentPayload();
  const mode = validRemoteMode(state.remoteDraftMode);
  const spec = remoteModeSpec(payload || {}, mode);
  let current = state.remoteDraftValue;
  if (current === null || current === undefined) {
    const typed = Number(e.remoteValue?.value);
    current = Number.isFinite(typed) && e.remoteValue?.value !== ""
      ? typed : (remoteEngineeringValue(payload || {}, spec.key) ?? 0);
  }
  let next = Number((Number(current) + Number(steps) * spec.step).toFixed(6));
  next = Math.min(spec.max, Math.max(spec.min, next));
  state.remoteDraftValue = Number(next.toFixed(spec.digits));
  if (e.remoteValue) e.remoteValue.value =
    String(Number(Number(next).toFixed(spec.digits)));
  if (e.remoteSlider) e.remoteSlider.value = String(next);
  queueRender();
}

async function applyRemoteTarget(modeValue, rawEngineeringValue) {
  const payload = currentPayload();
  if (!payload) return;
  const mode = validRemoteMode(modeValue);
  const functionId = REMOTE_MODE_FUNCTIONS.find(([item]) => item === mode)?.[1];
  const status = functionOperatingStatus(payload, functionId);
  const spec = remoteModeSpec(payload, mode);
  if (["applicability_not_verified", "not_applicable", "unsupported"].includes(status)) {
    setControlMessage(`${spec.title} not applied — ` +
      (status === "applicability_not_verified"
        ? "not verified in the current operating mode"
        : status === "not_applicable"
          ? "not applicable in the current operating mode"
          : "unsupported by this device or firmware") +
      ". No write sent.", "error");
    render();
    return;
  }
  const engineeringValue = parseStrictNumber(rawEngineeringValue);
  if (engineeringValue === null) {
    setControlMessage(`${spec.title} is empty or invalid — enter a number.`, "error");
    render();
    return;
  }
  if (engineeringValue < spec.min - 1e-9 ||
      engineeringValue > spec.max + 1e-9) {
    setControlMessage(`${spec.title} must be within ${spec.min}..${spec.max} ${spec.unit}.`, "error");
    render();
    return;
  }
  const rawSteps = engineeringValue / spec.scale;
  if (Math.abs(rawSteps - Math.round(rawSteps)) > 1e-6) {
    setControlMessage(`${spec.title} resolution is ${spec.step} ${spec.unit} (one raw step); ` +
      `${engineeringValue} ${spec.unit} is not a valid ${spec.step} ${spec.unit} target.`, "error");
    render();
    return;
  }
  const values = buildRemoteProposal(payload, mode, engineeringValue);
  if (!values) {
    setControlMessage(`${spec.title} not applied — current setting could not be verified. No write sent.`, "error");
    render();
    return;
  }
  const labels = {reactive_q: "Reactive Q", power_factor: "Power factor",
    export_limit: "Active output limit", import_limit: "Active import limit"};
  await runPhysicalSequence(values, `${labels[mode]} ${engineeringValue} ${spec.unit}`);
}

async function applyRemotePower() {
  const e = state.elements;
  await applyRemoteTarget(state.remoteDraftMode, e.remoteValue.value);
}

async function applyCommissioningRemotePower() {
  const e = state.elements;
  await applyRemoteTarget(state.commissioningRemoteMode,
    e.commissioningRemoteValue.value);
}

async function applyFeedInLimit() {
  const payload = currentPayload();
  if (!payload) return;
  const e = state.elements;
  const status = functionOperatingStatus(payload, "feed_in_limit");
  if (["applicability_not_verified", "not_applicable", "unsupported"].includes(status)) {
    setControlMessage("Feed-in limit not applied — " +
      (status === "applicability_not_verified"
        ? "not verified in the current operating mode"
        : status === "not_applicable"
          ? "not applicable in the current operating mode"
          : "unsupported by this device or firmware") +
      ". No write sent.", "error");
    render();
    return;
  }
  const feedIn = payload.feed_in_limit_control || {};
  const feedInCapability = capabilityFunction(payload, "feed_in_limit") || {};
  const gatewayAvailable = (feedIn.gateway_capability_available ??
    feedInCapability.gateway_capability_available) === true;
  if (!gatewayAvailable) {
    setControlMessage("Feed-in limit not applied — Gateway support unavailable. No write sent.", "error");
    render();
    return;
  }
  if (!feedIn.available) {
    setControlMessage("Feed-in limit not applied — Authorization required. No write sent.", "error");
    render();
    return;
  }
  const bounds = feedIn.authorized_bounds || feedIn.bounds || {};
  const powerBounds = bounds.feed_in_power_limit_w || [0, 500];
  const mode = Number(e.feedInMode.value);
  const power = Number(e.feedInPower.value);
  if (![0, 1].includes(mode)) {
    setControlMessage("Feed-in limitation mode must be 0 (disabled) or 1 (default feed-in/anti-backflow).", "error");
    render();
    return;
  }
  if (!Number.isInteger(power) || power < Number(powerBounds[0]) ||
      power > Number(powerBounds[1]) || power % 100 !== 0) {
    setControlMessage(`Feed-in power limit must be a multiple of 100 W within ` +
      `${powerBounds[0]}..${powerBounds[1]} W.`, "error");
    render();
    return;
  }
  state.feedInDraftMode = mode;
  state.feedInDraftPower = power;
  await runPhysicalSequence({
    feed_in_limitation_mode: mode,
    feed_in_power_limit_w: power,
  }, `Feed-in limit mode ${mode} · ${power} W`);
}

async function applyRemoteOnOff() {
  const payload = currentPayload();
  if (!payload) return;
  const e = state.elements;
  const status = functionOperatingStatus(payload, "remote_on_off");
  if (["applicability_not_verified", "not_applicable", "unsupported"].includes(status)) {
    setControlMessage("Remote on/off not applied — " +
      (status === "applicability_not_verified"
        ? "not verified in the current operating mode"
        : status === "not_applicable"
          ? "not applicable in the current operating mode"
          : "unsupported by this device or firmware") +
      ". No write sent.", "error");
    render();
    return;
  }
  const control = payload.remote_on_off_control || {};
  const capability = capabilityFunction(payload, "remote_on_off") || {};
  const gatewayAvailable = (control.gateway_capability_available ??
    capability.gateway_capability_available) === true;
  if (!gatewayAvailable) {
    setControlMessage("Remote on/off not applied — Gateway support unavailable. No write sent.", "error");
    render();
    return;
  }
  if (!control.available) {
    setControlMessage("Remote on/off not applied — Authorization required. No write sent.", "error");
    render();
    return;
  }
  const value = Number(e.remoteOnOffSelect?.value);
  if (![0, 1].includes(value)) {
    setControlMessage("Remote on/off value must be 0 (power off) or 1 (power on).", "error");
    render();
    return;
  }
  state.remoteOnOffDraft = value;
  await runPhysicalSequence({remote_on_off: value},
    value === 0 ? "Remote power off (0)" : "Remote power on (1)");
}

async function applyExtendedSchedule() {
  const payload = currentPayload();
  if (!payload) return;
  const manual = payload?.manual_research || {};
  const session = payload?.session || null;
  const control = manual?.extended_schedule_control || {};
  if (!control.available) {
    setControlMessage("Extended 10-word scheduling requires an explicit 0x1187/10 authorization scope.", "error");
    render();
    return;
  }
  const scheduleValues = scheduleControlValues(payload, manual, session);
  const reason = scheduleApplyReason(payload, manual, session, scheduleValues);
  if (reason) {
    setControlMessage(reason, "error");
    render();
    return;
  }
  const merged = {...scheduleValues};
  const bounds = control.authorized_bounds || control.bounds || {};
  const source = session?.current_verified_values || control.current_verified || {};
  for (const spec of EXTENDED_SCHEDULE_FIELDS) {
    const allowed = Array.isArray(bounds[spec.key])
      ? bounds[spec.key] : [-500, 500];
    const raw = state.extendedDrafts[spec.key] !== null
      ? state.extendedDrafts[spec.key] : Number(source?.[spec.key] ?? 0);
    if (!Number.isInteger(raw) || raw < Number(allowed[0]) || raw > Number(allowed[1])) {
      setControlMessage(`${spec.title} must be an integer within ${allowed[0]}..${allowed[1]} W.`, "error");
      render();
      return;
    }
    merged[spec.key] = raw;
  }
  const label = "Extended schedule " + [
    `Grid power target ${merged.gdes_w} W`,
    `Battery minimum ${merged.blo_w} W`,
    `Maximum battery charging power ${merged.bup_w} W`,
    `Allowed feed-in power ${merged.allowed_feed_in_w} W`,
    `Allowed grid import power ${merged.allowed_grid_import_w} W`,
  ].join(", ");
  await runPhysicalSequence(merged, label);
}

async function applyBup() {
  const payload = currentPayload();
  const manual = payload?.manual_research || {};
  const session = payload?.session || null;
  const values = scheduleControlValues(payload, manual, session);
  const reason = scheduleApplyReason(payload, manual, session, values);
  if (reason) {
    setControlMessage(reason, "error");
    render();
    return;
  }
  const current = scheduleVerifiedValues(payload, manual, session);
  const label = scheduleChangeLabel(values, current);
  await runPhysicalSequence({
    gdes_w: values.gdes_w,
    blo_w: values.blo_w,
    bup_w: values.bup_w,
  }, label);
}

async function restoreAndFinish() {
  if (!state.active || !state.deviceId || state.busy) return;
  const e = state.elements;
  const deviceId = state.deviceId;
  const generation = state.generation;
  const sameContext = () => isCurrent(deviceId, generation);
  const manual = currentPayload()?.manual_research || {};
  const restoration = manual.restoration || {};
  if (restoration.required && manual.restoration_renewal_available) {
    state.authDialogOpen = true;
    state.authDialogDismissed = false;
    e.authorizeAck.checked = false;
    setControlMessage("Experimental authorization is expired, exhausted or unavailable, " +
      "but the inverter still differs from the original captured settings. " +
      "Confirm on-site presence, independent shutdown readiness and explicit " +
      "restoration authorization to proceed. No experimental changes are allowed.", "error");
    render();
    return;
  }
  state.busy = true;
  setControlMessage("Restore and finish: restoring original configuration…", "pending");
  const phase = startOperation(deviceId, "Preparing restoration");
  render();
  try {
    const reconciled = Boolean(state.control?.session?.recovery_requires_reconciliation);
    let restored = reconciled && !restoration.required
      ? await interactiveControlReconcile(deviceId, phase("Requesting reconciliation"))
      : await interactiveControlRestore(deviceId, phase("Preparing restoration"));
    if (!sameContext()) return;
    if (!applyControlResult(restored, {deviceId, generation})) return;
    window.dispatchEvent(new CustomEvent("ari:control-command-completed", {
      detail: {deviceId, verified: restored.restoration_verified === true},
    }));
    if (restored.request_status !== "success" ||
        !(restored.restoration_verified === true || restored.status === "ALREADY_ORIGINAL_NO_WRITE")) {
      if (restored.status === "REFUSED_GATEWAY_UNAVAILABLE" ||
          restored.error_category === "gateway_status_unavailable") {
        const blockers = (restored.blockers || []).map(item => item.code).filter(Boolean);
        setControlMessage("Restore deferred: gateway status temporarily unavailable — " +
          "authorization was not rejected and no restoration write was transmitted. " +
          "Session remains active; retry Restore & finish when the gateway is reachable" +
          (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "") + ".", "warning");
        return;
      }
      if (restored.status === "REFUSED_AUTHORIZATION_INVALID" &&
          currentPayload()?.manual_research?.restoration_renewal_available) {
        state.authDialogOpen = true;
        state.authDialogDismissed = false;
        e.authorizeAck.checked = false;
        setControlMessage("Experimental authorization expired or unavailable. " +
          "Confirm restoration-only authorization to restore the exact captured " +
          "original settings and finish. Experimental changes remain disabled.", "error");
        return;
      }
      const reason = blockerReasonText(restored.blockers) ||
        restored.error_category || restored.status || "failure";
      setControlMessage((restored.outcome_unknown ? "Transmission uncertain — verification required · " : "") +
        `Restoration incomplete — ${reason}. Session remains active; verify readback before retrying.`, "error");
      return;
    }
    if (state.control?.session?.recovery_requires_reconciliation) {
      restored = await interactiveControlReconcile(deviceId, phase("Requesting reconciliation"));
      if (!sameContext()) return;
      if (!applyControlResult(restored, {deviceId, generation})) return;
      if (restored.request_status !== "success" ||
          restored.restoration_verified !== true) {
        setControlMessage("Restoration verified, but fresh read-only reconciliation " +
          `did not confirm the original configuration: ${restored.error_category || restored.status || "failure"}`, "error");
        return;
      }
    }
    const ended = await interactiveControlEnd(deviceId, {revoke_authorization: true},
      phase("Requesting session closure"));
    if (!sameContext()) return;
    if (!applyControlResult(ended, {deviceId, generation})) return;
    if (ended.request_status !== "success") {
      setControlMessage(`Restoration verified but session end refused: ${ended.error_message || ended.error_category || ended.status || "failure"}`, "error");
      return;
    }
    clearAllDrafts();
    state.remoteDraftMode = "reactive_q";
    state.remoteDraftValue = null;
    state.remoteModeDirty = false;
    state.remoteInputsInitialized = false;
    state.commissioningRemoteMode = "power_factor";
    state.commissioningRemoteDraftValue = null;
    state.samples = [];
    state.lastSampleKey = null;
    state.eventSignature = null;
    state.authFormInitialized = false;
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    e.authorizeAck.checked = false;
    setControlMessage((restored.persistent_thresholds_retained
      ? `Original operating mode restored and verified; configured persistent Peak Shaving thresholds retained under accepted classification B (${restored.status}); session finished and authorization removed.`
      : `Original configuration restored and verified (${restored.status}); session finished and authorization removed.`) +
      (ended.authorization_revoked ? "" : " · authorization file was already absent."), "success");
  } catch (error) {
    if (sameContext()) setControlMessage(`Restoration response unavailable — verify outcome · ${error?.message || error}`, "error");
    window.dispatchEvent(new CustomEvent("ari:control-command-completed", {
      detail: {deviceId, verified: false},
    }));
  } finally {
    finishOperation(deviceId);
  }
}

async function saveResearchEnvelope(recaptureBaseline) {
  if (!state.active || !state.deviceId || state.busy) return;
  const payload = {};
  for (const [key, input] of Object.entries(state.elements.criteriaInputs || {})) {
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      setControlMessage(`Grid-import criteria rejected: ${key} must be finite.`, "error");
      render();
      return;
    }
    payload[key] = value;
  }
  if (recaptureBaseline) payload.recapture_baseline = true;
  const result = await runAction(recaptureBaseline ? "Recapture baseline" : "Update criteria",
    deviceId => interactiveControlResearchEnvelope(deviceId, payload));
  if (result?.request_status === "success") {
    state.criteriaDirty = false;
    const envelope = result.envelope || {};
    setControlMessage(recaptureBaseline
      ? `Research baseline recaptured (${formatSeconds(envelope.baseline_window_duration_s)}, ` +
        `${envelope.baseline_sample_count ?? "—"} samples) and bounded criteria updated.`
      : "Bounded experimental grid-import criteria updated; breach history reset.", "success");
  } else if (result) {
    setControlMessage(`Criteria update refused: ${result.error_message || result.error_category || "invalid request"}`, "error");
  }
  if (state.active && state.deviceId) render();
}

function onMeasurementCycle(event) {
  const deviceId = event?.detail?.device_id;
  if (!state.active || !deviceId || deviceId !== state.deviceId) return;
  if (state.timers.measurement !== null) return;
  state.timers.measurement = setTimeout(() => {
    state.timers.measurement = null;
    if (!state.active || !state.deviceId || state.deviceId !== deviceId) return;
    if (state.inFlight) {
      onMeasurementCycle(event);
      return;
    }
    refresh();
  }, 25);
}

function closeEmsTransfer() {
  state.emsTransfer.open = false;
  state.emsTransfer.loading = false;
  state.emsTransfer.busy = false;
  state.emsTransfer.error = "";
  if (state.elements?.emsTransferModal) state.elements.emsTransferModal.hidden = true;
  render();
}

function transferHumanError(error, fallback) {
  const message = typeof error?.message === "string" ? error.message.trim() : "";
  if (!message || message.includes("{") || message.includes("}") ||
      /^HTTP \d+/i.test(message) || /^\d{3}\s/i.test(message)) {
    return fallback;
  }
  return message;
}

function transferBlockerMessages(preview) {
  if (Array.isArray(preview?.blocker_messages) &&
      preview.blocker_messages.length) {
    return [...new Set(preview.blocker_messages.map(item => String(item)))];
  }
  const map = code => {
    const text = String(code || "");
    if (text.startsWith("stale_evidence_")) {
      return "Some verified settings are stale. Refresh the preview and try again.";
    }
    if (text.startsWith("missing_evidence_") || text.startsWith("invalid_value_") ||
        text.startsWith("missing_raw_words_") || text.startsWith("raw_word_value_mismatch_") ||
        text.startsWith("missing_timestamp_") || text.startsWith("unverified_evidence_kind_")) {
      return "Fresh verified readback is required for all six settings.";
    }
    if (text.startsWith("configuration_rejected")) {
      return "Settings are outside the reviewed Fixed Passive bounds.";
    }
    if (text === "mode_not_fixed_passive") {
      return "Manual operating mode is not Fixed Passive (mode 3).";
    }
    if (text === "timeout_action_incompatible") {
      return "Command timeout and Timeout action must both be 0 for Fixed Passive.";
    }
    if (text === "uncertain_physical_writes_present") {
      return "Unresolved physical writes must be reconciled before transfer.";
    }
    if (text === "unsupported_transfer_device" ||
        text === "transfer_device_capability_mismatch") {
      return "Transfer is supported only for the selected reviewed inverter configuration.";
    }
    if (text === "device_identity_mismatch") {
      return "Selected inverter identity does not match its reviewed firmware/protocol profile.";
    }
    if (text === "device_control_disabled") {
      return "Control is disabled for this inverter in configuration.";
    }
    if (text.startsWith("device_capability_not_commissioned_") ||
        text.startsWith("firmware_capability_missing_") ||
        text.startsWith("firmware_capability_unavailable_")) {
      return "This inverter is not configured for the required Passive settings capability.";
    }
    if (text === "firmware_command_profile_unverified") {
      return "The selected inverter firmware/profile is not verified for Passive settings.";
    }
    if (text.startsWith("capability_mask_unsupported_")) {
      return "The inverter capability mask does not report the required Passive registers.";
    }
    if (text === "ems_controller_device_mismatch") {
      return "EMS Controller is configured for a different inverter; no profile change was made.";
    }
    if (text === "ems_controller_profile_mismatch") {
      return "EMS Controller profile does not match Fixed Passive; no profile change was made.";
    }
    if (text === "ems_controller_configuration_auth_unavailable") {
      return "EMS Controller configuration authorization is not available for this inverter.";
    }
    if (text === "ems_controller_not_configured") {
      return "EMS Controller is not configured for this Viewer.";
    }
    if (text === "ems_controller_offline") {
      return "EMS Controller is offline. No profile change was made.";
    }
    if (text === "candidate_changed_or_stale") {
      return "Settings changed after this preview. Review the refreshed settings before confirming.";
    }
    return "Transfer is unavailable until the preview is valid.";
  };
  return [...new Set((preview?.blockers || []).map(map))];
}

async function openEmsTransfer() {
  if (!state.deviceId) {
    state.deviceId = state.selectedDevice ||
      document.getElementById("device-select")?.value || null;
  }
  if (!state.deviceId) return;
  if (!state.active) await loadControlWorkspace(state.deviceId);
  state.emsTransfer = {
    open: true, loading: true, busy: false, preview: null,
    result: null, error: "",
  };
  if (state.elements?.emsTransferModal) state.elements.emsTransferModal.hidden = false;
  renderEmsTransferModal();
  try {
    state.emsTransfer.preview = await interactiveControlEmsTransferPreview(state.deviceId);
  } catch (error) {
    state.emsTransfer.error = transferHumanError(
      error, "Transfer preview could not be loaded. Please try again.");
  } finally {
    state.emsTransfer.loading = false;
    renderEmsTransferModal();
  }
}

async function refreshEmsTransferPreview() {
  if (!state.deviceId || state.emsTransfer.busy) return;
  state.emsTransfer.loading = true;
  state.emsTransfer.result = null;
  state.emsTransfer.error = "";
  renderEmsTransferModal();
  try {
    state.emsTransfer.preview = await interactiveControlEmsTransferPreview(state.deviceId);
  } catch (error) {
    state.emsTransfer.error = transferHumanError(
      error, "Transfer preview could not be refreshed. Please try again.");
  } finally {
    state.emsTransfer.loading = false;
    renderEmsTransferModal();
  }
}

async function confirmEmsTransfer() {
  const preview = state.emsTransfer.preview;
  if (!preview?.ready || !preview?.candidate?.digest || state.emsTransfer.busy) return;
  state.emsTransfer.busy = true;
  state.emsTransfer.error = "";
  state.emsTransfer.result = null;
  renderEmsTransferModal();
  try {
    const result = await interactiveControlEmsTransfer(state.deviceId, {
      confirm: true, digest: preview.candidate.digest,
    });
    if (!result?.transferred || !result?.readback?.verified) {
      throw new Error(transferHumanError(
        {message: result?.error?.message},
        "Transfer could not be verified. Please review the settings and try again."));
    }
    state.emsTransfer.result = result;
    const noChange = Boolean(result.no_change || result.transfer?.no_change);
    setControlMessage(noChange
      ? "Verified manual settings already match the stored EMS profile — no change made; no inverter command sent."
      : "Stored EMS profile updated and verified — previous profile preserved; no inverter command sent.", "success");
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
    refresh().catch(console.error);
  } catch (error) {
    state.emsTransfer.error = transferHumanError(
      error, "Transfer could not be completed. Please review the settings and try again.");
  } finally {
    state.emsTransfer.busy = false;
    renderEmsTransferModal();
  }
}

function emsProfileValue(key, value) {
  if (key === "mode") return modeOperatorLabel(value);
  if (key === "timeout_s") return value === null || value === undefined ? "—" : `${value} s`;
  if (key === "timeout_action") return value === null || value === undefined ? "—" : String(value);
  return value === null || value === undefined ? "—" : `${value} W`;
}

function renderEmsTransferModal() {
  const host = state.elements?.emsTransferBody;
  if (!host || !state.elements?.emsTransferModal) return;
  state.elements.emsTransferModal.hidden = !state.emsTransfer.open;
  if (!state.emsTransfer.open) return;
  const modal = state.elements.emsTransferModal;
  if (!modal.contains(document.activeElement)) {
    window.setTimeout(() => {
      if (!modal.hidden && !modal.contains(document.activeElement))
        focusControlModal(modal, "#control-ems-transfer-close");
    }, 0);
  }
  const closeButton = state.elements.emsTransferClose;
  if (closeButton) closeButton.disabled = Boolean(state.emsTransfer.busy);
  host.replaceChildren();
  const transfer = state.emsTransfer;
  const preview = transfer.preview;
  const result = transfer.result;

  if (transfer.loading) {
    const loading = el("p", {className: "control-note"}, "Checking verified settings…");
    applyMessageSeverity(loading, "pending");
    host.append(loading);
    return;
  }
  if (result?.transferred) {
    const noChange = Boolean(result.no_change || result.transfer?.no_change);
    const readTime = result.readback?.read_back_at
      ? formatTimestamp(result.readback.read_back_at) : "";
    const success = el("p", {className: "control-note control-transfer-success"},
      noChange
        ? `Already matches the stored EMS profile — verified; no change needed${readTime ? ` · ${readTime}` : ""} · no inverter command sent · restoration unchanged.`
        : `Stored EMS profile updated and verified · Previous profile preserved for rollback${readTime ? ` · ${readTime}` : ""} · no inverter command sent · restoration unchanged · control authority unchanged.`);
    applyMessageSeverity(success, "success");
    host.append(success);
    const actions = el("div", {className: "control-modal-footer"});
    const close = el("button", {type: "button", className: "control-primary",
      id: "control-ems-transfer-done"}, "Done");
    close.addEventListener("click", closeEmsTransfer);
    actions.append(close);
    host.append(actions);
    return;
  }
  if (transfer.error) {
    const errorNode = el("p", {className: "control-transfer-error", role: "alert"},
      transfer.error);
    applyMessageSeverity(errorNode, "error");
    host.append(errorNode);
  }
  if (!preview) {
    const actions = el("div", {className: "control-modal-footer"});
    const cancel = el("button", {type: "button",
      id: "control-ems-transfer-cancel"}, "Cancel");
    cancel.addEventListener("click", closeEmsTransfer);
    const recapture = el("button", {type: "button", className: "control-primary",
      id: "control-ems-transfer-recapture"}, "Load preview");
    recapture.addEventListener("click", () => refreshEmsTransferPreview().catch(console.error));
    actions.append(cancel, recapture);
    host.append(actions);
    return;
  }
  const candidate = preview.candidate || {};
  const blockers = transferBlockerMessages(preview);
  const evidence = candidate.evidence || {};
  const existing = preview.existing_profile || {};
  const proposed = preview.proposed_profile || candidate.values || candidate.partial_values || {};
  const fields = [
    ["mode", "Operating mode"], ["gdes_w", "Grid power target"],
    ["blo_w", "Battery minimum"], ["bup_w", "Maximum battery charging power"],
    ["timeout_s", "Command timeout"], ["timeout_action", "Timeout action"],
  ];
  const identical = preview.no_change || fields.every(
    ([key]) => (existing?.[key] ?? null) === (proposed?.[key] ?? null));
  if (blockers.length) {
    const blockerNode = el("p", {className: "control-transfer-error", role: "alert"},
      blockers.join(" "));
    applyMessageSeverity(blockerNode, "error");
    host.append(blockerNode);
  }
  const previewNote = el("p", {className: "control-note"},
    !preview.ems?.online
      ? "EMS Controller offline."
      : identical
        ? "Already matches the stored EMS profile — no transfer is needed."
        : "Confirm to update EMS shadow reference.");
  applyMessageSeverity(previewNote, !preview.ems?.online ? "error" : "info");
  host.append(previewNote);
  const table = el("div", {
    className: "control-transfer-table control-modal-table", role: "table",
    "aria-label": "Existing EMS profile versus proposed verified manual settings",
  });
  const caption = el("div", {
    className: "control-modal-table-title", role: "caption",
  }, "Existing EMS stored profile vs proposed verified manual settings");
  table.append(caption);
  const head = el("div", {
    className: "control-transfer-row control-transfer-head", role: "row",
  });
  for (const label of ["Setting", "Existing EMS stored", "Proposed manual"]) {
    head.append(el("span", {role: "columnheader"}, label));
  }
  table.append(head);
  for (const [key, label] of fields) {
    const changed = (existing?.[key] ?? null) !== (proposed?.[key] ?? null);
    const row = el("div", {
      className: "control-transfer-row" + (changed ? " is-changed" : ""),
      role: "row",
    });
    row.append(
      el("span", {className: "control-transfer-label", role: "rowheader"}, label),
      el("strong", {className: changed ? "control-transfer-changed" : "",
        role: "cell"}, emsProfileValue(key, existing?.[key])),
      el("strong", {className: changed ? "control-transfer-changed" : "",
        role: "cell"}, emsProfileValue(key, proposed?.[key])));
    table.append(row);
  }
  host.append(table);
  host.append(el("p", {className: "control-note"},
    "Fresh verified persisted settings only; pending drafts are not copied. " +
    "Saving does not write inverter registers, activate EMS or change control " +
    "authority; no inverter command is sent. " +
    (candidate.active_manual_session
      ? "Manual session active · restoration unchanged · shadow reference only."
      : "Restoration unchanged · shadow reference only.")));
  const evidenceDetails = el("details", {
    className: "control-transfer-evidence control-modal-technical",
    id: "control-ems-transfer-evidence",
  });
  evidenceDetails.append(el("summary", {}, "Evidence details"));
  const evidenceBody = el("div", {
    className: "control-transfer-evidence-body control-modal-technical-body",
  });
  const timeoutCompatible = Number(proposed.timeout_s) === 0 &&
    Number(proposed.timeout_action) === 0;
  evidenceBody.append(el("p", {className: "control-note"},
    `Verified FC03 readback · freshness limit ${candidate.max_age_s ?? "—"} s · ` +
    `Command timeout / Timeout action ${timeoutCompatible ? "0/0 compatible" : "incompatible"}`));
  evidenceBody.append(el("p", {className: "control-note"},
    "Raw fields: mode (0x1110/1), gdes_w (0x1187/2), blo_w (0x1189/2), " +
    "bup_w (0x118B/2), timeout_s, timeout_action"));
  if (candidate.digest) {
    evidenceBody.append(el("p", {className: "control-note"},
      `Preview digest: ${candidate.digest}`));
  }
  const evidenceList = el("ul", {className: "control-transfer-evidence-list"});
  for (const [key, label] of fields) {
    const item = evidence[key] || {};
    const raw = Array.isArray(item.raw_words) ? `[${item.raw_words.join(", ")}]` : "—";
    const age = item.age_s !== undefined ? `${item.age_s} s` : "—";
    evidenceList.append(el("li", {},
      `${label}: observed ${age} ago · raw words ${raw}`));
  }
  evidenceBody.append(evidenceList);
  if (preview.rollback_available) {
    evidenceBody.append(el("p", {className: "control-note"},
      "Previous stored profile remains available for rollback."));
  }
  evidenceDetails.append(evidenceBody);
  bindExpandable(evidenceDetails, "inverter-control:control-ems-transfer-evidence",
    {defaultOpen: false});
  host.append(evidenceDetails);
  const actions = el("div", {className: "control-modal-footer"});
  const confirmReason = preview.ready && !identical
    ? "Confirm transfer to EMS shadow reference"
    : (identical
      ? "Already matches the stored EMS profile — no transfer is needed."
      : (blockers.length
        ? `Blocked: ${blockers.join(" ")}`
        : "Blocked until fresh verified compatible settings and an online EMS controller are available"));
  const confirm = el("button", {type: "button", className: "control-primary",
    id: "control-ems-transfer-confirm",
    title: confirmReason},
    transfer.busy ? "Saving…" : "Save to EMS profile");
  confirm.disabled = Boolean(
    !preview.ready || transfer.busy || !candidate.digest || identical);
  confirm.addEventListener("click", () => confirmEmsTransfer().catch(console.error));
  const recapture = el("button", {type: "button",
    id: "control-ems-transfer-recapture"}, "Refresh preview");
  recapture.disabled = transfer.busy;
  recapture.addEventListener("click", () => refreshEmsTransferPreview().catch(console.error));
  const cancel = el("button", {type: "button", id: "control-ems-transfer-cancel"}, "Cancel");
  cancel.disabled = transfer.busy;
  cancel.addEventListener("click", closeEmsTransfer);
  actions.append(cancel, recapture, confirm);
  host.append(actions);
}

if (typeof window !== "undefined") {
  window.addEventListener("ari:control-progress", receiveProgress);
  window.addEventListener("ari:progress-reset", () => {
    remoteOperations.clear();
    sequences.clear();
    updateTimer();
    if (state.active) queueRender();
  });
  window.addEventListener("ari:measurement-cycle", onMeasurementCycle);
  window.addEventListener("ari:baseline-change", () => queueRender());
  window.addEventListener("ari:control-proposal-transferred", event => {
    const detail = event?.detail || {};
    if (!state.active || !detail.deviceId || detail.deviceId !== state.deviceId) return;
    setControlMessage("Advisory values transferred into session proposed values — review and apply remain explicit manual actions (no transmission occurred).", "success");
    state.forceFullRefresh = true;
    refreshScheduler?.trigger({force: true}).catch(() => {});
  });
  window.addEventListener("ari:ems-transfer-open", () => {
    const panel = document.getElementById("inverter-control-panel");
    if (panel?.hidden) document.getElementById("control-open")?.click();
    window.setTimeout(() => openEmsTransfer().catch(console.error), 160);
  });
  window.addEventListener("ari:control-mode-transition", () => {
    if (!state.active) return;
    state.message = "";
    state.messageSeverity = "info";
    render();
  });
}

function ensureRefreshScheduler() {
  if (refreshScheduler) return refreshScheduler;
  refreshScheduler = createRefreshScheduler({
    intervalMs: REFRESH_MS,
    refresh: async ({signal, force}) => {
      const [manualResult, unifiedResult] = await Promise.all([
        refresh({signal, forceFull: force}),
        refreshUnifiedControl({signal, force: Boolean(force)}),
      ]);
      if (signal?.aborted) return;
      if (!manualResult || !unifiedResult) {
        throw new Error("Control refresh did not complete for all panels");
      }
    },
    shouldRun: () => state.active && !activeProgress(),
    onHidden: () => {
      if (state.controller) {
        state.controller.abort();
        state.controller = null;
      }
      state.inFlight = false;
    },
    onVisibleStart: () => {
      state.reconciling = true;
      state.forceFullRefresh = true;
      render();
    },
    onVisibleDone: () => {
      if (!state.reconciling) return;
      state.reconciling = false;
      render();
    },
  });
  return refreshScheduler;
}

export async function loadControlWorkspace(deviceId) {
  if (!state.host) {
    state.host = document.getElementById("control-body");
    if (!state.host) return;
  }
  const changed = state.deviceId !== deviceId;
  if (changed) resetWorkspaceForDevice(deviceId);
  setUnifiedControlDevice(deviceId);
  if (!state.mounted) mountSkeleton();
  state.active = true;
  setUnifiedControlActive(true);
  updateTimer();
  loadResponseWorkspace(deviceId).catch(console.error);
  if (changed) state.generation++;
  const scheduler = ensureRefreshScheduler();
  scheduler.start();
  if (changed || !state.fullLoaded) {
    render();
    await Promise.all([
      refresh({forceFull: true}),
      refreshUnifiedControl({force: true}),
    ]);
  } else {
    render();
    scheduler.trigger({force: true}).catch(() => {});
  }
}

export function pauseControlWorkspace() {
  if (!state.active && refreshScheduler === null && state.controller === null) return;
  state.active = false;
  state.busy = false;
  state.reconciling = false;
  pauseResponseWorkspace();
  pauseUnifiedControl();
  updateTimer();
  refreshScheduler?.stop();
  if (state.timers.measurement !== null) {
    clearTimeout(state.timers.measurement);
    state.timers.measurement = null;
  }
  if (state.controller) state.controller.abort();
  state.controller = null;
  state.inFlight = false;
  state.generation++;
}

export function setupInverterControl() {
  const button = document.getElementById("control-open");
  const panel = document.getElementById("inverter-control-panel");
  const close = document.getElementById("control-close");
  if (!button || !panel) return;
  window.addEventListener("ari:control-open-authorization", () => {
    state.authDialogOpen = true;
    state.authDialogDismissed = false;
    if (state.mounted && state.active) render();
  });
  setUnifiedRefreshTrigger(() => {
    if (!state.active) return Promise.resolve(false);
    if (refreshScheduler) return refreshScheduler.trigger({force: true});
    return refreshUnifiedControl({force: true});
  });
  const setOpen = async open => {
    panel.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    button.dataset.state = open ? "open" : "closed";
    if (open) {
      const deviceId = state.selectedDevice;
      if (deviceId) loadControlWorkspace(deviceId).catch(console.error);
    } else {
      pauseControlWorkspace();
    }
  };
  button.addEventListener("click", () => {
    setOpen(panel.hidden).catch(console.error);
  });
  close?.addEventListener("click", () => setOpen(false).catch(console.error));
  window.addEventListener("ari:selected-device", event => {
    const deviceId = event?.detail?.deviceId || null;
    if (!deviceId) return;
    setExpandableDevice(deviceId);
    state.selectedDevice = deviceId;
    updateControlDeviceLabels(deviceId);
    if (!panel.hidden) loadControlWorkspace(deviceId).catch(console.error);
  });
  // Initialize device from the current selector if already populated.
  const select = document.getElementById("device-select");
  if (select?.value) {
    state.selectedDevice = select.value;
    updateControlDeviceLabels(select.value);
  }
}

export async function loadControlTechnicalDiagnostics(deviceId, host) {
  if (!host) return;
  const details = document.createElement("details");
  details.className = "diagnostic-technical control-technical-diagnostics";
  const summary = document.createElement("summary");
  summary.textContent = "Inverter control technical diagnostics & audit";
  const pre = document.createElement("pre");
  pre.className = "control-pre";
  pre.textContent = "Loading inverter control diagnostics…";
  details.append(summary, pre);
  bindExpandable(details, "inverter-control:control-technical-diagnostics",
    {defaultOpen: false});
  host.append(details);
  try {
    const payload = await interactiveControlState(deviceId);
    const manual = payload.manual_research || {};
    const setup = manual.authorization_setup || {};
    const session = payload.session;
    const lines = [];
    lines.push(`Device: ${payload.device_id} · ${payload.device_name} · firmware ${payload.firmware || "—"} · protocol ${payload.protocol_version || "—"}`);
    lines.push(`Control allowed: ${payload.control_allowed}${payload.control_forbidden_reason ? " · " + payload.control_forbidden_reason : ""}`);
    lines.push(`Control capabilities: ${JSON.stringify(payload.control_capabilities || payload.capabilities || {})}`);
    lines.push(`Readiness: ${payload.readiness?.overall_status || "—"} · write authorized: ${payload.readiness?.physical_write_authorized}`);
    lines.push(`Readiness blockers: ${JSON.stringify(payload.readiness?.blockers || [])}`);
    lines.push(`Command readiness: ${JSON.stringify(payload.command_readiness || [])}`);
    lines.push(`Remote power control: ${JSON.stringify(payload.remote_power_control || {})}`);
    lines.push(`Feed-in limitation capability: ${JSON.stringify(setup.feed_in_limit || {})}`);
    lines.push(`Feed-in limitation control: ${JSON.stringify(payload.feed_in_limit_control || {})}`);
    lines.push(`Remote on/off capability: ${JSON.stringify(setup.remote_on_off || {})}`);
    lines.push(`Remote on/off control: ${JSON.stringify(payload.remote_on_off_control || {})}`);
    lines.push(`Gateway capability probe: ${JSON.stringify((payload.control_capabilities || payload.capabilities || {}).gateway_capability_probe || {})}`);
    lines.push(`Restrictions: ${(payload.restrictions || []).map(item => item.code).join(", ") || "(none)"}`);
    if (session) {
      lines.push(`Session: ${session.session_id} · audit ${session.audit_session_id || "—"} · ${session.status}`);
      lines.push(`Operator: ${session.operator} · experiment: ${session.experiment_id}`);
      lines.push(`Started: ${session.started_at} · baseline: ${session.baseline?.captured_at || session.baseline?.timestamp || "—"}`);
      lines.push(`Original values: ${JSON.stringify(session.original_values)}`);
      lines.push(`Current verified values: ${JSON.stringify(session.current_verified_values)}`);
      lines.push(`Proposed values: ${JSON.stringify(session.proposed_values)}`);
      if (session.last_apply) {
        lines.push("", `Last apply: ${session.last_apply.status} · error_category=${session.last_apply.error_category || "—"} · executed=${session.last_apply.executed} · physical_transmission=${session.last_apply.physical_transmission}`);
        lines.push(`Message: ${session.last_apply.message || ""}`);
        if (session.last_apply.readback_error_category)
          lines.push(`Readback error category: ${session.last_apply.readback_error_category}`);
        if (session.last_apply.blockers?.length)
          lines.push(`Blockers: ${JSON.stringify(session.last_apply.blockers)}`);
        if (session.last_apply.pre_write_readback)
          lines.push(`Pre-write readback: ${JSON.stringify(session.last_apply.pre_write_readback)}`);
        if (session.last_apply.readback) lines.push(`Readback: ${JSON.stringify(session.last_apply.readback)}`);
        if (session.last_apply.preflight) lines.push(`Preflight: ${JSON.stringify(session.last_apply.preflight)}`);
        if (session.last_apply.persisted_readback) lines.push(`Persisted readback: ${JSON.stringify(session.last_apply.persisted_readback)}`);
        if (session.last_apply.timing) lines.push(...formatCommandTiming(session.last_apply.timing));
      }
      if (session.last_restore) {
        lines.push("", `Last restore: ${session.last_restore.status} · executed=${session.last_restore.executed} · physical_transmission=${session.last_restore.physical_transmission}`);
        if (session.last_restore.message) lines.push(`Message: ${session.last_restore.message}`);
        if (session.last_restore.readback) lines.push(`Readback: ${JSON.stringify(session.last_restore.readback)}`);
        if (session.last_restore.preflight) lines.push(`Preflight: ${JSON.stringify(session.last_restore.preflight)}`);
      }
    } else {
      lines.push("No active session.");
    }
    lines.push("", `Experimental policy: ${manual.experimental_policy || session?.experimental_policy || "battery_charging_no_additional_grid_import"}`);
    lines.push(`Experimental policy info: ${JSON.stringify(manual.experimental_policy_info || null)}`);
    lines.push(`Grid-import criteria envelope: ${JSON.stringify(manual.grid_import_criteria?.envelope || null)}`);
    lines.push(`Grid-import criteria evaluation: ${JSON.stringify(manual.grid_import_criteria?.evaluation || null)}`);
    lines.push(`Archived violation evidence: ${JSON.stringify(session?.research_violation_history || [])}`);
    lines.push(`Integrated energy: ${JSON.stringify(manual.integrated_energy || null)}`);
    lines.push("", `Authorization: ${JSON.stringify(manual.authorization || {})}`);
    lines.push(`Continuous acquisition: ${JSON.stringify(manual.continuous_acquisition || {})}`);
    lines.push(`Recent events: ${JSON.stringify(payload.recent_events || [])}`);
    pre.textContent = lines.join("\n");
  } catch (error) {
    pre.textContent = `Inverter control diagnostics unavailable: ${error?.message || error}`;
  }
}
