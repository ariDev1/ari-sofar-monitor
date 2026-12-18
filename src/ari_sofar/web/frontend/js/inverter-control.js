// Dedicated Inverter Control workspace: bounded authorized manual operation.
// Reuses the existing interactive-control backend; no new write path exists.
import {
  interactiveControlState, interactiveControlAuthorization,
  interactiveControlAuthorizationRevoke, interactiveControlSession,
  interactiveControlPropose, interactiveControlReview, interactiveControlApply,
  interactiveControlRestore, interactiveControlEnd,
  interactiveControlResearchEnvelope,
  interactiveControlRestorationAuthorization, interactiveControlReconcile,
} from "./api.js";
import {baselineForField, getBaselineState} from "./baseline.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 5000;
const MAX_SAMPLES = 240;
const PASSIVE_REQUIRED_MESSAGE =
  "Passive Mode (mode 3) is required: apply Passive Mode and wait for verified readback before Apply Bup.";

const LIVE_FIELDS = [
  ["battery_power_w", "Battery power", "W"],
  ["battery_charge_power_w", "Battery charge", "W"],
  ["pv_power_w", "PV input", "W"],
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
  ["pv_power_w", "PV", "pv"],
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
  {key: "gdes_w", short: "gdes", title: "Gdes",
   semantics: "+ grid import / − grid export"},
  {key: "blo_w", short: "blo", title: "Blo",
   semantics: "+ battery charging / − discharging"},
  {key: "bup_w", short: "bup", title: "Bup",
   semantics: "+ maximum battery charging"},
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
  busy: false,
  message: "",
  scheduleDrafts: {gdes_w: null, blo_w: null, bup_w: null},
  modeDraft: null,
  remoteDraftMode: "reactive_q",
  remoteDraftValue: null,
  remoteInputsInitialized: false,
  criteriaDirty: false,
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

function formatRemaining(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const seconds = Math.max(0, Math.round(Number(value)));
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${String(seconds % 60).padStart(2, "0")}s`;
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

function describeReadbackValue(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "object") return String(value);
  if (Object.prototype.hasOwnProperty.call(value, "gdes_w")) {
    return `Gdes ${value.gdes_w} W, Blo ${value.blo_w} W, Bup ${value.bup_w} W`;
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
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "unverified";
  const number = Number(value);
  if (number === 3) return "Passive";
  if (number === 0) return "Self-use";
  return `other (${number})`;
}

function clearScheduleDrafts() {
  state.scheduleDrafts = {gdes_w: null, blo_w: null, bup_w: null};
}

function scheduleBoundsFromSetup(setup) {
  const scope = (setup?.scopes || []).find(item => item.kind === "passive_schedule");
  const bounds = scope?.bounds || {};
  return {
    gdes_w: bounds.gdes_w || [-200, 400],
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
  return {gdes_w: [-200, 400], blo_w: [-200, 400], bup_w: [0, 400]}[key];
}

function scheduleVerifiedValues(manual, session) {
  const fromSession = session?.current_verified_values;
  const fromControl = manual?.schedule_control?.current_verified;
  const values = {};
  for (const {key} of SCHEDULE_FIELDS) {
    let value = fromSession?.[key];
    if (value === null || value === undefined) value = fromControl?.[key];
    if (key === "bup_w" && (value === null || value === undefined)) {
      value = manual?.bup_control?.current_verified_bup_w;
    }
    values[key] = value === null || value === undefined || !Number.isFinite(Number(value))
      ? null : Number(value);
  }
  return values;
}

function scheduleControlValues(payload, manual, session, {clamp = false} = {}) {
  const verified = scheduleVerifiedValues(manual, session);
  const values = {};
  for (const {key} of SCHEDULE_FIELDS) {
    const parameter = parameterByKey(payload, key);
    const [min, max] = scheduleProposalBounds(payload, manual, key);
    let value = state.scheduleDrafts[key];
    if (value === null || value === undefined) value = verified[key];
    if (value === null || value === undefined) value = parameter.proposed_value;
    if (value === null || value === undefined) value = parameter.actual_physical_value;
    if (value === null || value === undefined) value = 0;
    let number = Number(value);
    if (!Number.isFinite(number)) number = 0;
    values[key] = clamp ? Math.min(max, Math.max(min, number)) : number;
  }
  return values;
}

function scheduleApplyReason(payload, manual, session, values) {
  if (!payload?.control_allowed) {
    return payload?.control_forbidden_reason || "Control forbidden for this device.";
  }
  if (!session) return "No active session — start an authorized session to enable Apply controls.";
  const auth = manual?.authorization || {};
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  if (!authorized) {
    return "Physical authorization missing, expired or not bound to this session — Apply disabled.";
  }
  if (state.busy) return "Command in progress — waiting for authoritative readback…";
  if (verifiedActualMode(payload, manual) !== 3) return PASSIVE_REQUIRED_MESSAGE;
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
    return `Blo ${values.blo_w} W must be <= Bup ${values.bup_w} W.`;
  }
  const evaluation = manual?.grid_import_criteria?.evaluation || {};
  if (evaluation.breach) {
    const current = scheduleVerifiedValues(manual, session);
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

function remoteModeSpec(payload, mode) {
  if (mode === "power_factor") {
    const field = remotePowerField(payload, "power_factor_setpoint_raw");
    const bounds = field.bounds_raw || [-100, 100];
    return {key: "power_factor_setpoint_raw", unit: "p.u.", scale: 0.01,
      min: bounds[0] * 0.01, max: bounds[1] * 0.01, step: 0.01};
  }
  if (mode === "import_limit") {
    const field = remotePowerField(payload, "active_import_limit_raw");
    const bounds = field.bounds_raw || [0, 1000];
    return {key: "active_import_limit_raw", unit: "%", scale: 0.1,
      min: bounds[0] * 0.1, max: bounds[1] * 0.1, step: 0.1};
  }
  const field = remotePowerField(payload, "reactive_power_setpoint_raw");
  const bounds = field.bounds_raw || [-1000, 1000];
  return {key: "reactive_power_setpoint_raw", unit: "%", scale: 0.1,
    min: bounds[0] * 0.1, max: bounds[1] * 0.1, step: 0.1};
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
  const spec = remoteModeSpec(payload, mode);
  const raw = Math.round(Number(engineeringValue) / spec.scale);
  if (!Number.isFinite(raw)) return null;
  const next = {...baseline};
  if (mode === "reactive_q") {
    next.power_control_flags = 2;
    next.reactive_power_setpoint_raw = raw;
  } else if (mode === "power_factor") {
    next.power_control_flags = 6;
    next.power_factor_setpoint_raw = raw;
  } else {
    next.power_control_flags = 1;
    next.active_import_limit_raw = raw;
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

  const statusBand = el("section", {className: "control-status-band control-toolbar"});
  const statusLeft = el("div", {className: "control-status-head"});
  const statusBadge = el("span", {className: "control-status-badge", id: "control-status-badge"}, "Loading");
  const statusText = el("span", {className: "control-status-text", id: "control-status-text"}, "Loading inverter control…");
  const authOpen = el("button", {type: "button", className: "control-auth-open",
    id: "control-authorize-open", "aria-expanded": "false"}, "Session…");
  const restoreFinish = el("button", {type: "button", className: "control-restore-button control-restore-compact",
    id: "control-restore-finish"}, "Restore & finish");
  statusLeft.append(statusBadge, statusText, authOpen, restoreFinish);
  const statusHints = el("div", {className: "control-session-grid"});
  const sessionState = el("span", {id: "control-session-state"}, "Session: inactive");
  const authorizationState = el("span", {id: "control-authorization-state"}, "Authorization: none");
  const budgetState = el("span", {id: "control-budget-state"}, "Remaining: —");
  statusHints.append(sessionState, authorizationState, budgetState);
  const criticalAlerts = el("div", {className: "control-critical-alerts",
    id: "control-critical-alerts", role: "alert", "aria-live": "assertive"});
  const warningBanner = el("p", {className: "control-warning-banner",
    id: "control-warning-banner", role: "status", "aria-live": "polite"}, "");
  const message = el("p", {className: "control-message", id: "control-message",
    role: "status", "aria-live": "polite"}, "");
  const gridBreach = el("p", {className: "control-breach", id: "control-grid-breach"}, "");
  const restorationState = el("p", {className: "control-note control-restoration-note",
    id: "control-restoration-state"}, "Original configuration verified");
  const energySession = el("span", {className: "control-energy-compact", id: "control-energy-session"}, "");
  const energyWindow = el("span", {className: "control-energy-compact", id: "control-energy-window"}, "");
  const energyRow = el("div", {className: "control-energy-row"});
  energyRow.append(energySession, energyWindow);
  statusBand.append(statusLeft, statusHints, criticalAlerts, warningBanner, message,
    gridBreach, restorationState, energyRow);

  // Session authorization stays a compact dialog opened only when needed.
  const authModal = el("div", {className: "control-auth-modal", id: "control-auth-modal"});
  const authCard = el("section", {className: "control-card control-auth-dialog",
    id: "control-authorization-card", role: "dialog", "aria-modal": "true",
    "aria-labelledby": "control-auth-title"});
  const authDialogHead = el("div", {className: "control-auth-dialog-head"});
  const authClose = el("button", {type: "button", id: "control-auth-close",
    "aria-label": "Close authorization dialog"}, "Close");
  authDialogHead.append(el("h3", {id: "control-auth-title"}, "Session authorization"), authClose);
  authCard.append(authDialogHead);
  const authSummary = el("p", {className: "control-note", id: "control-authorization-summary"}, "—");
  authCard.append(authSummary);
  const authForm = el("div", {className: "control-auth-form", id: "control-auth-form"});
  const authSetupNote = el("p", {className: "control-note", id: "control-auth-setup-note"}, "—");
  const authFields = el("div", {className: "control-form-grid"});
  const operatorInput = el("input", {type: "text", id: "control-auth-operator", maxlength: "200", autocomplete: "off"});
  const experimentInput = el("input", {type: "text", id: "control-auth-experiment", maxlength: "200", autocomplete: "off"});
  const maxCommandsInput = el("input", {type: "number", id: "control-auth-max-commands", min: "1", max: "30", step: "1"});
  const durationInput = el("input", {type: "number", id: "control-auth-duration", min: "1", max: "1800", step: "1"});
  const validityInput = el("input", {type: "number", id: "control-auth-validity", min: "1", max: "2700", step: "1"});
  for (const [label, input] of [
    ["Operator", operatorInput],
    ["Experiment", experimentInput],
    ["Max commands (incl. restore)", maxCommandsInput],
    ["Max session seconds", durationInput],
    ["Authorization validity seconds", validityInput],
  ]) {
    const wrap = el("label", {className: "control-field", for: input.id});
    wrap.append(el("span", {}, label), input);
    authFields.append(wrap);
  }
  const checks = el("div", {className: "control-confirmations"});
  const confirmOnsite = el("input", {type: "checkbox", id: "control-confirm-onsite"});
  const confirmShutdown = el("input", {type: "checkbox", id: "control-confirm-shutdown"});
  const confirmWrite = el("input", {type: "checkbox", id: "control-confirm-write"});
  const confirmWriteText = el("span", {},
    "I explicitly authorize bounded physical writes for 0x1110/1 {0,3} and 0x1187/6 " +
    "Gdes=-200..+400 W, Blo=-200..+400 W, Bup=0..400 W, Blo<=Bup. " +
    "No physical write is sent until I press Apply.");
  for (const [input, text] of [
    [confirmOnsite, "I am on site at the ARI inverter installation."],
    [confirmShutdown, "An independent electrical shutdown is ready and immediately accessible."],
    [confirmWrite, confirmWriteText],
  ]) {
    const label = el("label", {className: "control-check", for: input.id});
    label.append(input, typeof text === "string" ? el("span", {}, text) : text);
    checks.append(label);
  }
  const authButtons = el("div", {className: "control-button-row"});
  const authorizeStart = el("button", {type: "button", className: "control-primary", id: "control-authorize-start"}, "Authorize & start session");
  const authorizeRestore = el("button", {type: "button", className: "control-primary",
    id: "control-authorize-restore"}, "Authorize restoration & finish");
  const startSession = el("button", {type: "button", className: "control-primary", id: "control-start-session"}, "Start session");
  const cancelAuth = el("button", {type: "button", id: "control-cancel-auth"}, "Cancel authorization");
  authButtons.append(authorizeStart, authorizeRestore, startSession, cancelAuth);
  authForm.append(authSetupNote, authFields, checks, authButtons);
  const authStatusDetail = el("p", {className: "control-note", id: "control-auth-status-detail"}, "");
  authCard.append(authForm, authStatusDetail);
  authModal.append(authCard);
  authModal.hidden = true;

  const settingsGrid = el("div", {className: "control-inline-grid"});
  const settingsStatus = el("p", {className: "control-note control-inline-status",
    id: "control-settings-status"}, "—");

  // Operating mode
  const settingsCard = el("section", {className: "control-card", id: "control-settings-card"});
  settingsCard.append(el("h3", {}, "Operating mode"));
  const modeHeading = el("div", {className: "control-setting-heading"});
  modeHeading.append(el("h4", {}, "Operating mode"),
    el("span", {className: "control-actual-line", id: "control-mode-actual"}, "Actual: —"));
  const modeRow = el("div", {className: "control-setting-row"});
  const modeSelect = el("select", {id: "control-mode-select", "aria-label": "Inverter operating mode"});
  modeSelect.append(el("option", {value: "0"}, "0 · Self-use"),
                     el("option", {value: "3"}, "3 · Passive"));
  const modeApply = el("button", {type: "button", className: "control-apply", id: "control-mode-apply"}, "Apply mode");
  const modeVerified = el("span", {className: "control-verified", id: "control-mode-verified"}, "Verified: —");
  modeRow.append(modeSelect, modeApply);
  const scheduleHint = el("span", {className: "control-inline-hint",
    id: "control-schedule-hint"}, "Only in Passive mode");
  const modeNote = el("p", {className: "control-note control-note-compact"}, "");
  modeNote.append(scheduleHint,
    " · Modes beyond Self-use/Passive remain uncommissioned.");
  settingsCard.append(modeHeading, modeRow, modeVerified, modeNote);

  // Battery and grid scheduling (Passive)
  const scheduleBlock = el("section", {className: "control-card control-setting-block", id: "control-schedule-block"});
  const scheduleHeading = el("div", {className: "control-setting-heading"});
  scheduleHeading.append(el("h4", {}, "Battery & grid scheduling"));
  scheduleBlock.append(scheduleHeading);
  const scheduleBody = el("div", {id: "control-schedule-body"});
  const scheduleRows = {};
  for (const spec of SCHEDULE_FIELDS) {
    const actual = el("span", {
      id: spec.key === "bup_w" ? "control-bup-actual-value" : `control-${spec.short}-actual`,
    }, "Actual: —");
    const proposed = el("span", {id: `control-${spec.short}-proposed`}, "Proposed: —");
    const verified = el("span", {id: `control-${spec.short}-verified`}, "Verified: —");
    const stats = el("div", {className: "control-schedule-stats", id: `control-${spec.short}-stats`});
    stats.append(actual, proposed, verified);
    const title = el("div", {className: "control-schedule-title"});
    title.append(el("strong", {}, spec.title), el("span", {}, spec.semantics));
    const head = el("div", {className: "control-schedule-head"});
    head.append(title, stats);
    const slider = el("input", {type: "range", id: `control-${spec.short}-slider`,
      step: "1", value: "0", "aria-label": `${spec.title} slider watts`});
    const number = el("input", {type: "number", id: `control-${spec.short}-number`,
      step: "1", value: "0", "aria-label": `${spec.title} precise watts`});
    const row = el("div", {className: "control-schedule-row", dataset: {schedule: spec.key}});
    const inputRow = el("div", {className: "control-slider-row control-schedule-input"});
    inputRow.append(slider, number, el("span", {className: "control-unit"}, "W"));
    row.append(head, inputRow);
    scheduleBody.append(row);
    scheduleRows[spec.key] = {actual, proposed, verified, slider, number, row};
  }
  const bupApply = el("button", {type: "button", className: "control-apply",
    id: "control-bup-apply"}, "Apply schedule");
  const bupModeHint = el("span", {className: "control-verified control-mode-required",
    id: "control-bup-mode-hint"}, "");
  const scheduleActions = el("div", {className: "control-schedule-actions"});
  scheduleActions.append(bupApply, bupModeHint);
  const bupReadback = el("span", {className: "control-verified", id: "control-bup-readback"},
    "Latest readback: —");
  scheduleBody.append(scheduleActions, bupReadback);
  scheduleBlock.append(scheduleBody);

  // AC power regulation grouped by electrical function
  const remoteBlock = el("section", {className: "control-card control-remote-block", id: "control-remote-block"});
  const remoteHeading = el("div", {className: "control-setting-heading"});
  remoteHeading.append(el("h4", {}, "AC power regulation"),
    el("span", {className: "control-actual-line", id: "control-remote-state"}, "flags —"));
  const reactiveRow = el("div", {className: "control-reaction-row"});
  const reactiveTitle = el("div", {className: "control-schedule-title"});
  reactiveTitle.append(el("strong", {}, "Reactive power target"),
    el("span", {className: "control-commission-tag control-commissioned"}, "commissioned 0x1105/5"));
  const remoteVerified = el("span", {className: "control-verified control-verified-command",
    id: "control-remote-verified"}, "Verified command target: —");
  const remoteProposed = el("span", {className: "control-verified control-verified-proposed",
    id: "control-remote-proposed"}, "Proposed Q target: —");
  const remoteSlider = el("input", {type: "range", id: "control-reactive-slider",
    step: "0.1", value: "0", "aria-label": "Reactive power target slider percent"});
  const remoteValue = el("input", {type: "number", id: "control-remote-value",
    step: "0.1", value: "0", "aria-label": "Reactive power target precise percent"});
  const remoteUnit = el("span", {className: "control-unit", id: "control-remote-unit"}, "%");
  const remoteApply = el("button", {type: "button", className: "control-apply",
    id: "control-remote-apply"}, "Apply reactive Q");
  const reactiveInputRow = el("div", {className: "control-slider-row control-schedule-input"});
  reactiveInputRow.append(remoteSlider, remoteValue, remoteUnit, remoteApply);
  const remoteActual = el("span", {className: "control-verified control-verified-measurement",
    id: "control-remote-actual"}, "Measured inverter Q: —");
  const remoteNote = el("p", {className: "control-note control-note-compact", id: "control-remote-note"}, "");
  const preparedRows = el("div", {className: "control-prepared-grid"});
  const preparedSpecs = [
    ["control-pf", "Power factor target", "p.u."],
    ["control-import", "Active input limit", "%"],
    ["control-export", "Active output limit", "%"],
  ];
  const preparedInputs = {};
  for (const [id, label, unit] of preparedSpecs) {
    const row = el("div", {className: "control-prepared-row"});
    const name = el("span", {className: "control-prepared-label"}, label);
    const value = el("strong", {className: "control-prepared-value", id: `${id}-value`}, "—");
    const tag = el("span", {className: "control-commission-tag"}, "prepared · not commissioned");
    row.append(name, value, el("span", {className: "control-unit"}, unit), tag);
    preparedRows.append(row);
    preparedInputs[id] = value;
  }
  remoteBlock.append(remoteHeading, reactiveTitle, remoteVerified, remoteProposed,
    reactiveInputRow, remoteActual, remoteNote, preparedRows);

  // Experiment baseline / workflow / quantitative grid-import criteria.
  const experimentCard = el("section", {
    className: "control-card control-experiment", id: "control-experiment-card"});
  const experimentHeading = el("div", {className: "control-setting-heading"});
  experimentHeading.append(el("h4", {}, "Experiment baseline & observation"),
    el("span", {className: "control-commission-tag"}, "experimental abort criteria · not an electrical protection"));
  const workflow = el("div", {className: "control-workflow", id: "control-workflow"});
  const workflowSummary = el("p", {className: "control-note control-note-compact",
    id: "control-workflow-summary"}, "No active session.");
  const flowEnergy = el("p", {className: "control-note control-note-compact",
    id: "control-flow-energy"}, "");
  const protectionsNote = el("p", {className: "control-note control-note-compact",
    id: "control-protections-note"}, "");
  const criteriaHead = el("div", {className: "control-setting-heading"});
  const criteriaCurrent = el("span", {className: "control-actual-line",
    id: "control-criteria-current"}, "");
  criteriaHead.append(el("h4", {}, "Grid-import criteria (relative to captured baseline)"),
    criteriaCurrent);
  const criteriaRows = el("div", {className: "control-criteria-rows",
    id: "control-criteria-rows"});
  const criteriaConfig = el("details", {className: "control-criteria-config",
    id: "control-criteria-config"});
  criteriaConfig.append(el("summary", {}, "Criteria margins & research baseline capture"));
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
  const baselineRecapture = el("button", {type: "button", className: "control-apply",
    id: "control-baseline-recapture"}, "Capture / recapture research baseline");
  const criteriaActions = el("div", {className: "control-button-row"});
  criteriaActions.append(criteriaSave);
  criteriaConfig.append(criteriaGrid, criteriaActions);
  const experimentActions = el("div", {className: "control-button-row control-experiment-actions"});
  experimentActions.append(baselineRecapture);
  const experimentStatus = el("div", {className: "control-experiment-status"});
  experimentStatus.append(workflowSummary, experimentActions);
  experimentCard.append(experimentHeading, workflow, experimentStatus,
    flowEnergy, protectionsNote, criteriaHead, criteriaRows, criteriaConfig);

  settingsGrid.append(settingsCard, scheduleBlock, remoteBlock);
  shell.append(settingsStatus, statusBand, settingsGrid, experimentCard, authModal);
  host.append(shell);

  state.elements = {
    statusBadge, statusText, authOpen, authModal, authClose, authCard,
    authSummary, authForm, authSetupNote, operatorInput, experimentInput,
    maxCommandsInput, durationInput, validityInput,
    confirmOnsite, confirmShutdown, confirmWrite, confirmWriteText,
    authorizeStart, authorizeRestore, startSession, cancelAuth, authStatusDetail,
    settingsStatus, modeHeading, modeActual: modeHeading.querySelector("#control-mode-actual") || document.getElementById("control-mode-actual"),
    modeSelect, modeApply, modeVerified,
    scheduleBlock, scheduleBody, scheduleRows, scheduleHint,
    bupApply, bupModeHint, bupReadback,
    remoteBlock, remoteSlider, remoteValue, remoteUnit, remoteApply, remoteVerified,
    remoteProposed, remoteActual, remoteNote, remoteState: document.getElementById("control-remote-state"),
    preparedInputs,
    experimentCard, workflow, workflowSummary, flowEnergy, protectionsNote,
    criteriaCurrent, criteriaRows, criteriaConfig, criteriaInputs,
    criteriaSave, baselineRecapture,
    criticalAlerts, warningBanner,
    restorationState, restoreFinish, gridBreach,
    energySession, energyWindow, message,
    sessionState, authorizationState, budgetState,
    authStatusDetail,
  };
  state.elements.modeActual = document.getElementById("control-mode-actual");

  // Listeners
  for (const spec of SCHEDULE_FIELDS) {
    const row = scheduleRows[spec.key];
    row.slider.addEventListener("input", () => {
      state.scheduleDrafts[spec.key] = Number(row.slider.value);
      row.number.value = String(state.scheduleDrafts[spec.key]);
      sameText(row.proposed, `Proposed: ${state.scheduleDrafts[spec.key]} W`);
    });
    row.number.addEventListener("input", () => {
      const value = Number(row.number.value);
      if (!Number.isFinite(value)) return;
      state.scheduleDrafts[spec.key] = value;
      const min = Number(row.slider.min);
      const max = Number(row.slider.max);
      row.slider.value = String(Math.min(max, Math.max(min, value)));
      sameText(row.proposed, `Proposed: ${value} W`);
    });
  }
  modeSelect.addEventListener("change", () => { state.modeDraft = Number(modeSelect.value); });
  remoteSlider.addEventListener("input", () => {
    const value = Number(remoteSlider.value);
    if (!Number.isFinite(value)) return;
    state.remoteDraftValue = value;
    remoteValue.value = String(value);
    queueRender();
  });
  remoteValue.addEventListener("input", () => {
    const value = Number(remoteValue.value);
    if (!Number.isFinite(value)) return;
    state.remoteDraftValue = value;
    remoteSlider.value = String(Math.min(Number(remoteSlider.max),
      Math.max(Number(remoteSlider.min), value)));
    queueRender();
  });
  remoteApply.addEventListener("click", () => applyRemotePower());
  criteriaSave.addEventListener("click", () => saveResearchEnvelope(false));
  baselineRecapture.addEventListener("click", () => saveResearchEnvelope(true));
  for (const input of Object.values(criteriaInputs)) {
    input.addEventListener("input", () => { state.criteriaDirty = true; });
    input.addEventListener("change", () => { state.criteriaDirty = true; });
  }
  bupApply.addEventListener("click", () => applyBup());
  modeApply.addEventListener("click", () => applyMode());
  authOpen.addEventListener("click", () => {
    state.authDialogOpen = !state.authDialogOpen;
    state.authDialogDismissed = false;
    render();
  });
  authClose.addEventListener("click", () => {
    state.authDialogOpen = false;
    state.authDialogDismissed = true;
    render();
  });
  authorizeStart.addEventListener("click", () => authorizeAndStart());
  authorizeRestore.addEventListener("click", () => authorizeRestoration());
  startSession.addEventListener("click", () => startAuthorizedSession());
  cancelAuth.addEventListener("click", () => cancelAuthorization());
  restoreFinish.addEventListener("click", () => restoreAndFinish());
  for (const input of [operatorInput, experimentInput, maxCommandsInput,
                       durationInput, validityInput, confirmOnsite,
                       confirmShutdown, confirmWrite]) {
    input.addEventListener("input", () => updateAuthorizationButtons());
    input.addEventListener("change", () => updateAuthorizationButtons());
  }
  state.mounted = true;
}

function resetWorkspaceForDevice(deviceId) {
  state.deviceId = deviceId;
  state.control = null;
  state.controlDeviceId = null;
  state.error = false;
  state.busy = false;
  state.message = "";
  clearScheduleDrafts();
  state.modeDraft = null;
  state.criteriaDirty = false;
  state.authFormInitialized = false;
  state.authDialogOpen = false;
  state.authDialogDismissed = false;
  state.samples = [];
  state.lastSampleKey = null;
  state.eventSignature = null;
  state.chartSignature = null;
  state.remoteDraftMode = "reactive_q";
  state.remoteDraftValue = null;
  state.remoteInputsInitialized = false;
  // Live metric nodes and advanced table row maps are populated once by
  // mountSkeleton() and updated in place; never clear them on device switches.
}

function applyControlResult(result) {
  if (result?.state) {
    state.control = result.state;
    state.controlDeviceId = state.deviceId;
    state.error = false;
  }
}

function currentPayload() {
  return state.control && state.controlDeviceId === state.deviceId ? state.control : null;
}

function updateAuthorizationButtons() {
  const e = state.elements;
  if (!e.authorizeStart) return;
  const payload = currentPayload();
  const manual = payload?.manual_research || {};
  const auth = manual.authorization || {};
  const session = payload?.session;
  const setup = manual.authorization_setup || {};
  const allowed = Boolean(payload?.control_allowed);
  const confirmed = Boolean(e.confirmOnsite.checked && e.confirmShutdown.checked && e.confirmWrite.checked);
  e.authorizeStart.disabled = Boolean(!allowed || state.busy || session || auth.granted || !setup.configured || !confirmed);
  e.authorizeRestore.disabled = Boolean(!allowed || state.busy ||
    !manual.restoration_renewal_available || !confirmed || !setup.configured);
  e.startSession.disabled = Boolean(!allowed || state.busy || session || !auth.granted);
  e.cancelAuth.disabled = Boolean(!allowed || state.busy || session || !auth.granted);
  e.authorizeStart.hidden = Boolean(auth.granted || session || !setup.configured);
  e.authorizeRestore.hidden = !manual.restoration_renewal_available;
  e.startSession.hidden = Boolean(!auth.granted || session);
  e.cancelAuth.hidden = Boolean(!auth.granted || session);
}

function renderAuthorization(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const setup = manual.authorization_setup || {};
  const allowed = Boolean(payload.control_allowed);
  const busy = state.busy;
  if (!state.authFormInitialized && setup.defaults) {
    e.operatorInput.value = setup.defaults.operator ?? "owner-on-site";
    e.experimentInput.value = setup.defaults.experiment_id ?? "manual-research-control";
    e.maxCommandsInput.value = String(setup.defaults.max_commands ?? 20);
    e.durationInput.value = String(setup.defaults.max_session_duration_s ?? 1200);
    e.validityInput.value = String(setup.defaults.validity_s ?? 1500);
    state.authFormInitialized = true;
  }
  const limits = setup.limits || {};
  const setupBounds = scheduleBoundsFromSetup(setup);
  e.maxCommandsInput.max = String(limits.max_commands ?? 30);
  e.durationInput.max = String(limits.max_session_duration_s ?? 1800);
  e.validityInput.max = String(limits.max_validity_s ?? 2700);
  sameText(e.authSetupNote, manual.restoration_renewal_available
    ? "Experimental authorization is expired, exhausted or unavailable, but the " +
      "inverter still differs from the original settings captured at session start. " +
      "Confirm on-site presence, independent shutdown readiness and explicit " +
      "restoration authorization below. This authorization permits only restoration " +
      "of the exact captured original settings; no experimental changes are allowed."
    : setup.configured
      ? `Bounded session: up to ${limits.max_commands ?? 30} commands (including restoration), ` +
        `${limits.max_session_duration_s ?? 1800} s session, ${limits.max_validity_s ?? 2700} s validity. ` +
        `Operating mode, Passive scheduling ${scheduleBoundsText(setupBounds)}, and commissioned AC regulation.`
      : `Authorization setup unavailable: ${setup.error || "server template not configured"}`);
  sameText(e.confirmWriteText,
    manual.restoration_renewal_available
      ? "I explicitly authorize restoration ONLY of this session's immutable captured " +
        "original settings, including mode, scheduling and the AC regulation block. " +
        "No experimental adjustments are permitted."
      : "I explicitly authorize bounded physical writes for operating mode, Passive " +
        `scheduling (${scheduleBoundsText(setupBounds)}) and AC regulation within the ` +
        "active reviewed authorization. No physical write is sent until I press Apply.");
  sameText(e.authSummary, auth.granted
    ? `${auth.purpose === "restore_only" ? "RESTORATION ONLY" : "Authorization ACTIVE"} · ` +
      `${auth.authorization_id || "—"} · remaining ${formatRemaining(auth.remaining_s)} · ` +
      `expires ${formatTimestamp(auth.expires_at)}`
    : manual.restoration_renewal_available
      ? "Restoration authorization required — original settings are not yet restored; experimental writes remain disabled."
      : (auth.error ? `Authorization file invalid: ${auth.error}` :
         "No active physical authorization. Confirm the on-site safety requirements to authorize a bounded session."));
  e.authModal.hidden = !state.authDialogOpen;
  sameText(e.authOpen, session ? "Session & authorization"
    : auth.granted ? "Authorization active" : "Authorize session…");
  e.authOpen.setAttribute("aria-expanded", String(state.authDialogOpen));
  e.authOpen.dataset.state = auth.granted ? "active" : "idle";
  e.authForm.hidden = Boolean((session || auth.granted) &&
    !manual.restoration_renewal_available);
  for (const input of [e.experimentInput, e.maxCommandsInput,
                       e.durationInput, e.validityInput]) {
    input.parentElement.hidden = Boolean(manual.restoration_renewal_available);
  }
  for (const input of [e.operatorInput, e.experimentInput, e.maxCommandsInput,
                       e.durationInput, e.validityInput, e.confirmOnsite,
                       e.confirmShutdown, e.confirmWrite]) {
    input.disabled = Boolean(busy || !allowed ||
      ((session || auth.granted) && !manual.restoration_renewal_available) ||
      !setup.configured);
  }
  updateAuthorizationButtons();
  const sessionAuth = payload.session?.authorization || {};
  const sessionSeconds = auth.session_remaining_s === null ||
    auth.session_remaining_s === undefined ? null : Number(auth.session_remaining_s);
  const expiryWarning = manual.restoration_renewal_available && session
    ? "Experimental authorization is unavailable or exhausted. Use Restore and finish to authorize restoration only. "
    : (auth.granted && auth.remaining_s !== null &&
       Number(auth.remaining_s) < 120 && session)
      ? `WARNING: grant expires in ${formatRemaining(auth.remaining_s)}. ` +
        "Reserve time to restore; experimental Apply stops on expiry. "
      : (auth.granted && sessionSeconds !== null && sessionSeconds < 120 && session
        ? `WARNING: experimental session time ${formatRemaining(sessionSeconds)}. ` +
          "Reserve time to restore; experimental Apply stops at the limit. "
        : "");
  sameText(e.authStatusDetail, expiryWarning + (session
    ? `Session authorization: ${sessionAuth.granted ? "bound to active owner authorization" : "preparation/session active without physical write authorization"} · ` +
      `operator ${payload.session.operator} · experiment ${payload.session.experiment_id}`
    : (auth.granted
      ? "Authorization is prepared; start the session to enable controls and continuous acquisition."
      : "Physical Apply controls remain disabled until authorization and session are active.")));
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
  return `Grid-import criteria exceeded — experimental abort criteria, not an electrical ` +
    `protection or inverter fault: ${summaries.join("; ")}${extra}. Stop/abort the experiment, ` +
    "reduce requested grid exchange or restore the exact original configuration.";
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
      const blockers = (apply.blockers || []).map(item => item.code).filter(Boolean);
      warnings.push(`Last command refused before any write (${status || apply.error_category || "refused"}` +
        `${blockers.length ? `: ${blockers.join(", ")}` : ""}).`);
    }
  }
  const restore = session?.last_restore || null;
  if (restore && restore.request_status === "failure") {
    const status = String(restore.status || "");
    const blockers = (restore.blockers || []).map(item => item.code).filter(Boolean);
    critical.push({
      title: /OUTCOME_UNKNOWN|UNKNOWN/.test(status)
        ? "Restoration outcome uncertain — verify and restore"
        : "Restoration failed — exact original not verified",
      detail: `${restore.message || status || restore.error_category || "Restoration failure"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "") +
        ". Verify physical readback and restore the exact original configuration.",
    });
  }
  return {critical, warnings};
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
    `PV ${formatWh(wh.pv_power_w)}`,
    `inverter ${formatWh(wh.inverter_ac_power_w)}`,
    `load ${formatWh(wh.load_power_w)}`);
  return `${label}: ${parts.join(" · ")}`;
}

function renderStatus(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const restoration = manual.restoration || {};
  const allowed = Boolean(payload.control_allowed);
  const alerts = collectAlerts(payload, session);
  e.criticalAlerts.replaceChildren();
  for (const item of alerts.critical) {
    const node = el("div", {className: "control-critical-alert", role: "alert"});
    node.append(el("strong", {}, `CRITICAL · ${item.title}`),
      el("span", {}, item.detail));
    e.criticalAlerts.append(node);
  }
  e.criticalAlerts.hidden = alerts.critical.length === 0;
  let badgeText = "Locked";
  let badgeState = "idle";
  if (!allowed) { badgeText = "Forbidden"; badgeState = "danger"; }
  else if (alerts.critical.length) { badgeText = "Critical alert"; badgeState = "danger"; }
  else if (session && manual.restoration_renewal_available) {
    badgeText = "Restore required"; badgeState = "warning";
  }
  else if (session && auth.granted) { badgeText = "Session active"; badgeState = "good"; }
  else if (auth.granted) { badgeText = "Authorized"; badgeState = "accent"; }
  else if (state.error) { badgeText = "Unavailable"; badgeState = "danger"; }
  sameText(e.statusBadge, badgeText);
  e.statusBadge.dataset.state = badgeState;
  sameText(e.statusText, payload.control_allowed
    ? `${payload.device_name || payload.device_id} · ${modeLabel(payload.manual_research?.mode_control?.actual_physical_mode ?? payload.manual_research?.live?.values?.energy_management_mode)}`
    : (payload.control_forbidden_reason || "Physical control unavailable"));
  const sessionActive = Boolean(session);
  const sessionSeconds = auth.session_remaining_s === null || auth.session_remaining_s === undefined
    ? null : Number(auth.session_remaining_s);
  sameText(e.sessionState, sessionActive
    ? `Session active · ${formatRemaining(sessionSeconds)}`
    : "Session inactive");
  sameText(e.authorizationState, auth.granted
    ? `${auth.purpose === "restore_only" ? "Restoration only" : "Authorized"} · ${formatRemaining(auth.remaining_s)}`
    : "No authorization");
  sameText(e.budgetState, auth.granted
    ? `${auth.commands_remaining ?? 0}/${auth.max_commands ?? 0} commands · ${formatRemaining(sessionSeconds)}`
    : (manual.restoration_renewal_available
      ? "Restoration authorization available"
      : "Remaining capacity —"));
  e.budgetState.dataset.warning = String(Boolean(
    (session && auth.granted && sessionSeconds !== null && sessionSeconds < 120) ||
    (auth.granted && auth.remaining_s !== null && auth.remaining_s < 120 && session)));
  sameText(e.message, state.message || (allowed
    ? (sessionActive ? "Ready — observe the instrument and apply one reviewed command at a time."
      : auth.granted ? "Authorization active — start a session to enable controls." : "")
    : payload.control_forbidden_reason || ""));
  if (state.error) sameText(e.message, `${state.message || ""} Temporary API failure — showing last valid state.`.trim());
  const warningParts = [];
  if (session && manual.restoration_renewal_available) {
    warningParts.push("Restoration authorization required — experimental authorization is " +
      "expired or unavailable while the original configuration still differs. Use " +
      "Restore & finish to authorize exact-original restoration; experimental writes remain disabled.");
  }
  if (session && auth.granted && auth.remaining_s !== null &&
      Number(auth.remaining_s) < 120) {
    warningParts.push(`Authorization expires in ${formatRemaining(auth.remaining_s)} — ` +
      "reserve time to restore; experimental Apply stops on expiry.");
  }
  if (session && sessionSeconds !== null && sessionSeconds < 120 && !manual.restoration_renewal_available) {
    warningParts.push(`Experimental session time remaining ${formatRemaining(sessionSeconds)} — ` +
      "reserve time to restore; experimental Apply stops at the limit.");
  }
  warningParts.push(...alerts.warnings);
  const warningText = warningParts.join(" ");
  sameText(e.warningBanner, warningText);
  e.warningBanner.hidden = !warningText;
  const evaluation = manual.grid_import_criteria?.evaluation || {};
  const breach = Boolean(evaluation.breach);
  sameText(e.gridBreach, breach ? criteriaBreachText(evaluation) : "");
  e.gridBreach.hidden = !breach;
  const restorationDiff = restoration.differences || {};
  const diffKeys = Object.keys(restorationDiff);
  let restorationText;
  let restorationActionable = false;
  if (restoration.required) {
    if (manual.restoration_renewal_available) {
      restorationText = `Original configuration differs (${diffKeys.join(", ")}) — ` +
        "restoration authorization is required to restore the exact original settings and finish.";
      restorationActionable = true;
    } else if (session && restoration.restore_available === false) {
      restorationText = `Original configuration differs (${diffKeys.join(", ")}) — ` +
        "restoration is currently unavailable; inspect authorization/session state before further action.";
      restorationActionable = true;
    } else {
      restorationText = `Session experiment active — original configuration differs in ` +
        `${diffKeys.length} setting${diffKeys.length === 1 ? "" : "s"} ` +
        `(${diffKeys.join(", ")}) (expected during this session). ` +
        "Restore & finish returns the exact captured original configuration.";
    }
  } else if (session?.recovery_requires_reconciliation) {
    restorationText = "Original configuration verified — use Restore & finish to reconcile and close the session.";
    restorationActionable = true;
  } else if (session) {
    restorationText = "Original configuration verified — no session setting differs from the captured original.";
  } else {
    restorationText = "No active session — original configuration not modified.";
  }
  sameText(e.restorationState, restorationText);
  e.restorationState.dataset.required = String(Boolean(restoration.required));
  e.restorationState.dataset.actionable = String(restorationActionable);
  e.restorationState.dataset.renewal = String(Boolean(manual.restoration_renewal_available));
  e.restoreFinish.disabled = Boolean(!allowed || !session || state.busy);
  e.restoreFinish.title = session
    ? (restoration.required
      ? (manual.restoration_renewal_available
        ? "Confirm restoration-only authorization, restore exact original settings and close the session"
        : "Restore exact original settings, verify readback and close the session")
      : "Verify original configuration, end session and remove authorization")
    : "No active session";
  // Session-wide and current-setting energy remain separate and explicit.
  const energy = manual.integrated_energy || {};
  sameText(e.energySession, energySummaryLine("Session-wide energy", energy.session));
  sameText(e.energyWindow, energySummaryLine("Current setting energy",
    energy.current_setting, evaluation, true));
}

function renderSettings(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const allowed = Boolean(payload.control_allowed);
  const busy = state.busy;
  const authorized = Boolean(auth.purpose !== "restore_only" &&
    auth.granted && payload.physical_write_authorized &&
    auth.session_authorization_bound !== false);
  const canControl = Boolean(allowed && session && authorized && !busy);
  sameText(e.settingsStatus, !allowed
    ? (payload.control_forbidden_reason || "Control forbidden")
    : !session
      ? "Start an authorized session to enable controls."
      : !authorized
        ? "Authorization unavailable for this session."
        : busy
          ? "Command in progress — waiting for verified readback…"
          : "Ready — apply one reviewed command at a time.");
  const mode = manual.mode_control || {};
  const liveValues = manual.live?.values || {};
  const liveMode = liveValues.energy_management_mode;
  const actualPhysicalMode = mode.actual_physical_mode;
  const displayedActualMode = actualPhysicalMode ?? liveMode;
  const verifiedMode = mode.current_verified_mode;
  const modeDraft = state.modeDraft !== null ? state.modeDraft : verifiedMode;
  e.modeSelect.value = String([0, 3].includes(Number(modeDraft)) ? Number(modeDraft) : 0);
  e.modeSelect.disabled = !canControl;
  e.modeApply.disabled = !canControl;
  sameText(e.modeActual, `Actual: ${displayedActualMode ?? "—"} · ${modeLabel(displayedActualMode)}`);
  sameText(e.modeVerified, `Verified: ${verifiedMode ?? "—"} · ${modeLabel(verifiedMode)}`);

  const passiveActive = Number(verifiedActualMode(payload, manual)) === 3;
  sameText(e.scheduleHint,
    passiveActive ? "Passive mode active" : "Only in Passive mode");
  e.scheduleBlock.dataset.applicable = String(passiveActive);
  // Collapse the whole unavailable Passive scheduling group in Self-use so
  // the adaptive grid does not reserve an empty column.
  e.scheduleBlock.hidden = !passiveActive;
  if (e.scheduleBody) e.scheduleBody.hidden = !passiveActive;
  const displayValues = scheduleControlValues(payload, manual, session, {clamp: true});
  const rawValues = scheduleControlValues(payload, manual, session);
  const verifiedValues = scheduleVerifiedValues(manual, session);
  for (const spec of SCHEDULE_FIELDS) {
    const row = e.scheduleRows[spec.key];
    const [min, max] = scheduleProposalBounds(payload, manual, spec.key);
    const parameter = parameterByKey(payload, spec.key);
    const value = displayValues[spec.key];
    row.slider.min = String(min);
    row.slider.max = String(max);
    row.number.min = String(min);
    row.number.max = String(max);
    row.slider.value = String(Math.round(value));
    if (document.activeElement !== row.number || state.scheduleDrafts[spec.key] !== null)
      row.number.value = String(value);
    row.slider.disabled = !canControl || !passiveActive;
    row.number.disabled = !canControl || !passiveActive;
    sameText(row.actual, `Actual ${formatNumber(parameter.actual_physical_value, "W")}`);
    sameText(row.proposed, `Proposed ${value} W`);
    const verifiedValue = verifiedValues[spec.key];
    sameText(row.verified,
      `Verified ${verifiedValue === null || verifiedValue === undefined ? "—" : `${verifiedValue} W`}`);
    row.row.dataset.proposed = String(value);
    row.row.dataset.verified = verifiedValue === null ? "" : String(verifiedValue);
  }
  const scheduleReason = !passiveActive
    ? "Passive mode only — inactive in Self-use."
    : scheduleApplyReason(payload, manual, session, rawValues);
  e.bupApply.disabled = Boolean(scheduleReason || !canControl);
  e.bupApply.title = scheduleReason;
  sameText(e.bupModeHint, passiveActive ? scheduleReason : "");
  e.bupModeHint.dataset.required = String(Boolean(passiveActive && scheduleReason));
  const lastApply = session?.last_apply || {};
  if (lastApply.readback) {
    const readbackValue = lastApply.readback.decoded ?? lastApply.readback.value;
    sameText(e.bupReadback,
      `Last verified readback: ${describeReadbackValue(readbackValue)} · ` +
      `observed ${formatTimestamp(lastApply.readback.observed_at)} · ` +
      `readback ${lastApply.readback.match === true ? "verified" : "not verified"}`);
  } else {
    sameText(e.bupReadback, "Verified: " + SCHEDULE_FIELDS.map(spec => {
      const rb = parameterByKey(payload, spec.key).latest_verified_readback || {};
      return `${spec.title} ${formatNumber(rb.value, "W")}`;
    }).join(" · "));
  }

  // AC power regulation: reactive Q is physically commissioned; other rows are prepared only.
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
  const qField = remotePowerField(payload, "reactive_power_setpoint_raw");
  const qBounds = Array.isArray(qField.bounds_raw) ? qField.bounds_raw : [-1000, 1000];
  const qMin = Number(qBounds[0]) * 0.1, qMax = Number(qBounds[1]) * 0.1;
  e.remoteSlider.min = String(qMin);
  e.remoteSlider.max = String(qMax);
  e.remoteSlider.step = "0.1";
  e.remoteValue.min = String(qMin);
  e.remoteValue.max = String(qMax);
  e.remoteValue.step = "0.1";
  const qDraft = state.remoteDraftValue !== null ? state.remoteDraftValue
    : (document.activeElement === e.remoteValue ? Number(e.remoteValue.value) : qValue);
  if (state.remoteDraftValue === null && document.activeElement !== e.remoteValue &&
      document.activeElement !== e.remoteSlider) {
    e.remoteValue.value = qValue === null ? "" : String(qValue);
    e.remoteSlider.value = String(Math.min(qMax, Math.max(qMin, qValue ?? 0)));
  } else if (Number.isFinite(Number(qDraft))) {
    e.remoteSlider.value = String(Math.min(qMax, Math.max(qMin, Number(qDraft))));
  }
  const remoteReason = !allowed ? (payload.control_forbidden_reason || "Control forbidden")
    : !session ? "Start a session to apply"
    : !remoteAuthReady ? "No remote-power authorization"
    : !remoteComplete ? "Verified readback incomplete"
    : busy ? "Command in progress"
    : "";
  e.remoteSlider.disabled = !canControl || !remoteAuthReady || !remoteComplete;
  e.remoteValue.disabled = !canControl || !remoteAuthReady || !remoteComplete;
  e.remoteApply.disabled = Boolean(remoteReason || !canControl || !remoteAuthReady || !remoteComplete);
  e.remoteApply.title = remoteReason;
  sameText(e.remoteState, `Flags ${formatRemoteRaw(flags)} · ` +
    `${(Number(flags) & 2) ? "reactive enabled" : "reactive inactive"}`);
  sameText(e.remoteVerified,
    `Verified Q target (command % sign): Q ${qValue ?? "—"} % (raw ${qRaw ?? "—"}) · ` +
    `PF ${pfValue ?? "—"} p.u. · export ${exportValue ?? "—"} % · import ${importValue ?? "—"} %`);
  const proposedRaw = Number.isFinite(Number(qDraft))
    ? Math.round(Number(qDraft) / 0.1) : null;
  sameText(e.remoteProposed,
    proposedRaw !== null
      ? `Proposed Q target (requested command %): ${Number(qDraft).toFixed(1)} % ` +
        `(raw ${proposedRaw})${state.remoteDraftValue === null ? " · matches verified" : ""} ` +
        "· resolution 0.1 % (1 raw = 0.1 %)"
      : "Proposed Q target: — (enter requested Q %) · resolution 0.1 % (1 raw = 0.1 %)");
  const measuredQ = manual.live?.values?.inverter_reactive_power_total_var;
  const qBaseline = baselineForField("inverter_reactive_power_total");
  const baselineQText = qBaseline.baseline === null
    ? "Baseline Q: — (capture an instrument baseline)"
    : `Baseline Q: ${formatNumber(qBaseline.baseline, "var")} · ` +
      `Δ from baseline (observation mean): ` +
      `${qBaseline.difference === null ? "—" : formatSigned(qBaseline.difference, "var")}`;
  const actualQText = (measuredQ === null || measuredQ === undefined
    ? "Measured inverter Q total (reported sign): — (0x0486 unavailable)"
    : `Measured inverter Q total (reported sign): ${formatSigned(measuredQ, "var")}`) +
    ` · ${baselineQText} · Command % sign (+lead/−lag) is separate from measured ` +
    "register sign; power base not established (no %→var conversion inferred).";
  sameText(e.remoteActual, actualQText);
  sameText(e.remoteNote, remoteReason ||
    `Authorized Q ${qMin}..${qMax} % · 0.1 % steps (1 raw = 0.1 %) · atomic five-word write ` +
    "preserves unrelated fields; exact original restored first.");
  if (e.preparedInputs) {
    sameText(e.preparedInputs["control-pf"], pfValue === null ? "—" : pfValue.toFixed(2));
    sameText(e.preparedInputs["control-import"], importValue === null ? "—" : String(importValue));
    sameText(e.preparedInputs["control-export"], exportValue === null ? "—" : String(exportValue));
  }
}

function renderLiveValues(manual, payload = null) {
  const values = manual.live?.values || {};
  for (const [key, , unit] of LIVE_FIELDS) {
    const node = state.liveNodes.get(key);
    if (!node) continue;
    const value = values[key];
    const numeric = value !== null && value !== undefined && Number.isFinite(Number(value));
    sameText(node, numeric ? formatNumber(Number(value), unit) : "—");
    node.classList.toggle("unavailable", !numeric);
  }
  const energy = manual.integrated_energy || {};
  const energyText = (item) => {
    if (!item) return "—";
    const wh = item.energy_wh || {};
    const fmt = value => formatWh(value);
    return `${item.duration_s || 0}s / ${item.sample_count || 0} samples · battery charge ${fmt(wh.battery_charge_power_w)} · ` +
      `PV ${fmt(wh.pv_power_w)} · grid import ${fmt(wh.grid_import_power_w)} · export ${fmt(wh.grid_export_power_w)} · ` +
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
        `waited ${formatTimingSeconds(wait.waited_s)} · evaluation ${formatTimingSeconds(wait.preflight_evaluation_s)} · ` +
        `ready=${wait.ready} · blockers=${blockers} · ` +
        `diagnostics=${JSON.stringify(wait.requested_diagnostics || [])} · ` +
        `blocks=${JSON.stringify(wait.requested_diagnostic_blocks || {})} · ` +
        `optional=${JSON.stringify(wait.requested_optional || [])}`);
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
      reviewLines.push("", `Last apply: ${session.last_apply.status} · executed=${session.last_apply.executed} · physical_transmission=${session.last_apply.physical_transmission}`);
      reviewLines.push(`Message: ${session.last_apply.message || ""}`);
      if (session.last_apply.blockers?.length) reviewLines.push(`Blockers: ${session.last_apply.blockers.map(item => item.code).join(", ")}`);
      if (session.last_apply.readback) reviewLines.push(`Readback: ${JSON.stringify(session.last_apply.readback)}`);
    }
    if (session.last_restore) {
      reviewLines.push("", `Last restore: ${session.last_restore.status} · executed=${session.last_restore.executed} · physical_transmission=${session.last_restore.physical_transmission}`);
      if (session.last_restore.message) reviewLines.push(`Message: ${session.last_restore.message}`);
      if (session.last_restore.readback) reviewLines.push(`Readback: ${JSON.stringify(session.last_restore.readback)}`);
      if (session.last_restore.restoration_steps?.length) {
        reviewLines.push(`Restoration steps: ${JSON.stringify(session.last_restore.restoration_steps.map(step => ({kind: step.kind, status: step.status, readback: step.readback})))}`);
      }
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
  const formatCriterionValue = (value, unit) => {
    if (value === null || value === undefined) return "—";
    return unit === "Wh" ? formatWh(value) : formatNumber(value, unit);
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

  const readiness = payload.readiness || {};
  sameText(e.protectionsNote,
    "Mandatory electrical/BMS/freshness protections remain separate from experimental criteria " +
    `(readiness: ${readiness.overall_status || "—"}); writes still require fresh evidence, ` +
    "authorization and immediate pre-write gateway readback.");

  const flowParts = [];
  const livePcc = manual.live?.values?.pcc_total_w;
  if (livePcc !== null && livePcc !== undefined && Number.isFinite(Number(livePcc))) {
    const value = Number(livePcc);
    flowParts.push(`PCC instantaneous: signed ${formatNumber(value, "W")} ` +
      `(${value >= 0 ? "grid import" : "grid export"} ${formatNumber(Math.abs(value), "W")})`);
  } else {
    flowParts.push("PCC instantaneous: —");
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

  if (!session) {
    e.workflow.replaceChildren();
    sameText(e.workflowSummary,
      "No active session — start an authorized session to capture the baseline and " +
      "evaluate experimental criteria.");
    sameText(e.criteriaCurrent, "Experimental criteria inactive (no session)");
    e.criteriaRows.replaceChildren(el("p",
      {className: "control-note control-note-compact"},
      "Grid-import criteria are evaluated only after a verified physical change in an active session."));
    return;
  }

  const workflowPhase = observation.workflow_phase ||
    (observation.active ? "observing" : "baseline");
  const restoringBusy = busy && /restore/i.test(state.message || "");
  const applyingBusy = busy && !restoringBusy;
  const restoreVerified = lastRestore?.restoration_verified === true ||
    lastRestore?.status === "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED";
  const phaseItems = [
    {
      id: "baseline", label: "1 Baseline acquisition",
      state: observation.active ? "done" : "active",
      detail: `${observation.baseline_sample_count ?? 0} samples / ` +
        `${formatSeconds(observation.baseline_duration_s)}`,
    },
    {
      id: "application", label: "2 Verified application",
      state: applyingBusy ? "active" : (observation.active ? "done" : "pending"),
      detail: observation.last_verified_at
        ? `Verified ${formatTimestamp(observation.last_verified_at)}`
        : (lastApply?.request_status === "success"
          ? `Verified ${formatTimestamp(lastApply.requested_at)}` : "No verified write yet"),
    },
    {
      id: "settling", label: "3 Settling",
      state: observation.settling_active ? "active" :
        (observation.active ? "done" : "pending"),
      detail: observation.settling_active
        ? `${formatSeconds(Math.max(0,
          Number(observation.settling_window_s ?? 10) -
          Number(observation.since_verified_s ?? 0)))} remaining ` +
          `(window ${formatSeconds(observation.settling_window_s ?? 10)})`
        : (observation.active ? "Complete" : "Starts after verified application"),
    },
    {
      id: "observation", label: "4 Observation",
      state: workflowPhase === "observing" && !restoringBusy ? "active" :
        (observation.active && (observation.observation_sample_count || 0) > 0
          ? "done" : "pending"),
      detail: `${observation.observation_sample_count ?? 0} samples / ` +
        `${formatSeconds(observation.observation_duration_s)} ` +
        `(covered ${formatSeconds(observation.observation_covered_s)})`,
    },
    {
      id: "restoration", label: "5 Restoration",
      state: restoringBusy ? "active" :
        (restoreVerified && !restoration.required ? "done" :
          (restoration.required ? "available" : "pending")),
      detail: restoringBusy ? "Restoring exact original configuration…" :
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
      title: item.detail,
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
  const observationText = observation.active
    ? `Observation ${observation.observation_sample_count ?? 0} samples / ` +
      `${formatSeconds(observation.observation_duration_s)} ` +
      `(covered ${formatSeconds(observation.observation_covered_s)})`
    : `Baseline acquisition ${observation.baseline_sample_count ?? 0} samples / ` +
      `${formatSeconds(observation.baseline_duration_s)}`;
  const verifiedText = observation.last_verified_at
    ? `Last verified ${formatTimestamp(observation.last_verified_at)}`
    : "No verified physical application yet";
  const settleText = observation.settling_active
    ? ` · Settling ${formatSeconds(Math.max(0,
      Number(observation.settling_window_s ?? 10) -
      Number(observation.since_verified_s ?? 0)))} remaining`
    : "";
  sameText(e.workflowSummary,
    `Baseline captured ${formatTimestamp(baselineCaptured)} · baseline window ` +
    `${baselineWindowText} · ${observationText} · ${verifiedText}${settleText}`);

  const baselineTotal = evaluation?.baseline_total_import_w ??
    envelope.baseline_total_import_w;
  const baselinePhases = evaluation?.baseline_phase_import_w ??
    envelope.baseline_phase_import_w ?? [];
  sameText(e.criteriaCurrent,
    `Baseline total ${formatNumber(baselineTotal, "W")} · phases ` +
    `${baselinePhases.map((value, index) =>
      `L${index + 1} ${formatNumber(value, "W")}`).join(" / ")} · ` +
    `phase ${observation.phase || "baseline"} (workflow ${workflowPhase})`);

  if (!evaluation || !Array.isArray(evaluation.criteria_rows) ||
      !evaluation.criteria_rows.length) {
    e.criteriaRows.replaceChildren(el("p",
      {className: "control-note control-note-compact"},
      criteria.note || "No active criteria evaluation."));
    return;
  }
  const table = el("table", {className: "control-criteria-table"});
  const headRow = el("tr");
  for (const heading of ["Criterion", "Actual", "Threshold", "Baseline",
                         "Interval", "Current / historical violation"]) {
    headRow.append(el("th", {}, heading));
  }
  const thead = el("thead");
  thead.append(headRow);
  const tbody = el("tbody");
  for (const row of evaluation.criteria_rows) {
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
    for (const key of ["authorizeStart", "startSession", "cancelAuth", "modeSelect",
                       "modeApply", "bupApply", "restoreFinish", "remoteApply"]) {
      if (e[key]) e[key].disabled = true;
    }
    if (e.remoteValue) e.remoteValue.disabled = true;
    if (e.remoteSlider) e.remoteSlider.disabled = true;
    for (const row of Object.values(e.scheduleRows || {})) {
      row.slider.disabled = true;
      row.number.disabled = true;
    }
    return;
  }
  const manual = payload.manual_research || {};
  const session = payload.session;
  renderStatus(payload, manual, session);
  renderAuthorization(payload, manual, session);
  renderSettings(payload, manual, session);
  renderExperiment(payload, manual, session);
}

async function refresh() {
  if (!state.active || !state.deviceId || state.inFlight) return;
  const generation = state.generation;
  const deviceId = state.deviceId;
  state.inFlight = true;
  const controller = new AbortController();
  state.controller = controller;
  try {
    const data = await interactiveControlState(deviceId, controller.signal);
    if (generation !== state.generation || deviceId !== state.deviceId || !state.active) return;
    if (!data || data.contract !== "interactive_physical_control_v1" ||
        data.device_id !== deviceId || !Array.isArray(data.parameters)) {
      throw new Error("Invalid or mismatched interactive control response");
    }
    state.control = data;
    state.controlDeviceId = deviceId;
    state.error = false;
    queueRender();
  } catch (error) {
    if (error?.name === "AbortError" || generation !== state.generation ||
        deviceId !== state.deviceId) return;
    state.error = true;
    queueRender();
  } finally {
    if (state.controller === controller) {
      state.inFlight = false;
      state.controller = null;
    }
  }
}

async function runAction(label, fn) {
  if (!state.active || !state.deviceId || state.busy) return;
  const deviceId = state.deviceId;
  state.busy = true;
  state.message = `${label}…`;
  render();
  try {
    const result = await fn(deviceId);
    applyControlResult(result);
    return result;
  } catch (error) {
    state.message = `${label} failed: ${error?.message || error}`;
    return null;
  } finally {
    state.busy = false;
    if (state.active && state.deviceId === deviceId) render();
  }
}

async function authorizeRestoration() {
  const e = state.elements;
  const body = {
    operator: e.operatorInput.value.trim() || "owner-on-site",
    operator_on_site: e.confirmOnsite.checked,
    independent_shutdown_ready: e.confirmShutdown.checked,
    explicit_write_authorization: e.confirmWrite.checked,
  };
  const result = await runAction("Authorize exact-original restoration", id =>
    interactiveControlRestorationAuthorization(id, body));
  if (result?.request_status === "success") {
    state.authDialogOpen = false;
    e.confirmOnsite.checked = false;
    e.confirmShutdown.checked = false;
    e.confirmWrite.checked = false;
    state.message = "Restoration-only authorization confirmed. Restoring the exact " +
      "captured original settings; experimental changes remain disabled…";
    render();
    await restoreAndFinish();
    return;
  }
  if (result) {
    state.message = `Restoration authorization refused: ${result.error_message || result.error_category}`;
  }
  render();
}

async function authorizeAndStart() {
  if (!state.active || !state.deviceId || state.busy) return;
  const e = state.elements;
  const deviceId = state.deviceId;
  const body = {
    operator: e.operatorInput.value.trim() || "owner-on-site",
    experiment_id: e.experimentInput.value.trim() || "manual-research-control",
    max_commands: Number(e.maxCommandsInput.value),
    max_session_duration_s: Number(e.durationInput.value),
    validity_s: Number(e.validityInput.value),
    operator_on_site: e.confirmOnsite.checked,
    independent_shutdown_ready: e.confirmShutdown.checked,
    explicit_write_authorization: e.confirmWrite.checked,
  };
  state.busy = true;
  state.message = "Creating short-lived owner-only authorization and starting session…";
  render();
  try {
    const authResult = await interactiveControlAuthorization(deviceId, body);
    applyControlResult(authResult);
    if (authResult.request_status !== "success") {
      state.message = `Authorization refused: ${authResult.error_message || authResult.error_category || "invalid request"}`;
      return;
    }
    const sessionResult = await interactiveControlSession(deviceId, {
      operator: body.operator, experiment_id: body.experiment_id,
      note: "Operator manual control via Inverter Control workspace",
    });
    applyControlResult(sessionResult);
    if (sessionResult.request_status !== "success") {
      state.message = `Session start refused: ${sessionResult.error_message || sessionResult.error_category || "failure"}`;
      try {
        const revoke = await interactiveControlAuthorizationRevoke(deviceId);
        applyControlResult(revoke);
      } catch (error) {
        state.message += ` · authorization cleanup failed: ${error?.message || error}`;
      }
      return;
    }
    clearScheduleDrafts();
    state.modeDraft = null;
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    e.confirmOnsite.checked = false;
    e.confirmShutdown.checked = false;
    e.confirmWrite.checked = false;
    state.message = "Authorized session active with fresh telemetry and continuous acquisition. Original configuration captured; no physical command written.";
  } catch (error) {
    state.message = `Authorize & start failed: ${error?.message || error}`;
  } finally {
    state.busy = false;
    if (state.active && state.deviceId === deviceId) render();
  }
}

async function startAuthorizedSession() {
  const e = state.elements;
  const operator = e.operatorInput.value.trim() || "owner-on-site";
  const experimentId = e.experimentInput.value.trim() || "manual-research-control";
  const result = await runAction("Start authorized session", deviceId =>
    interactiveControlSession(deviceId, {operator, experiment_id: experimentId,
      note: "Operator manual control via Inverter Control workspace"}));
  if (result?.request_status === "success") {
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    state.message = "Authorized session active with fresh telemetry and continuous acquisition. Original configuration captured; no physical command written.";
  } else if (result) {
    state.message = `Session start refused: ${result.error_message || result.error_category || "failure"}`;
  }
}

async function cancelAuthorization() {
  const result = await runAction("Cancel authorization", deviceId =>
    interactiveControlAuthorizationRevoke(deviceId));
  if (result?.request_status === "success") {
    state.message = "Authorization removed. No physical write was transmitted.";
    state.authFormInitialized = false;
  } else if (result) {
    state.message = `Cancel authorization refused: ${result.error_message || result.error_category || "failure"}`;
  }
}

async function runPhysicalSequence(values, label) {
  if (!state.active || !state.deviceId || state.busy) return;
  const deviceId = state.deviceId;
  state.busy = true;
  state.message = `${label}: validating and reviewing…`;
  render();
  try {
    const proposed = await interactiveControlPropose(deviceId, values);
    applyControlResult(proposed);
    if (proposed.request_status !== "success") {
      state.message = `${label} proposal refused: ${proposed.error_message || proposed.error_category || "validation failed"}`;
      return;
    }
    const reviewed = await interactiveControlReview(deviceId);
    applyControlResult(reviewed);
    if (reviewed.review?.executable !== true) {
      const reasons = (reviewed.review?.non_executable_reasons || []).filter(Boolean);
      state.message = `${label} review not executable: ${reviewed.review?.status || "review only"}` +
        (reasons.length ? ` — ${reasons.join(" ")}` : "");
      return;
    }
    const applied = await interactiveControlApply(deviceId);
    applyControlResult(applied);
    if (applied.request_status === "success" && applied.physical_transmission === true) {
      clearScheduleDrafts();
      state.modeDraft = null;
      if (values && Object.prototype.hasOwnProperty.call(
            values, "reactive_power_setpoint_raw")) {
        state.remoteDraftValue = null;
      }
      const readback = applied.readback || {};
      const value = readback.decoded !== undefined ? readback.decoded : readback.value;
      state.message = `${label} applied and verified · verified readback ` +
        `${describeReadbackValue(value)} · observed ${formatTimestamp(readback.observed_at)} · ` +
        `readback ${readback.match === true ? "verified" : "not verified"}`;
    } else if (applied.request_status === "success") {
      state.message = `${label} completed without physical transmission (${applied.status || "already original"}).`;
    } else {
      const blockers = (applied.blockers || []).map(item => item.code).filter(Boolean);
      state.message = `${label} not applied: ${applied.status || applied.error_category || "restricted"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
    }
  } catch (error) {
    state.message = `${label} failed: ${error?.message || error}`;
  } finally {
    state.busy = false;
    if (state.active && state.deviceId === deviceId) render();
  }
}

async function applyMode() {
  const e = state.elements;
  const value = state.modeDraft !== null ? state.modeDraft : Number(e.modeSelect.value);
  if (![0, 3].includes(Number(value))) {
    state.message = "Mode rejected: select Self-use (0) or Passive (3).";
    render();
    return;
  }
  await runPhysicalSequence({energy_storage_mode: Number(value)},
    Number(value) === 3 ? "Mode 3 · Passive" : "Mode 0 · Self-use");
}

async function applyRemotePower() {
  const payload = currentPayload();
  if (!payload) return;
  const e = state.elements;
  const mode = "reactive_q";
  const engineeringValue = Number(e.remoteValue.value);
  const spec = remoteModeSpec(payload, mode);
  if (!Number.isFinite(engineeringValue) ||
      engineeringValue < Number(e.remoteValue.min) ||
      engineeringValue > Number(e.remoteValue.max)) {
    state.message = `Reactive Q target must be within ${e.remoteValue.min}..${e.remoteValue.max} ${spec.unit}.`;
    render();
    return;
  }
  const rawSteps = engineeringValue / spec.scale;
  if (Math.abs(rawSteps - Math.round(rawSteps)) > 1e-6) {
    state.message = `Reactive Q target resolution is 0.1 % (one raw step); ` +
      `${engineeringValue} % is not a valid 0.1 % target.`;
    render();
    return;
  }
  const values = buildRemoteProposal(payload, mode, engineeringValue);
  if (!values) {
    state.message = "Verified 0x1105–0x1109 readbacks are incomplete; AC regulation proposal refused.";
    render();
    return;
  }
  const labels = {reactive_q: "Reactive Q", power_factor: "Power factor",
    import_limit: "Active import limit"};
  await runPhysicalSequence(values, `${labels[mode]} ${engineeringValue} ${spec.unit}`);
}

async function applyBup() {
  const payload = currentPayload();
  const manual = payload?.manual_research || {};
  const session = payload?.session || null;
  const values = scheduleControlValues(payload, manual, session);
  const reason = scheduleApplyReason(payload, manual, session, values);
  if (reason) {
    state.message = reason;
    render();
    return;
  }
  const current = scheduleVerifiedValues(manual, session);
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
  const manual = currentPayload()?.manual_research || {};
  const restoration = manual.restoration || {};
  if (restoration.required && manual.restoration_renewal_available) {
    state.authDialogOpen = true;
    state.authDialogDismissed = false;
    state.message = "Experimental authorization is expired, exhausted or unavailable, " +
      "but the inverter still differs from the original captured settings. " +
      "Confirm on-site presence, independent shutdown readiness and explicit " +
      "restoration authorization to proceed. No experimental changes are allowed.";
    render();
    return;
  }
  state.busy = true;
  state.message = "Restore and finish: restoring original configuration…";
  render();
  try {
    const reconciled = Boolean(state.control?.session?.recovery_requires_reconciliation);
    let restored = reconciled && !restoration.required
      ? await interactiveControlReconcile(deviceId)
      : await interactiveControlRestore(deviceId);
    applyControlResult(restored);
    if (restored.request_status !== "success" ||
        !(restored.restoration_verified === true || restored.status === "ALREADY_ORIGINAL_NO_WRITE")) {
      if (restored.status === "REFUSED_AUTHORIZATION_INVALID" &&
          currentPayload()?.manual_research?.restoration_renewal_available) {
        state.authDialogOpen = true;
        state.authDialogDismissed = false;
        state.message = "Experimental authorization expired or unavailable. " +
          "Confirm restoration-only authorization to restore the exact captured " +
          "original settings and finish. Experimental changes remain disabled.";
        return;
      }
      const blockers = (restored.blockers || []).map(item => item.code).filter(Boolean);
      state.message = `Restore refused/failed — session remains active: ${restored.status || restored.error_category || "failure"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
      return;
    }
    if (state.control?.session?.recovery_requires_reconciliation) {
      restored = await interactiveControlReconcile(deviceId);
      applyControlResult(restored);
      if (restored.request_status !== "success" ||
          restored.restoration_verified !== true) {
        state.message = "Restoration verified, but fresh read-only reconciliation " +
          `did not confirm the original configuration: ${restored.error_category || restored.status || "failure"}`;
        return;
      }
    }
    const ended = await interactiveControlEnd(deviceId, {revoke_authorization: true});
    applyControlResult(ended);
    if (ended.request_status !== "success") {
      state.message = `Restoration verified but session end refused: ${ended.error_message || ended.error_category || ended.status || "failure"}`;
      return;
    }
    clearScheduleDrafts();
    state.modeDraft = null;
    state.remoteDraftValue = null;
    state.remoteInputsInitialized = false;
    state.samples = [];
    state.lastSampleKey = null;
    state.eventSignature = null;
    state.authFormInitialized = false;
    state.authDialogOpen = false;
    state.authDialogDismissed = false;
    e.confirmOnsite.checked = false;
    e.confirmShutdown.checked = false;
    e.confirmWrite.checked = false;
    state.message = `Original configuration restored and verified (${restored.status}); session finished and authorization removed.` +
      (ended.authorization_revoked ? "" : " · authorization file was already absent.");
  } catch (error) {
    state.message = `Restore and finish failed: ${error?.message || error}`;
  } finally {
    state.busy = false;
    if (state.active && state.deviceId === deviceId) render();
  }
}

async function saveResearchEnvelope(recaptureBaseline) {
  if (!state.active || !state.deviceId || state.busy) return;
  const payload = {};
  for (const [key, input] of Object.entries(state.elements.criteriaInputs || {})) {
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      state.message = `Grid-import criteria rejected: ${key} must be finite.`;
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
    state.message = recaptureBaseline
      ? `Research baseline recaptured (${formatSeconds(envelope.baseline_window_duration_s)}, ` +
        `${envelope.baseline_sample_count ?? "—"} samples) and bounded criteria updated.`
      : "Bounded experimental grid-import criteria updated; breach history reset.";
  } else if (result) {
    state.message = `Criteria update refused: ${result.error_message || result.error_category || "invalid request"}`;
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

if (typeof window !== "undefined") {
  window.addEventListener("ari:measurement-cycle", onMeasurementCycle);
  window.addEventListener("ari:baseline-change", () => queueRender());
}

export async function loadControlWorkspace(deviceId) {
  if (!state.host) {
    state.host = document.getElementById("control-body");
    if (!state.host) return;
  }
  const changed = state.deviceId !== deviceId;
  if (changed) resetWorkspaceForDevice(deviceId);
  if (!state.mounted) mountSkeleton();
  state.active = true;
  if (changed) state.generation++;
  if (state.timers.refresh === null) {
    state.timers.refresh = setInterval(() => {
      if (state.active && !state.inFlight) refresh();
    }, REFRESH_MS);
  }
  if (changed) {
    render();
    await refresh();
  } else {
    render();
    refresh();
  }
}

export function pauseControlWorkspace() {
  if (!state.active && state.timers.refresh === null && state.controller === null) return;
  state.active = false;
  if (state.timers.refresh !== null) {
    clearInterval(state.timers.refresh);
    state.timers.refresh = null;
  }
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
    state.selectedDevice = deviceId;
    if (!panel.hidden) loadControlWorkspace(deviceId).catch(console.error);
  });
  // Initialize device from the current selector if already populated.
  const select = document.getElementById("device-select");
  if (select?.value) state.selectedDevice = select.value;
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
  host.append(details);
  try {
    const payload = await interactiveControlState(deviceId);
    const manual = payload.manual_research || {};
    const session = payload.session;
    const lines = [];
    lines.push(`Device: ${payload.device_id} · ${payload.device_name} · firmware ${payload.firmware || "—"} · protocol ${payload.protocol_version || "—"}`);
    lines.push(`Control allowed: ${payload.control_allowed}${payload.control_forbidden_reason ? " · " + payload.control_forbidden_reason : ""}`);
    lines.push(`Readiness: ${payload.readiness?.overall_status || "—"} · write authorized: ${payload.readiness?.physical_write_authorized}`);
    lines.push(`Restrictions: ${(payload.restrictions || []).map(item => item.code).join(", ") || "(none)"}`);
    if (session) {
      lines.push(`Session: ${session.session_id} · audit ${session.audit_session_id || "—"} · ${session.status}`);
      lines.push(`Operator: ${session.operator} · experiment: ${session.experiment_id}`);
      lines.push(`Started: ${session.started_at} · baseline: ${session.baseline?.captured_at || session.baseline?.timestamp || "—"}`);
      lines.push(`Original values: ${JSON.stringify(session.original_values)}`);
      lines.push(`Current verified values: ${JSON.stringify(session.current_verified_values)}`);
      lines.push(`Proposed values: ${JSON.stringify(session.proposed_values)}`);
      if (session.last_apply) {
        lines.push("", `Last apply: ${session.last_apply.status} · executed=${session.last_apply.executed} · physical_transmission=${session.last_apply.physical_transmission}`);
        lines.push(`Message: ${session.last_apply.message || ""}`);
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
    lines.push("", `Grid-import criteria envelope: ${JSON.stringify(manual.grid_import_criteria?.envelope || null)}`);
    lines.push(`Grid-import criteria evaluation: ${JSON.stringify(manual.grid_import_criteria?.evaluation || null)}`);
    lines.push(`Integrated energy: ${JSON.stringify(manual.integrated_energy || null)}`);
    lines.push("", `Authorization: ${JSON.stringify(manual.authorization || {})}`);
    lines.push(`Continuous acquisition: ${JSON.stringify(manual.continuous_acquisition || {})}`);
    lines.push(`Recent events: ${JSON.stringify(payload.recent_events || [])}`);
    pre.textContent = lines.join("\n");
  } catch (error) {
    pre.textContent = `Inverter control diagnostics unavailable: ${error?.message || error}`;
  }
}
