// Dedicated Inverter Control workspace: bounded authorized manual operation.
// Reuses the existing interactive-control backend; no new write path exists.
import {
  interactiveControlState, interactiveControlAuthorization,
  interactiveControlAuthorizationRevoke, interactiveControlSession,
  interactiveControlPropose, interactiveControlReview, interactiveControlApply,
  interactiveControlRestore, interactiveControlEnd,
  interactiveControlResearchEnvelope,
} from "./api.js";
import {renderTimeSeriesChart} from "./chart.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 1500;
const MAX_SAMPLES = 240;
const PASSIVE_REQUIRED_MESSAGE =
  "Passive Mode (mode 3) is required: apply Passive Mode and wait for verified readback before Apply Bup.";

const LIVE_FIELDS = [
  ["battery_power_w", "Battery power", "W"],
  ["pv_power_w", "PV input", "W"],
  ["dc_bus_voltage_v", "DC bus voltage", "V"],
  ["inverter_operating_state", "Operating state", ""],
  ["energy_management_mode", "Actual mode", ""],
  ["battery_soc_pct", "Battery SOC", "%"],
  ["battery_voltage_v", "Battery voltage", "V"],
  ["battery_current_a", "Battery current", "A"],
  ["inverter_l1_active_power_w", "Inverter L1", "W"],
  ["inverter_l2_active_power_w", "Inverter L2", "W"],
  ["inverter_l3_active_power_w", "Inverter L3", "W"],
  ["inverter_active_power_total_w", "Inverter total", "W"],
  ["pcc_l1_active_power_w", "PCC L1", "W"],
  ["pcc_l2_active_power_w", "PCC L2", "W"],
  ["pcc_l3_active_power_w", "PCC L3", "W"],
  ["pcc_total_w", "PCC total", "W"],
  ["load_active_power_total_w", "Signed LOAD", "W"],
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
  bupDraft: null,
  modeDraft: null,
  criteriaDirty: false,
  authFormInitialized: false,
  authDialogOpen: false,
  authDialogDismissed: false,
  samples: [],
  lastSampleKey: null,
  eventSignature: null,
  timers: {refresh: null},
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
  const maxCommandsInput = el("input", {type: "number", id: "control-auth-max-commands", min: "1", max: "8", step: "1"});
  const durationInput = el("input", {type: "number", id: "control-auth-duration", min: "1", max: "600", step: "1"});
  const validityInput = el("input", {type: "number", id: "control-auth-validity", min: "1", max: "900", step: "1"});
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
  for (const [input, text] of [
    [confirmOnsite, "I am on site at the ARI inverter installation."],
    [confirmShutdown, "An independent electrical shutdown is ready and immediately accessible."],
    [confirmWrite, "I explicitly authorize bounded physical writes for 0x1110/1 {0,3} and 0x1187/6 Gdes=0, Blo=0, Bup=0..400 W, Blo<=Bup. No physical write is sent until I press Apply."],
  ]) {
    const label = el("label", {className: "control-check", for: input.id});
    label.append(input, el("span", {}, text));
    checks.append(label);
  }
  const authButtons = el("div", {className: "control-button-row"});
  const authorizeStart = el("button", {type: "button", className: "control-primary", id: "control-authorize-start"}, "Authorize & start session");
  const startSession = el("button", {type: "button", className: "control-primary", id: "control-start-session"}, "Start session");
  const cancelAuth = el("button", {type: "button", id: "control-cancel-auth"}, "Cancel authorization");
  authButtons.append(authorizeStart, startSession, cancelAuth);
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

  const bupBlock = el("div", {className: "control-setting-block"});
  const bupHeading = el("div", {className: "control-setting-heading"});
  bupHeading.append(el("h4", {}, "Battery charging upper bound — Bup"),
    el("span", {className: "control-actual-line", id: "control-bup-actual"}, "Actual: —"));
  const fixedRow = el("div", {className: "control-fixed-grid"});
  const gdesActual = el("span", {id: "control-gdes-actual"}, "—");
  const bloActual = el("span", {id: "control-blo-actual"}, "—");
  const bupActualValue = el("span", {id: "control-bup-actual-value"}, "—");
  for (const [label, node] of [["Gdes (fixed 0 W)", gdesActual],
                               ["Blo (fixed 0 W)", bloActual],
                               ["Actual inverter Bup", bupActualValue]]) {
    const item = el("div", {className: "control-fixed-item"});
    item.append(el("span", {}, label), el("strong", {}, ""), );
    item.lastChild.replaceWith(node);
    fixedRow.append(item);
  }
  const bupRow = el("div", {className: "control-slider-row"});
  const bupSlider = el("input", {type: "range", id: "control-bup-slider", min: "0", max: "400",
    step: "1", value: "0", "aria-label": "Bup charging upper bound slider 0 to 400 watts"});
  const bupNumber = el("input", {type: "number", id: "control-bup-number", min: "0", max: "400",
    step: "1", value: "0", "aria-label": "Bup charging upper bound precise watts"});
  const bupUnit = el("span", {className: "control-unit"}, "W");
  const bupApply = el("button", {type: "button", className: "control-apply", id: "control-bup-apply"}, "Apply Bup");
  bupRow.append(bupSlider, bupNumber, bupUnit, bupApply);
  const bupVerified = el("span", {className: "control-verified", id: "control-bup-verified"}, "Verified: —");
  const bupReadback = el("span", {className: "control-verified", id: "control-bup-readback"}, "Readback: —");
  const bupModeHint = el("span", {className: "control-verified control-mode-required",
    id: "control-bup-mode-hint"}, "");
  bupBlock.append(bupHeading, fixedRow,
    el("p", {className: "control-note"}, "Six-word FC16 0x1187/6: Gdes=0 W, Blo=0 W, Bup 0–400 W. Blo<=Bup is enforced."),
    bupRow, bupModeHint, bupVerified, bupReadback);

  const restoreRow = el("div", {className: "control-restore-row"});
  const restorationState = el("p", {className: "control-note", id: "control-restoration-state"}, "—");
  const restoreFinish = el("button", {type: "button", className: "control-restore-button",
    id: "control-restore-finish"}, "Restore original configuration & finish");
  restoreRow.append(restorationState, restoreFinish);
  const gridBreach = el("p", {className: "control-breach", id: "control-grid-breach"}, "");
  settingsCard.append(modeBlock, bupBlock, gridBreach, restoreRow);

  controlsColumn.append(settingsCard);

  // Live measurements card
  const liveCard = el("section", {className: "control-card", id: "control-live-card"});
  liveCard.append(el("h3", {}, "Live electrical measurements"));
  const liveGrid = el("div", {className: "control-live-grid", id: "control-live-grid"});
  for (const [key, label, unit] of LIVE_FIELDS) liveGrid.append(metricCard(key, label, unit));
  const energyOne = el("p", {className: "control-note", id: "control-energy-session"}, "Session energy: —");
  const energyTwo = el("p", {className: "control-note", id: "control-energy-window"}, "Current setting energy: —");
  liveCard.append(liveGrid, energyOne, energyTwo);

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
  for (const [title, node] of [
    ["Command-specific readiness & diagnostics", readinessPre],
    ["Exact restrictions", restrictionsPre],
    ["Proposal review, restoration plan & last command details", reviewPre],
    ["Session, authorization & protocol details", sessionPre],
  ]) {
    const box = el("section", {className: "control-advanced-box"});
    box.append(el("h4", {}, title), node);
    advancedTop.append(box);
  }
  advancedBody.append(advancedTop);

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
    confirmOnsite, confirmShutdown, confirmWrite,
    authorizeStart, startSession, cancelAuth, authStatusDetail,
    settingsStatus, modeHeading, modeActual: modeHeading.querySelector("#control-mode-actual") || document.getElementById("control-mode-actual"),
    modeSelect, modeApply, modeVerified,
    bupActual: document.getElementById("control-bup-actual"),
    gdesActual, bloActual, bupActualValue, bupSlider, bupNumber, bupApply,
    bupModeHint, bupVerified, bupReadback, restorationState, restoreFinish, gridBreach,
    energyOne, energyTwo, powerPlot, phasePlot,
    readinessPre, restrictionsPre, reviewPre, sessionPre,
    paramBody, acBody, criteriaInputs, criteriaSave, baselineRecapture,
    gridEvaluation, eventBody, advanced,
  };
  // The compact actual line is stored by id; assign directly for robustness.
  state.elements.modeActual = document.getElementById("control-mode-actual");

  // Listeners
  bupSlider.addEventListener("input", () => {
    state.bupDraft = Number(bupSlider.value);
    bupNumber.value = String(state.bupDraft);
  });
  bupNumber.addEventListener("input", () => {
    const value = Number(bupNumber.value);
    if (Number.isFinite(value)) {
      state.bupDraft = value;
      bupSlider.value = String(Math.min(400, Math.max(0, value)));
    }
  });
  modeSelect.addEventListener("change", () => { state.modeDraft = Number(modeSelect.value); });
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
  state.bupDraft = null;
  state.modeDraft = null;
  state.criteriaDirty = false;
  state.authFormInitialized = false;
  state.authDialogOpen = false;
  state.authDialogDismissed = false;
  state.samples = [];
  state.lastSampleKey = null;
  state.eventSignature = null;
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
  e.startSession.disabled = Boolean(!allowed || state.busy || session || !auth.granted);
  e.cancelAuth.disabled = Boolean(!allowed || state.busy || session || !auth.granted);
  e.authorizeStart.hidden = Boolean(auth.granted || session || !setup.configured);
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
    e.maxCommandsInput.value = String(setup.defaults.max_commands ?? 8);
    e.durationInput.value = String(setup.defaults.max_session_duration_s ?? 600);
    e.validityInput.value = String(setup.defaults.validity_s ?? 900);
    state.authFormInitialized = true;
  }
  const limits = setup.limits || {};
  e.maxCommandsInput.max = String(limits.max_commands ?? 8);
  e.durationInput.max = String(limits.max_session_duration_s ?? 600);
  e.validityInput.max = String(limits.max_validity_s ?? 900);
  sameText(e.authSetupNote, setup.configured
    ? `Server-enforced bounds: up to ${limits.max_commands ?? 8} commands total (including restoration), ` +
      `${limits.max_session_duration_s ?? 600} s session, ${limits.max_validity_s ?? 900} s validity. ` +
      "Exact reviewed scopes: mode 0x1110/1 {0,3} and schedule 0x1187/6 Gdes=0, Blo=0, Bup=0..400 W, Blo<=Bup."
    : `Authorization setup unavailable: ${setup.error || "server template not configured"}`);
  sameText(e.authSummary, auth.granted
    ? `Authorization ACTIVE · ${auth.authorization_id || "—"} · remaining ${formatRemaining(auth.remaining_s)} · ` +
      `expires ${formatTimestamp(auth.expires_at)}`
    : (auth.error ? `Authorization file invalid: ${auth.error}` :
       "No active physical authorization. Confirm the on-site safety requirements to authorize a bounded session."));
  e.authModal.hidden = !state.authDialogOpen;
  sameText(e.authOpen, session ? "Session & authorization"
    : auth.granted ? "Authorization active" : "Authorize session…");
  e.authOpen.setAttribute("aria-expanded", String(state.authDialogOpen));
  e.authOpen.dataset.state = auth.granted ? "active" : "idle";
  e.authForm.hidden = Boolean(session || auth.granted);
  for (const input of [e.operatorInput, e.experimentInput, e.maxCommandsInput,
                       e.durationInput, e.validityInput, e.confirmOnsite,
                       e.confirmShutdown, e.confirmWrite]) {
    input.disabled = Boolean(busy || !allowed || session || auth.granted || !setup.configured);
  }
  updateAuthorizationButtons();
  const sessionAuth = payload.session?.authorization || {};
  sameText(e.authStatusDetail, session
    ? `Session authorization: ${sessionAuth.granted ? "bound to active owner authorization" : "preparation/session active without physical write authorization"} · ` +
      `operator ${payload.session.operator} · experiment ${payload.session.experiment_id}`
    : (auth.granted
      ? "Authorization is prepared; start the session to enable controls and continuous acquisition."
      : "Physical Apply controls remain disabled until authorization and session are active."));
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
    ? `Authorization: active · ${formatRemaining(auth.remaining_s)} remaining`
    : "Authorization: not granted");
  sameText(e.budgetState, auth.granted
    ? `Command budget: ${auth.commands_used}/${auth.max_commands} used · ${auth.commands_remaining} remaining (restoration reserve included) · session ${formatRemaining(auth.session_remaining_s)}`
    : "Command budget: unavailable without authorization");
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
  const authorized = Boolean(auth.granted && payload.physical_write_authorized &&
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
  // Gate Bup on the control state endpoint's verified actual mode, never on
  // the UI selection or an un-applied draft.
  const verifiedActual = verifiedActualMode(payload, manual);
  const passiveReady = verifiedActual !== null && verifiedActual === 3;
  const bup = manual.bup_control || {};
  const maxBup = Number.isFinite(Number(bup.max_w)) ? Number(bup.max_w) : 400;
  const draft = state.bupDraft !== null ? state.bupDraft : (bup.current_verified_bup_w ?? 0);
  const clamped = Math.min(maxBup, Math.max(0, Number(draft) || 0));
  e.bupSlider.min = "0";
  e.bupSlider.max = String(maxBup);
  e.bupNumber.min = "0";
  e.bupNumber.max = String(maxBup);
  e.bupSlider.value = String(Math.round(clamped));
  e.bupNumber.value = String(clamped);
  e.bupSlider.disabled = !canControl;
  e.bupNumber.disabled = !canControl;
  const evaluation = manual.grid_import_criteria?.evaluation || {};
  const breachBlockedIncrease = Boolean(evaluation.breach &&
    Number(clamped) > Number(bup.current_verified_bup_w ?? 0));
  e.bupApply.disabled = !canControl || !passiveReady || breachBlockedIncrease;
  e.bupApply.title = !passiveReady
    ? PASSIVE_REQUIRED_MESSAGE
    : breachBlockedIncrease
      ? "Grid-import criteria breached: reduce Bup or restore original configuration"
      : "";
  sameText(e.bupModeHint, !passiveReady
    ? PASSIVE_REQUIRED_MESSAGE
    : (breachBlockedIncrease
      ? "Grid-import criteria breached: reduce Bup or restore original configuration."
      : ""));
  e.bupModeHint.dataset.required = String(!passiveReady);
  const gdes = parameterByKey(payload, "gdes_w");
  const blo = parameterByKey(payload, "blo_w");
  const bupParam = parameterByKey(payload, "bup_w");
  sameText(e.gdesActual, formatNumber(gdes.actual_physical_value, "W"));
  sameText(e.bloActual, formatNumber(blo.actual_physical_value, "W"));
  sameText(e.bupActualValue, formatNumber(bupParam.actual_physical_value, "W"));
  sameText(e.bupActual, `Actual raw: ${Array.isArray(bupParam.actual_raw_hex) ? bupParam.actual_raw_hex.join(" ") : "—"} · observed ${formatTimestamp(bupParam.actual_observed_at)}`);
  sameText(e.bupVerified, `Verified setting: ${bup.current_verified_bup_w ?? "—"} W · Gdes=0 W, Blo=0 W`);
  const lastApply = session?.last_apply || {};
  sameText(e.bupReadback, `Latest readback: ${lastApply.readback ? JSON.stringify(lastApply.readback.decoded ?? lastApply.readback.value) + " (match=" + lastApply.readback.match + ")" : readbackText(bupParam)}`);
  const restoration = manual.restoration || {};
  sameText(e.restorationState, restoration.required
    ? `Restoration REQUIRED · ${JSON.stringify(restoration.differences)}` +
      (restoration.last_restore_status ? ` · last restore ${restoration.last_restore_status}` : "")
    : `Original configuration verified${restoration.last_restore_status ? " · last restore " + restoration.last_restore_status : ""}`);
  e.restorationState.dataset.required = String(Boolean(restoration.required));
  e.restoreFinish.disabled = busy || !allowed || !session;
  e.restoreFinish.title = session
    ? (restoration.required ? "Restore original schedule and mode, verify readback, then end session and remove authorization" : "Verify restoration, end session and remove authorization")
    : "No active session";
  const breach = evaluation.breach;
  sameText(e.gridBreach, breach
    ? "GRID-IMPORT CRITERIA BREACH — STOP/ABORT: " + (evaluation.breaches || []).map(item => item.detail).join("; ")
    : "");
  e.gridBreach.dataset.breach = String(Boolean(breach));
  renderLiveValues(manual);
}

function renderLiveValues(manual) {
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
  drawChart(e.powerPlot, POWER_SERIES, state.samples, events);
  drawChart(e.phasePlot, PHASE_SERIES, state.samples, events);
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
      `Experimental grid-import criteria: ${active ? (evaluation.breach ? "BREACH — STOP/ABORT" : "OK") : "baseline phase — not evaluated (no verified physical change yet)"} · ` +
      `phase ${observation.phase || "baseline"} (baseline samples ${observation.baseline_sample_count ?? 0}, observation samples ${observation.observation_sample_count ?? 0}) · ` +
      `relative to captured baseline total ${evaluation.baseline_total_import_w ?? "—"} W, phases ${JSON.stringify(evaluation.baseline_phase_import_w || [])} W · ` +
      `limits total ≤ ${thresholds.total_import_w} W, ` +
      `phases ≤ ${JSON.stringify(thresholds.phase_import_w)} W, rolling total ≤ ${thresholds.rolling_total_import_w} W, ` +
      `rolling phases ≤ ${JSON.stringify(thresholds.rolling_phase_import_w)} W, window import ≤ ${thresholds.window_import_energy_wh} Wh · ` +
      `current total ${current.pcc_total_w ?? "—"} W, phases ${JSON.stringify(current.pcc_phase_w || [])} W, window import ${current.window_grid_import_wh} Wh` +
      (evaluation.breaches?.length ? ` · ${evaluation.breaches.map(item => item.detail).join("; ")}` : ""));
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
    state.bupDraft = null;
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
      state.message = `${label} review not executable: ${reviewed.review?.status || "review only"}`;
      return;
    }
    const applied = await interactiveControlApply(deviceId);
    applyControlResult(applied);
    if (applied.request_status === "success" && applied.physical_transmission === true) {
      state.bupDraft = null;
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

async function applyBup() {
  const e = state.elements;
  const payload = currentPayload();
  const manual = payload?.manual_research || {};
  const raw = state.bupDraft !== null ? state.bupDraft : Number(e.bupNumber.value);
  if (!Number.isInteger(raw) || raw < 0 || raw > 400) {
    state.message = "Bup rejected: enter an integer within 0–400 W.";
    render();
    return;
  }
  // Defensive client-side gate in addition to the disabled button and the
  // backend Passive-Mode preflight refusal: use verified actual mode from the
  // control state endpoint, never the UI selection or an un-applied draft.
  if (verifiedActualMode(payload, manual) !== 3) {
    state.message = PASSIVE_REQUIRED_MESSAGE;
    render();
    return;
  }
  const evaluation = manual.grid_import_criteria?.evaluation || {};
  const currentBup = Number(manual.bup_control?.current_verified_bup_w ?? 0);
  if (evaluation.breach && raw > currentBup) {
    state.message = "Grid-import criteria breached: reduce Bup or restore original configuration.";
    render();
    return;
  }
  await runPhysicalSequence({gdes_w: 0, blo_w: 0, bup_w: raw}, `Bup ${raw} W`);
}

async function restoreAndFinish() {
  if (!state.active || !state.deviceId || state.busy) return;
  const e = state.elements;
  const deviceId = state.deviceId;
  state.busy = true;
  state.message = "Restore and finish: restoring original configuration…";
  render();
  try {
    const restored = await interactiveControlRestore(deviceId);
    applyControlResult(restored);
    if (restored.request_status !== "success" ||
        !(restored.restoration_verified === true || restored.status === "ALREADY_ORIGINAL_NO_WRITE")) {
      const blockers = (restored.blockers || []).map(item => item.code).filter(Boolean);
      state.message = `Restore refused/failed — session remains active: ${restored.status || restored.error_category || "failure"}` +
        (blockers.length ? ` · blockers: ${blockers.join(", ")}` : "");
      return;
    }
    const ended = await interactiveControlEnd(deviceId, {revoke_authorization: true});
    applyControlResult(ended);
    if (ended.request_status !== "success") {
      state.message = `Restoration verified but session end refused: ${ended.error_message || ended.error_category || ended.status || "failure"}`;
      return;
    }
    state.bupDraft = null;
    state.modeDraft = null;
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
  if (state.controller) state.controller.abort();
  state.controller = null;
  state.inFlight = false;
  state.generation++;
}
