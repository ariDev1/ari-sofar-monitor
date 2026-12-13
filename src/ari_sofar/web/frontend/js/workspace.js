// Independent collapsible workspace panels.
//
// Presentation only: collapsing changes nothing about acquisition, storage,
// calculations or provenance. The workspace preference belongs to this browser
// and is keyed by stable panel identifiers, never by device.
import {formatValue} from "./formatting.js";
import {powerSignClass, quantityOf} from "./color-semantics.js";

export const PANEL_IDS = Object.freeze([
  "ac-inverter", "ac-pcc", "dc-input", "battery", "internal", "quadrant", "history",
]);
const TITLES = Object.freeze({
  "ac-inverter": "Inverter AC", "ac-pcc": "Grid (PCC)", "dc-input": "DC input",
  battery: "Battery", internal: "Internal measurements",
  quadrant: "Four-quadrant power diagram", history: "Measurement history",
});
const STORAGE_KEY = "ari-sofar.workspace.panels.v1";
const expandHandlers = new Map();
const collapsed = {};
for (const id of PANEL_IDS) collapsed[id] = false;
let loaded = false;
let storageAvailable = true;

function readPreferences() {
  if (loaded) return;
  loaded = true;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.version !== 1 || typeof parsed.collapsed !== "object" ||
        parsed.collapsed === null) return;
    for (const id of PANEL_IDS)
      if (typeof parsed.collapsed[id] === "boolean") collapsed[id] = parsed.collapsed[id];
  } catch (error) {
    // Missing, corrupt or unavailable storage falls back to the default layout.
    storageAvailable = false;
  }
}
function savePreferences() {
  if (!storageAvailable) return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
      version: 1,
      collapsed: Object.fromEntries(PANEL_IDS.map(id => [id, Boolean(collapsed[id])])),
    }));
  } catch (error) {
    storageAvailable = false;
  }
}
export function isPanelCollapsed(id) {
  readPreferences();
  return Boolean(collapsed[id]);
}
export function onPanelExpanded(id, handler) {
  expandHandlers.set(id, handler);
}
function panelElement(id) {
  return document.querySelector(`[data-workspace-panel="${id}"]`);
}
function buttonFor(id) {
  return document.querySelector(`[data-workspace-toggle="${id}"]`);
}
function applyPanel(id) {
  const panel = panelElement(id);
  if (!panel) return false;
  const value = isPanelCollapsed(id);
  panel.dataset.collapsed = String(value);
  if (!panel.id) panel.id = `workspace-panel-${id}`;
  const button = buttonFor(id);
  if (button) {
    button.setAttribute("aria-expanded", String(!value));
    button.setAttribute("aria-controls", panel.id);
    button.setAttribute("aria-label", `${value ? "Expand" : "Collapse"} ${TITLES[id] || id}`);
    button.title = `${value ? "Expand" : "Collapse"} ${TITLES[id] || id}`;
  }
  return true;
}
function updateLayout() {
  for (const grid of document.querySelectorAll(".ac-matrices, .dc-grid, .science-grid")) {
    const panels = [...grid.querySelectorAll(":scope > [data-workspace-panel]")];
    if (!panels.length) continue;
    const expanded = panels.filter(panel => panel.dataset.collapsed !== "true").length;
    grid.dataset.expandedCount = String(expanded);
  }
}
function notifyExpanded(id) {
  const handler = expandHandlers.get(id);
  if (handler) {
    try { handler(); } catch (error) { console.error("panel expand handler", error); }
  }
}
export function setPanelCollapsed(id, value, {persist = true, notify = true} = {}) {
  if (!PANEL_IDS.includes(id)) return;
  readPreferences();
  const previously = Boolean(collapsed[id]);
  collapsed[id] = Boolean(value);
  if (!applyPanel(id)) return;
  updateLayout();
  if (persist) savePreferences();
  if (previously && !collapsed[id] && notify) notifyExpanded(id);
}

// Attach the collapse control and summary to an existing panel header. Safe to
// call again (the AC workspace is built once, but attach is idempotent).
export function attachPanel(panel, id, {header} = {}) {
  if (!panel || !PANEL_IDS.includes(id)) return;
  panel.dataset.workspacePanel = id;
  panel.id = panel.id || `workspace-panel-${id}`;
  const host = header || panel.querySelector(".panel-header");
  if (!host) return;
  host.classList.add("panel-header");
  if (!host.querySelector(`[data-panel-summary="${id}"]`)) {
    const summary = document.createElement("span");
    summary.className = "panel-summary";
    summary.dataset.panelSummary = id;
    summary.setAttribute("aria-live", "off");
    summary.textContent = "—";
    host.append(summary);
  }
  if (!host.querySelector(`[data-workspace-toggle="${id}"]`)) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "panel-collapse";
    button.dataset.workspaceToggle = id;
    button.setAttribute("aria-expanded", "true");
    const chevron = document.createElement("span");
    chevron.className = "chevron";
    chevron.setAttribute("aria-hidden", "true");
    chevron.textContent = "▾";
    button.append(chevron);
    host.append(button);
  }
  applyPanel(id);
  updateLayout();
}
function setupContextHelp() {
  for (const button of document.querySelectorAll(".context-help[aria-describedby]")) {
    const source = document.getElementById(button.getAttribute("aria-describedby"));
    if (!source || button.dataset.contextReady === "true") continue;
    button.dataset.contextReady = "true";
    button.setAttribute("aria-expanded", "false");
    const popover = document.createElement("span");
    popover.className = "context-popover";
    popover.id = `${button.id || source.id}-popover`;
    popover.textContent = source.textContent;
    popover.hidden = true;
    button.insertAdjacentElement("afterend", popover);
    const show = () => { popover.hidden = false; button.setAttribute("aria-expanded", "true"); };
    const hide = () => { popover.hidden = true; button.setAttribute("aria-expanded", "false"); };
    button.addEventListener("click", () => popover.hidden ? show() : hide());
    button.addEventListener("focus", show);
    button.addEventListener("blur", hide);
    button.addEventListener("keydown", event => {
      if (event.key === "Escape") { hide(); button.blur(); }
    });
  }
}
export function setupWorkspace() {
  readPreferences();
  setupContextHelp();
  for (const id of PANEL_IDS) attachPanel(panelElement(id), id);
  document.addEventListener("click", event => {
    const button = event.target.closest?.("[data-workspace-toggle]");
    if (!button) return;
    event.preventDefault();
    const id = button.dataset.workspaceToggle;
    setPanelCollapsed(id, !isPanelCollapsed(id));
  });
  const expand = document.getElementById("workspace-expand");
  const collapse = document.getElementById("workspace-collapse");
  const reset = document.getElementById("workspace-reset");
  if (expand) expand.addEventListener("click", () => {
    for (const id of PANEL_IDS) setPanelCollapsed(id, false, {persist: false, notify: true});
    savePreferences();
  });
  if (collapse) collapse.addEventListener("click", () => {
    for (const id of PANEL_IDS) setPanelCollapsed(id, true, {persist: false, notify: false});
    savePreferences();
  });
  if (reset) reset.addEventListener("click", () => {
    for (const id of PANEL_IDS) setPanelCollapsed(id, false, {persist: false, notify: true});
    savePreferences();
  });
  updateLayout();
}

// ---- collapsed summaries -------------------------------------------------
const statusText = (measurement, status) => {
  const marks = [];
  if (status && status.fresh === false) marks.push("stale");
  if (measurement?.semantic_status &&
      !["validated", "confirmed", "not_applicable"].includes(measurement.semantic_status))
    marks.push("provisional");
  if (measurement?.capability_status === "unsupported") marks.push("unsupported");
  return marks.length ? ` · ${marks.join(" · ")}` : "";
};
const signClass = (measurement, name) => measurement &&
  quantityOf(name || measurement.name, measurement.unit) === "active" ?
  powerSignClass(measurement.value) : "";
const valueText = (measurement, name) => measurement ?
  `${formatValue(measurement.value, name, measurement.unit)} ${measurement.unit}` :
  "not available";
// Active-power fragments carry the red/green arithmetic-sign convention; all
// other summary values stay neutral text. The rendered text is unchanged.
const valuePart = (measurement, name) => measurement ? {
  text: valueText(measurement, name), className: signClass(measurement, name),
} : "not available";
const find = (snapshot, name) =>
  (snapshot?.measurements || []).find(item => item.name === name) || null;
const humanState = value => {
  if (!value) return null;
  const clean = String(value).split(" (")[0].trim();
  return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : null;
};
const internalText = item => {
  if (!item?.measurement) return "not observed";
  const units = item.measurement.unit;
  const value = `${formatValue(item.measurement.value, item.measurement.name, units)} ${units}`;
  const flags = {stale_observation: "stale", fresh_previous_observation: "previous",
    unsupported: "unsupported", never_acquired: "not observed",
    capability_unknown: "capability unknown"};
  return flags[item.status] ? `${value} · ${flags[item.status]}` : value;
};
export function setPanelSummary(id, text) {
  const target = document.querySelector(`[data-panel-summary="${id}"]`);
  if (!target) return;
  target.textContent = text || "—";
  target.title = text || "";
}
function setPanelSummaryParts(id, parts) {
  const target = document.querySelector(`[data-panel-summary="${id}"]`);
  if (!target) return;
  target.replaceChildren();
  for (const part of parts) {
    if (part === null || part === undefined || part === "") continue;
    if (typeof part === "string") {
      target.append(document.createTextNode(part));
      continue;
    }
    const span = document.createElement("span");
    span.textContent = part.text;
    if (part.className) span.classList.add(part.className);
    target.append(span);
  }
  target.title = target.textContent || "—";
}
export function updateSummaries({snapshot, status, quadrant} = {}) {
  const inverterPower = find(snapshot, "inverter_active_power_total");
  const frequency = find(snapshot, "ac_frequency");
  setPanelSummaryParts("ac-inverter", [
    valuePart(inverterPower, "inverter_active_power_total"), " · ",
    valuePart(frequency, "ac_frequency"),
    statusText(inverterPower || frequency, status)]);
  const pccPower = find(snapshot, "pcc_active_power_total");
  setPanelSummaryParts("ac-pcc", [
    valuePart(pccPower, "pcc_active_power_total"), statusText(pccPower, status)]);
  const combined = snapshot?.derived?.pv_interface_combined_power;
  setPanelSummaryParts("dc-input", combined ? [{
    text: `${formatValue(combined.value, "pv_interface_combined_power", combined.unit)} ` +
      `${combined.unit} *`,
    className: signClass(combined, "pv_interface_combined_power"),
  }] : ["not available"]);
  const soc = find(snapshot, "battery1_soc");
  const power = find(snapshot, "battery1_power");
  setPanelSummaryParts("battery", [
    "SOC ", valuePart(soc, "battery1_soc"), " · ",
    valuePart(power, "battery1_power"), statusText(power || soc, status)]);
  const bus = snapshot?.internal?.dc_bus;
  const state = snapshot?.internal?.state;
  const stateText = state?.measurement ?
    (humanState(state.interpretation) ||
      `code ${formatValue(state.measurement.value, "inverter_operating_state",
        state.measurement.unit)}`) : "state not observed";
  setPanelSummary("internal", `DC bus ${internalText(bus)} · ${stateText}`);
  if (quadrant) {
    const location = quadrant.location === "pcc" ? "Grid (PCC)" : "Inverter AC";
    const phase = quadrant.phase === "total" ? "Total" : quadrant.phase.toUpperCase();
    const p = quadrant.p ? `${formatValue(quadrant.p.value,
      `${quadrant.location}_active_power_${quadrant.phase}`, quadrant.p.unit)} ` +
      `${quadrant.p.unit}` : "not available";
    const q = quadrant.q ? `${formatValue(quadrant.q.value,
      `${quadrant.location}_reactive_power_${quadrant.phase}`, quadrant.q.unit)} ` +
      `${quadrant.q.unit}` : "not available";
    setPanelSummaryParts("quadrant", [location, " · ", phase, " · P ", {
      text: p, className: quadrant.p ? powerSignClass(quadrant.p.value) : "",
    }, " · Q ", q]);
  }
}
