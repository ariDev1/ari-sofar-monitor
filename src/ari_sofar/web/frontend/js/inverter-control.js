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
import {renderTimeSeriesChart} from "./chart.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 1500;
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
  const shell = el("div", {className: "control-shell"});

  // Status strip
  const statusBand = el("section", {className: "control-status-band"});
  const statusLeft = el("div", {className: "control-status-head"});
  const statusBadge = el("span", {className: "control-status-badge", id: "control-status-badge"}, "Loading");
  const statusText = el("span", {className: "control-status-text", id: "control-status-text"}, "Loading inverter control state…");
  const authOpen = el("button", {type: "button", className: "control-auth-open",
    id: "control-authorize-open", "aria-expanded": "false"}, "Authorize session…");
  statusLeft.append(statusBadge, statusText, authOpen);
  const statusHints = el("div", {className: "control-session-grid"});
  const sessionState = el("span", {id: "control-session-state"}, "Session: —");
  const authorizationState = el("span", {id: "control-authorization-state"}, "Authorization: —");
  const budgetState = el("span", {id: "control-budget-state"}, "Command budget: —");
  const acquisitionState = el("span", {id: "control-acquisition-state"}, "Acquisition: —");
  const liveTimestamp = el("span", {id: "control-live-timestamp"}, "Live frame: —");
  statusHints.append(sessionState, authorizationState, budgetState, acquisitionState, liveTimestamp);
  const message = el("p", {className: "control-message", id: "control-message",
    role: "status", "aria-live": "polite"}, "");
  statusBand.append(statusLeft, statusHints, message);

  const layout = el("div", {className: "control-layout"});
  const controlsColumn = el("div", {className: "control-column"});
  const liveColumn = el("div", {className: "control-column"});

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

  // Settings card
  const settingsCard = el("section", {className: "control-card", id: "control-settings-card"});
  settingsCard.append(el("h3", {}, "Manual inverter settings"));
  const settingsStatus = el("p", {className: "control-note", id: "control-settings-status"}, "—");
  settingsCard.append(settingsStatus);

  const modeBlock = el("div", {className: "control-setting-block"});
  const modeHeading = el("div", {className: "control-setting-heading"});
  modeHeading.append(el("h4", {}, "Operating mode"), el("span", {className: "control-actual-line", id: "control-mode-actual"}, "Actual: —"));
  const modeRow = el("div", {className: "control-setting-row"});
  const modeSelect = el("select", {id: "control-mode-select", "aria-label": "Inverter operating mode"});
  modeSelect.append(el("option", {value: "0"}, "0 · Self-use"),
                     el("option", {value: "3"}, "3 · Passive"));
  const modeApply = el("button", {type: "button", className: "control-apply", id: "control-mode-apply"}, "Apply mode");
  const modeVerified = el("span", {className: "control-verified", id: "control-mode-verified"}, "Verified: —");
  modeRow.append(modeSelect, modeApply);
  modeBlock.append(modeHeading, modeRow, modeVerified,
    el("p", {className: "control-note"}, "Passive mode uses the stored Passive schedule; timeout fallback remains disabled (0/0)."));

  const scheduleBlock = el("div", {className: "control-setting-block", id: "control-schedule-block"});
  const scheduleHeading = el("div", {className: "control-setting-heading"});
  scheduleHeading.append(el("h4", {}, "Passive schedule targets — Gdes / Blo / Bup"),
    el("span", {className: "control-actual-line"}, "exact six-word FC16 0x1187/6"));
  scheduleBlock.append(scheduleHeading);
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
    scheduleBlock.append(row);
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
  scheduleBlock.append(
    el("p", {className: "control-note"},
      "One exact six-word FC16 0x1187/6 block: Gdes + import / − export, Blo + charge / − discharge, " +
      "Bup 0–400 W max charge. Blo <= Bup is enforced; Passive Mode must be verified first."),
    scheduleActions, bupReadback);

  const remoteBlock = el("section", {className: "control-advanced-box control-remote-block", id: "control-remote-block"});
  const remoteHeading = el("div", {className: "control-setting-heading"});
  remoteHeading.append(el("h4", {}, "Real-time AC regulation — 0x1105/5"),
    el("span", {className: "control-actual-line"}, "single contiguous five-word FC16 block"));
  const remoteRow = el("div", {className: "control-setting-row"});
  const remoteMode = el("select", {id: "control-remote-mode", "aria-label": "Remote power target"});
  remoteMode.append(
    el("option", {value: "reactive_q"}, "Reactive Q target (flags bit1)"),
    el("option", {value: "power_factor"}, "Power factor target (flags bit1+bit2)"),
    el("option", {value: "import_limit"}, "Active input limit (flags bit0)"));
  const remoteValue = el("input", {type: "number", id: "control-remote-value",
    step: "0.1", value: "0", "aria-label": "Remote AC regulation target value"});
  const remoteUnit = el("span", {className: "control-unit", id: "control-remote-unit"}, "%");
  const remoteApply = el("button", {type: "button", className: "control-apply",
    id: "control-remote-apply"}, "Apply AC regulation");
  remoteRow.append(remoteMode, remoteValue, remoteUnit, remoteApply);
  const remoteVerified = el("span", {className: "control-verified", id: "control-remote-verified"},
    "Verified block: —");
  const remoteNote = el("p", {className: "control-note", id: "control-remote-note"},
    "One atomic block write; flags are derived for the selected target and other setpoints preserved from verified state. " +
    "Self-use/on-grid only for first commissioning; exact original five-word restore on Restore and finish. 0x110A/0x110B remain read-only.");
  remoteBlock.append(remoteHeading, remoteRow, remoteVerified, remoteNote);
  settingsCard.append(modeBlock, scheduleBlock);

  const restoreRow = el("div", {className: "control-restore-row"});
  const restorationState = el("p", {className: "control-note", id: "control-restoration-state"}, "—");
  const restoreFinish = el("button", {type: "button", className: "control-restore-button",
    id: "control-restore-finish"}, "Restore original configuration & finish");
  restoreRow.append(restorationState, restoreFinish);
  const gridBreach = el("p", {className: "control-breach", id: "control-grid-breach"}, "");
  settingsCard.append(gridBreach, restoreRow);

  controlsColumn.append(settingsCard);

  // Live measurements card
  const liveCard = el("section", {className: "control-card", id: "control-live-card"});
  liveCard.append(el("h3", {}, "Live electrical measurements"));
  const liveGrid = el("div", {className: "control-live-grid", id: "control-live-grid"});
  for (const [key, label, unit] of LIVE_FIELDS) liveGrid.append(metricCard(key, label, unit));
  const energyOne = el("p", {className: "control-note", id: "control-energy-session"}, "Session energy: —");
  const energyTwo = el("p", {className: "control-note", id: "control-energy-window"}, "Current setting energy: —");
  const reactiveObservation = el("p", {className: "control-note", id: "control-reactive-observation"},
    "Reactive observation: —");
  liveCard.append(liveGrid, energyOne, energyTwo, reactiveObservation);

  // Graphs card
  const graphCard = el("section", {className: "control-card", id: "control-graphs-card"});
  graphCard.append(el("h3", {}, "Live response graphs"));
  const graphWrap = el("div", {className: "control-graph-grid"});
  const powerPlot = svgEl("svg", {className: "control-chart", id: "control-power-plot",
    viewBox: "0 0 640 220", role: "img", "aria-label": "Live battery, PV, PCC and inverter power trend"});
  const phasePlot = svgEl("svg", {className: "control-chart", id: "control-phase-plot",
    viewBox: "0 0 640 220", role: "img", "aria-label": "Live PCC phase active power trend"});
  const powerLegend = el("div", {className: "control-chart-legend", id: "control-power-legend"});
  for (const [, label, cls] of POWER_SERIES) {
    const item = el("span", {className: `control-legend-${cls}`});
    item.append(el("i", {}), el("span", {}, label));
    powerLegend.append(item);
  }
  const phaseLegend = el("div", {className: "control-chart-legend", id: "control-phase-legend"});
  for (const [, label, cls] of PHASE_SERIES) {
    const item = el("span", {className: `control-legend-${cls}`});
    item.append(el("i", {}), el("span", {}, label));
    phaseLegend.append(item);
  }
  const powerFigure = el("figure", {className: "control-chart-figure"});
  powerFigure.append(el("figcaption", {}, "Power trend (W)"), powerPlot, powerLegend);
  const phaseFigure = el("figure", {className: "control-chart-figure"});
  phaseFigure.append(el("figcaption", {}, "PCC phase trend (W)"), phasePlot, phaseLegend);
  graphWrap.append(powerFigure, phaseFigure);
  graphCard.append(graphWrap);

  liveColumn.append(liveCard, graphCard);
  layout.append(controlsColumn, liveColumn);

  // Advanced section
  const advanced = el("details", {className: "control-advanced", id: "control-advanced"});
  advanced.append(el("summary", {}, "Advanced · diagnostics, raw registers, protocol information & audit"));
  const advancedBody = el("div", {className: "control-advanced-body"});
  const advancedTop = el("div", {className: "control-advanced-grid"});
  const readinessPre = el("pre", {className: "control-pre", id: "control-advanced-readiness"}, "No readiness data.");
  const restrictionsPre = el("pre", {className: "control-pre", id: "control-advanced-restrictions"}, "No restriction data.");
  const reviewPre = el("pre", {className: "control-pre", id: "control-advanced-review"}, "No review data.");
  const sessionPre = el("pre", {className: "control-pre", id: "control-advanced-session"}, "No session data.");
  const timingPre = el("pre", {className: "control-pre", id: "control-advanced-timing"}, "No command timing data.");
  for (const [title, node] of [
    ["Command-specific readiness & diagnostics", readinessPre],
    ["Exact restrictions", restrictionsPre],
    ["Proposal review, restoration plan & last command details", reviewPre],
    ["Session, authorization & protocol details", sessionPre],
    ["Apply / mode change phase timing breakdown", timingPre],
  ]) {
    const box = el("section", {className: "control-advanced-box"});
    box.append(el("h4", {}, title), node);
    advancedTop.append(box);
  }
  advancedBody.append(advancedTop);
  advancedBody.append(remoteBlock);

  const paramBox = el("section", {className: "control-advanced-box"});
  paramBox.append(el("h4", {}, "Inverter parameters, actual raw readbacks & provenance"));
  const paramTable = el("table", {className: "control-table", id: "control-advanced-parameter-table"});
  const paramHead = el("tr");
  for (const title of ["Parameter / register", "Actual physical readback", "Proposed",
                       "Range / sign / evidence", "Availability / restriction", "Latest verified readback"]) {
    paramHead.append(el("th", {}, title));
  }
  const paramBody = el("tbody", {id: "control-advanced-parameter-body"});
  const paramThead = el("thead");
  paramThead.append(paramHead);
  paramTable.append(paramThead, paramBody);
  paramBox.append(paramTable);
  advancedBody.append(paramBox);

  const acBox = el("section", {className: "control-advanced-box"});
  acBox.append(el("h4", {}, "AC Power Regulation evidence — ARI and Labor actual readbacks"));
  const acTable = el("table", {className: "control-table", id: "control-advanced-ac-table"});
  const acHead = el("tr");
  for (const title of ["Setting / register", "ARI actual", "Labor actual",
                       "Documented meaning / range", "Proposal", "Availability / restriction"]) {
    acHead.append(el("th", {}, title));
  }
  const acBody = el("tbody", {id: "control-advanced-ac-body"});
  const acThead = el("thead");
  acThead.append(acHead);
  acTable.append(acThead, acBody);
  acBox.append(acTable);
  advancedBody.append(acBox);

  const criteriaBox = el("section", {className: "control-advanced-box"});
  criteriaBox.append(el("h4", {}, "Experimental grid-import criteria (bounded session envelope)"));
  const criteriaRow = el("div", {className: "control-criteria-grid", id: "control-criteria-row"});
  const criteriaInputs = {};
  for (const [key, label] of [
    ["total_margin_w", "Total margin (W)"],
    ["phase_margin_w", "Phase margin (W)"],
    ["rolling_total_margin_w", "Rolling total margin (W)"],
    ["rolling_phase_margin_w", "Rolling phase margin (W)"],
    ["energy_margin_wh", "Window energy margin (Wh)"],
  ]) {
    const input = el("input", {type: "number", id: `control-criteria-${key}`,
      step: key === "energy_margin_wh" ? "0.05" : "1"});
    criteriaInputs[key] = input;
    const labelNode = el("label", {className: "control-field", for: input.id});
    labelNode.append(el("span", {}, label), input);
    criteriaRow.append(labelNode);
  }
  const criteriaButtons = el("div", {className: "control-button-row"});
  const criteriaSave = el("button", {type: "button", id: "control-criteria-save"}, "Update criteria");
  const baselineRecapture = el("button", {type: "button", id: "control-baseline-recapture"}, "Recapture baseline");
  criteriaButtons.append(criteriaSave, baselineRecapture);
  const gridEvaluation = el("p", {className: "control-note", id: "control-grid-evaluation"}, "—");
  criteriaBox.append(criteriaRow, criteriaButtons, gridEvaluation);
  advancedBody.append(criteriaBox);

  const eventBox = el("section", {className: "control-advanced-box"});
  eventBox.append(el("h4", {}, "Audit & command event markers"));
  const eventTable = el("table", {className: "control-table", id: "control-advanced-event-table"});
  const eventHead = el("tr");
  for (const title of ["Time", "Event", "Label", "Physical transmission", "Details"]) {
    eventHead.append(el("th", {}, title));
  }
  const eventBody = el("tbody", {id: "control-advanced-event-body"});
  const eventThead = el("thead");
  eventThead.append(eventHead);
  eventTable.append(eventThead, eventBody);
  eventBox.append(eventTable);
  advancedBody.append(eventBox);

  advanced.append(advancedBody);
  shell.append(statusBand, layout, advanced, authModal);
  host.append(shell);

  state.elements = {
    statusBadge, statusText, sessionState, authorizationState, budgetState,
    acquisitionState, liveTimestamp, message,
    authOpen, authModal, authClose, authCard,
    authSummary, authForm, authSetupNote, operatorInput, experimentInput,
    maxCommandsInput, durationInput, validityInput,
    confirmOnsite, confirmShutdown, confirmWrite, confirmWriteText,
    authorizeStart, authorizeRestore, startSession, cancelAuth, authStatusDetail,
    settingsStatus, modeHeading, modeActual: modeHeading.querySelector("#control-mode-actual") || document.getElementById("control-mode-actual"),
    modeSelect, modeApply, modeVerified,
    remoteMode, remoteValue, remoteUnit, remoteApply, remoteVerified,
    scheduleRows, bupSlider: scheduleRows.bup_w.slider,
    bupNumber: scheduleRows.bup_w.number, bupApply,
    bupModeHint, bupReadback, restorationState, restoreFinish, gridBreach,
    energyOne, energyTwo, reactiveObservation, powerPlot, phasePlot,
    readinessPre, restrictionsPre, reviewPre, sessionPre, timingPre,
    paramBody, acBody, criteriaInputs, criteriaSave, baselineRecapture,
    gridEvaluation, eventBody, advanced,
  };
  // The compact actual line is stored by id; assign directly for robustness.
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
  remoteMode.addEventListener("change", () => {
    state.remoteDraftMode = remoteMode.value;
    state.remoteDraftValue = null;
    render();
  });
  remoteValue.addEventListener("input", () => {
    const value = Number(remoteValue.value);
    state.remoteDraftValue = Number.isFinite(value) ? value : null;
  });
  remoteApply.addEventListener("click", () => applyRemotePower());
  bupApply.addEventListener("click", () => applyBup());
  modeApply.addEventListener("click", () => applyMode());
  authOpen.addEventListener("click", () => {
    state.authDialogOpen = true;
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
  advanced.addEventListener("toggle", () => {
    if (advanced.open) render();
  });
  criteriaSave.addEventListener("click", () => saveResearchEnvelope(false));
  baselineRecapture.addEventListener("click", () => saveResearchEnvelope(true));
  for (const input of Object.values(criteriaInputs)) {
    input.addEventListener("input", () => { state.criteriaDirty = true; });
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
      ? `Server-enforced bounds: up to ${limits.max_commands ?? 30} commands total (including restoration), ` +
        `${limits.max_session_duration_s ?? 1800} s session, ${limits.max_validity_s ?? 2700} s validity. ` +
        `Exact reviewed scopes: mode 0x1110/1 {0,3} and schedule 0x1187/6 ${scheduleBoundsText(setupBounds)}.`
      : `Authorization setup unavailable: ${setup.error || "server template not configured"}`);
  sameText(e.confirmWriteText,
    manual.restoration_renewal_available
      ? "I explicitly authorize restoration ONLY of this session's immutable captured " +
        "original six-word scheduling block and operating mode. No experimental adjustments."
      : "I explicitly authorize bounded physical writes for 0x1110/1 {0,3} and 0x1187/6 " +
        `${scheduleBoundsText(setupBounds)}. No physical write is sent until I press Apply.`);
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

function renderStatus(payload, manual, session) {
  const e = state.elements;
  const auth = manual.authorization || {};
  const restoration = manual.restoration || {};
  const hold = manual.continuous_acquisition || {};
  const allowed = Boolean(payload.control_allowed);
  let badgeText = "Loading";
  let badgeState = "idle";
  if (!allowed) {
    badgeText = "Forbidden";
    badgeState = "danger";
  } else if (session && restoration.required) {
    badgeText = "Unrestored changes";
    badgeState = "warning";
  } else if (session && auth.granted) {
    badgeText = "Session active";
    badgeState = "good";
  } else if (auth.granted) {
    badgeText = "Authorized";
    badgeState = "accent";
  } else if (state.error) {
    badgeText = "Unavailable";
    badgeState = "danger";
  } else {
    badgeText = "Locked";
    badgeState = "idle";
  }
  sameText(e.statusBadge, badgeText);
  e.statusBadge.dataset.state = badgeState;
  sameText(e.statusText, payload.control_allowed
    ? `${payload.device_name || payload.device_id} · inverter control workspace`
    : (payload.control_forbidden_reason || "Physical control unavailable for this device"));
  sameText(e.sessionState, session
    ? `Session: active ${session.session_id?.slice(0, 8) || ""}… · ${session.operator} · ${session.experiment_id}`
    : "Session: no active session");
  sameText(e.authorizationState, auth.granted
    ? `${auth.purpose === "restore_only" ? "Restoration authorization" : "Authorization"}: active · ${formatRemaining(auth.remaining_s)} remaining`
    : (manual.restoration_renewal_available
      ? "Authorization: expired/unavailable — restoration required"
      : "Authorization: not granted"));
  const sessionTime = auth.granted && auth.session_remaining_s !== null &&
    auth.session_remaining_s !== undefined ? Number(auth.session_remaining_s) : null;
  const budgetWarning = Boolean(
    (manual.restoration_renewal_available && session) ||
    (session && auth.granted && sessionTime !== null && sessionTime < 120));
  sameText(e.budgetState, auth.granted
    ? `Command budget: ${auth.commands_used}/${auth.max_commands} used · ${auth.commands_remaining} remaining (restoration reserve included) · session time ${formatRemaining(auth.session_remaining_s)}`
    : (session && manual.restoration_renewal_available
      ? "Experimental session time exhausted or authorization expired · restoration still available"
      : (session ? `Session active · ${restoration.required ? "original settings not restored" : "original settings verified"}`
        : "Command budget: unavailable without authorization")));
  e.budgetState.dataset.warning = String(budgetWarning);
  sameText(e.acquisitionState, hold.active
    ? `Fresh acquisition: active · ${formatRemaining(hold.remaining_s)} remaining`
    : `Fresh acquisition: ${hold.available ? "standby (starts with session)" : "unavailable"}`);
  sameText(e.liveTimestamp, `Live frame: ${formatTimestamp(payload.live?.timestamp)}`);
  sameText(e.message, state.message || (payload.control_allowed
    ? "No physical command is sent by opening this workspace or editing values."
    : payload.control_forbidden_reason || ""));
  if (state.error) sameText(e.message, `${state.message || ""} Temporary API failure — showing last valid state.`.trim());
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
    ? (payload.control_forbidden_reason || "Control forbidden for this device")
    : !session
      ? "Start an authorized session to enable Apply controls."
      : !authorized
        ? "Physical authorization missing, expired or not bound to this session — Apply disabled."
        : busy
          ? "Command in progress — waiting for authoritative readback…"
          : "Session active. Apply transmits one exact authorized command after fresh preflight.");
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
  sameText(e.modeActual, `Actual physical mode: ${displayedActualMode ?? "—"} (${modeLabel(displayedActualMode)})`);
  sameText(e.modeVerified, `Verified setting: ${verifiedMode ?? "—"} · options 0 Self-use / 3 Passive`);
  // Gate the six-word schedule apply on verified actual mode, authorization,
  // bounds, Blo<=Bup and the experimental grid-import criteria. The exact
  // blocking reason is always rendered in the hint, never a silent disable.
  const displayValues = scheduleControlValues(payload, manual, session, {clamp: true});
  const rawValues = scheduleControlValues(payload, manual, session);
  const verifiedValues = scheduleVerifiedValues(manual, session);
  const evaluation = manual.grid_import_criteria?.evaluation || {};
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
    row.number.value = String(value);
    row.slider.disabled = !canControl;
    row.number.disabled = !canControl;
    const actualText = formatNumber(parameter.actual_physical_value, "W");
    sameText(row.actual, `Actual: ${actualText}`);
    const rawHex = Array.isArray(parameter.actual_raw_hex)
      ? parameter.actual_raw_hex.join(" ") : "—";
    const verifiedReadback = parameter.latest_verified_readback || {};
    const readbackHex = Array.isArray(verifiedReadback.raw_hex) && verifiedReadback.raw_hex.length
      ? verifiedReadback.raw_hex.join(" ") : rawHex;
    row.actual.title = `Latest physical FC03 readback: ${actualText} · raw ${rawHex} · ` +
      `observed ${formatTimestamp(parameter.actual_observed_at)} · ` +
      `latest verified readback ${formatNumber(verifiedReadback.value, "W")} raw ${readbackHex} ` +
      `${formatTimestamp(verifiedReadback.observed_at)}`;
    sameText(row.proposed, `Proposed: ${value} W`);
    const verifiedValue = verifiedValues[spec.key];
    sameText(row.verified,
      `Verified: ${verifiedValue === null || verifiedValue === undefined ? "—" : `${verifiedValue} W`}`);
    row.row.dataset.proposed = String(value);
    row.row.dataset.verified = verifiedValue === null ? "" : String(verifiedValue);
  }
  const scheduleReason = scheduleApplyReason(payload, manual, session, rawValues);
  e.bupApply.disabled = Boolean(scheduleReason);
  e.bupApply.title = scheduleReason;
  sameText(e.bupModeHint, scheduleReason);
  e.bupModeHint.dataset.required = String(Boolean(scheduleReason));
  const lastApply = session?.last_apply || {};
  if (lastApply.readback) {
    const readbackValue = lastApply.readback.decoded ?? lastApply.readback.value;
    sameText(e.bupReadback,
      `Latest command readback: ${typeof readbackValue === "object" ? JSON.stringify(readbackValue) : readbackValue} ` +
      `(match=${lastApply.readback.match})`);
  } else {
    sameText(e.bupReadback, "Latest verified readback: " + SCHEDULE_FIELDS.map(spec => {
      const rb = parameterByKey(payload, spec.key).latest_verified_readback || {};
      return `${spec.title} ${formatNumber(rb.value, "W")}`;
    }).join(" · "));
  }
  e.bupReadback.title = SCHEDULE_FIELDS.map(spec => {
    const rb = parameterByKey(payload, spec.key).latest_verified_readback || {};
    const raw = Array.isArray(rb.raw_hex) && rb.raw_hex.length ? rb.raw_hex.join(" ") : "—";
    return `${spec.title}: ${rb.value ?? "—"} W raw ${raw} observed ${formatTimestamp(rb.observed_at)} source ${rb.source || "—"}`;
  }).join(" | ");
  const remote = payload.remote_power_control || {};
  const remoteAuthReady = Boolean(
    auth.purpose !== "restore_only" && auth.granted &&
    payload.physical_write_authorized &&
    auth.session_authorization_bound !== false && remote.authorization_bounds);
  const remoteMode = state.remoteDraftMode || "reactive_q";
  e.remoteMode.value = remoteMode;
  const remoteSpec = remoteModeSpec(payload, remoteMode);
  const remoteCurrent = remoteEngineeringValue(payload, remoteSpec.key);
  e.remoteUnit.textContent = remoteSpec.unit;
  e.remoteValue.step = String(remoteSpec.step);
  e.remoteValue.min = String(remoteSpec.min);
  e.remoteValue.max = String(remoteSpec.max);
  if (state.remoteDraftValue === null && document.activeElement !== e.remoteValue) {
    e.remoteValue.value = remoteCurrent === null ? "" : String(remoteCurrent);
  }
  const remoteComplete = Boolean(remote.physical_readback_complete);
  const remoteReason = !allowed ? (payload.control_forbidden_reason || "Control forbidden")
    : !session ? "Start an authorized session to enable AC regulation."
    : !canControl || !remoteAuthReady
      ? "Physical authorization with exact 0x1105/5 remote-power scope is required."
      : !remoteComplete ? "Verified 0x1105–0x1109 readbacks are incomplete."
      : "";
  e.remoteMode.disabled = !canControl || !remoteAuthReady;
  e.remoteValue.disabled = !canControl || !remoteAuthReady;
  e.remoteApply.disabled = Boolean(remoteReason || !canControl || !remoteAuthReady);
  e.remoteApply.title = remoteReason;
  const flags = remoteRawValue(payload, "power_control_flags");
  const qValue = remoteEngineeringValue(payload, "reactive_power_setpoint_raw");
  const pfValue = remoteEngineeringValue(payload, "power_factor_setpoint_raw");
  const exportValue = remoteEngineeringValue(payload, "active_export_limit_raw");
  const importValue = remoteEngineeringValue(payload, "active_import_limit_raw");
  sameText(e.remoteVerified,
    `Verified: flags ${formatRemoteRaw(flags)} · Q ${qValue ?? "—"}% · PF ${pfValue ?? "—"} p.u. · ` +
    `export ${exportValue ?? "—"}% · import ${importValue ?? "—"}%`);
  sameText(e.remoteNote, remoteReason || remote.note || "");
  const restoration = manual.restoration || {};
  const restorationDiff = restoration.differences || {};
  const restorationCurrent = restoration.current_verified_values || {};
  const restorationOriginal = restoration.original_values || {};
  const restorationParts = [];
  if (["gdes_w", "blo_w", "bup_w"].some(key => key in restorationDiff)) {
    restorationParts.push(
      `passive schedule currently Gdes/Blo/Bup ${restorationCurrent.gdes_w ?? "—"}/` +
      `${restorationCurrent.blo_w ?? "—"}/${restorationCurrent.bup_w ?? "—"} W; ` +
      `original ${restorationOriginal.gdes_w ?? "—"}/` +
      `${restorationOriginal.blo_w ?? "—"}/${restorationOriginal.bup_w ?? "—"} W`);
  }
  if ("energy_storage_mode" in restorationDiff) {
    restorationParts.push(
      `mode ${modeLabel(restorationCurrent.energy_storage_mode)}; ` +
      `original ${modeLabel(restorationOriginal.energy_storage_mode)}`);
  }
  const handledRestorationKeys = new Set([
    "gdes_w", "blo_w", "bup_w", "energy_storage_mode"]);
  for (const key of Object.keys(restorationDiff)) {
    if (!handledRestorationKeys.has(key)) restorationParts.push(key.replaceAll("_", " "));
  }
  const reconciled = Boolean(session?.recovery_requires_reconciliation);
  let restorationText;
  if (restoration.required) {
    restorationText = `Restoration REQUIRED: ${restorationParts.join("; ") || "captured settings differ"}`;
    if (manual.restoration_renewal_available) {
      restorationText += " · experimental authorization expired/unavailable · " +
        "press Restore original configuration & finish to authorize restoration only";
    }
    if (restoration.last_restore_status) {
      restorationText += ` · last restore ${restoration.last_restore_status}`;
    }
  } else if (reconciled) {
    restorationText = "Original configuration verified · press Restore original configuration & finish to confirm by fresh read-only reconciliation and close the session";
  } else {
    restorationText = `Original configuration verified${restoration.last_restore_status ? " · last restore " + restoration.last_restore_status : ""}`;
  }
  sameText(e.restorationState, restorationText);
  e.restorationState.dataset.required = String(Boolean(restoration.required));
  e.restorationState.dataset.renewal = String(Boolean(manual.restoration_renewal_available));
  e.restoreFinish.disabled = busy || !allowed || !session;
  e.restoreFinish.title = session
    ? (restoration.required
      ? (manual.restoration_renewal_available
        ? "Experimental authorization expired or exhausted: confirm restoration-only authorization, restore the exact captured original settings, verify readbacks, then close the session and remove authorization"
        : "Restore original schedule and mode, verify readback, then end session and remove authorization")
      : "Verify restoration by fresh read-only readback, end session and remove authorization")
    : "No active session";
  const breach = evaluation.breach;
  const breachExplanation = evaluation.explanation ||
    "These are experimental abort criteria relative to the captured baseline, " +
    "not an inverter protection or inverter fault. If the experiment intentionally " +
    "imports from the grid, the operator can adjust them within the bounded " +
    "envelope in Advanced before the next session.";
  sameText(e.gridBreach, breach
    ? "GRID-IMPORT CRITERIA BREACH — STOP/ABORT — " + breachExplanation +
      " Current: " + (evaluation.breaches || []).map(item => item.detail).join("; ") +
      ". Further Gdes/Blo/Bup increases are blocked while this is active; " +
      "reduce values or restore original configuration."
    : "");
  e.gridBreach.dataset.breach = String(Boolean(breach));
  renderLiveValues(manual, payload);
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

function render() {
  if (!state.mounted) return;
  renderQueued = false;
  const e = state.elements;
  const payload = currentPayload();
  if (!payload) {
    sameText(e.statusBadge, state.error ? "Unavailable" : "Loading");
    sameText(e.statusText, state.error
      ? "Inverter control state temporarily unavailable — showing last valid state."
      : "Loading inverter control state…");
    sameText(e.message, state.message || "");
    for (const key of ["authorizeStart", "startSession", "cancelAuth", "modeSelect",
                       "modeApply", "bupSlider", "bupNumber", "bupApply", "restoreFinish"]) {
      if (e[key]) e[key].disabled = true;
    }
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
  appendSample(payload, manual);
  renderCharts(payload);
  renderAdvanced(payload, manual, session);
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
      const readback = applied.readback || {};
      const value = readback.decoded !== undefined ? readback.decoded : readback.value;
      state.message = `${label} applied and verified · readback ${JSON.stringify(value)} · match=${readback.match} · observed ${readback.observed_at || "—"}`;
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
  const mode = state.remoteDraftMode || "reactive_q";
  const engineeringValue = Number(e.remoteValue.value);
  const spec = remoteModeSpec(payload, mode);
  if (!Number.isFinite(engineeringValue) ||
      engineeringValue < Number(e.remoteValue.min) ||
      engineeringValue > Number(e.remoteValue.max)) {
    state.message = `Remote AC target must be within ${e.remoteValue.min}..${e.remoteValue.max} ${spec.unit}.`;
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
    state.message = recaptureBaseline
      ? "Baseline recaptured and bounded criteria updated."
      : "Bounded grid-import criteria updated.";
  } else if (result) {
    state.message = `Criteria update refused: ${result.error_message || result.error_category || "invalid request"}`;
  }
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
