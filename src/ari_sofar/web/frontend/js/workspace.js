// Independent collapsible workspace panels.
//
// Presentation only: collapsing changes nothing about acquisition, storage,
// calculations or provenance. The workspace preference belongs to this browser
// and is keyed by stable panel identifiers, never by device.
import {formatValue, normalizeUnit} from "./formatting.js";
import {electricalPresentation} from "./color-semantics.js";
import {isFreshWithLimitations, telemetryIsStale} from "./freshness.js";

export const PANEL_IDS = Object.freeze([
  "ac-inverter", "ac-pcc", "ac-load", "dc-input", "battery", "battery-pcu",
  "battery-energy-balance", "external-measurements", "internal", "quadrant",
  "history",
]);
const TITLES = Object.freeze({
  "ac-inverter": "Inverter AC", "ac-pcc": "Grid (PCC)", "ac-load": "AC LOAD / EPS",
  "dc-input": "DC input", battery: "Battery", "battery-pcu": "Battery PCU",
  "battery-energy-balance": "Battery Energy Balance",
  "external-measurements": "External measurements",
  internal: "Internal measurements",
  quadrant: "Four-quadrant power diagram", history: "Measurement history",
});
const PCU_STATE_LABELS = Object.freeze({
  0: "Update", 1: "Check", 2: "Normal", 3: "Active",
  4: "Fault", 5: "Permanent fault",
});
export function pcuStateLabel(value) {
  const code = Number(value);
  if (!Number.isInteger(code)) return null;
  return PCU_STATE_LABELS[code] || `Code ${code}`;
}
export const FOCUSABLE_PANELS = Object.freeze(["quadrant", "history"]);
const STORAGE_KEY = "ari-sofar.workspace.panels.v1";
const expandHandlers = new Map();
const focusHandlers = new Set();
const collapsed = {};
for (const id of PANEL_IDS) collapsed[id] = false;
let loaded = false;
let storageAvailable = true;
let focusedPanel = null;
let savedScrollY = 0;
let lastKnownScrollY = 0;
let scrollTrackingBound = false;
let focusScrollTransition = false;
let savedOverflowAnchor = null;
let workspaceSetup = false;
const SVG_NS = "http://www.w3.org/2000/svg";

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
export function isFocusMode() {
  return focusedPanel !== null;
}
export function isPanelFocused(id) {
  return focusedPanel === id;
}
export function isPanelHiddenByFocus(id) {
  return focusedPanel !== null && focusedPanel !== id;
}
// True when a panel's contents are neither rendered nor visibly expanded.
// A focused panel is temporarily exposed even when its saved preference is
// collapsed; that preference is never rewritten by focus mode.
export function isPanelContentHidden(id) {
  if (focusedPanel === id) return false;
  if (focusedPanel !== null) return true;
  return isPanelCollapsed(id);
}
export function onPanelExpanded(id, handler) {
  expandHandlers.set(id, handler);
}
export function onFocusChange(handler) {
  if (typeof handler !== "function") return () => {};
  focusHandlers.add(handler);
  return () => focusHandlers.delete(handler);
}
function panelElement(id) {
  return document.querySelector(`[data-workspace-panel="${id}"]`);
}
function buttonFor(id) {
  return document.querySelector(`[data-workspace-toggle="${id}"]`);
}
function focusButtonFor(id) {
  return document.querySelector(`[data-focus-toggle="${id}"]`);
}
function applyPanel(id) {
  const panel = panelElement(id);
  if (!panel) return false;
  const value = focusedPanel === id ? false : isPanelCollapsed(id);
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
    // The DC grid groups its panels in left/right columns so Battery PCU can
    // sit directly below DC input while Battery remains in the right column.
    const panels = [...grid.querySelectorAll("[data-workspace-panel]")];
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
export function revealPanel(id) {
  if (!PANEL_IDS.includes(id)) return;
  if (focusedPanel) {
    if (focusedPanel !== id) enterFocusMode(id);
    return;
  }
  if (isPanelCollapsed(id))
    setPanelCollapsed(id, false, {persist: true, notify: true});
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
  if (FOCUSABLE_PANELS.includes(id) && !host.querySelector(`[data-focus-toggle="${id}"]`)) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "panel-focus";
    button.dataset.focusToggle = id;
    button.setAttribute("aria-pressed", "false");
    const collapse = host.querySelector(`[data-workspace-toggle="${id}"]`);
    if (collapse) host.insertBefore(button, collapse);
    else host.append(button);
    updateFocusButton(button, id);
  }
  applyPanel(id);
  updateLayout();
}

function focusIcon(focused) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "panel-focus-icon");
  svg.setAttribute("viewBox", "0 0 12 12");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const add = (tag, attributes) => {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    svg.append(el);
  };
  if (focused) {
    // Minimize/restore: diagonal corners facing inward.
    add("path", {d: "M2.2 7H5v2.8"});
    add("path", {d: "M9.8 5H7V2.2"});
    add("path", {d: "M5 7l3.8-3.8"});
    add("path", {d: "M7 5L3.2 8.8"});
  } else {
    // Maximize: diagonal outward-facing corners.
    add("path", {d: "M7.5 1.5h3v3"});
    add("path", {d: "M4.5 10.5h-3v-3"});
    add("path", {d: "M10.5 1.5L7 5"});
    add("path", {d: "M1.5 10.5L5 7"});
  }
  return svg;
}
function updateFocusButton(button, id) {
  if (!button) return;
  const focused = focusedPanel === id;
  button.replaceChildren(focusIcon(focused));
  button.dataset.focusState = focused ? "focused" : "normal";
  button.setAttribute("aria-pressed", String(focused));
  button.title = focused ? "Exit focus mode (Esc)" : "Enter focus mode";
  button.setAttribute("aria-label", focused
    ? `Exit focus mode (Esc) for ${TITLES[id] || id}`
    : `Enter focus mode for ${TITLES[id] || id}`);
}
function notifyFocusChange(previous) {
  for (const handler of [...focusHandlers]) {
    try {
      handler({panel: focusedPanel, previous});
    } catch (error) {
      console.error("focus change handler", error);
    }
  }
}
function applyFocusLayout() {
  const main = document.querySelector(".workstation");
  if (main) {
    if (focusedPanel) main.dataset.focusPanel = focusedPanel;
    else delete main.dataset.focusPanel;
  }
  for (const id of PANEL_IDS) {
    const panel = panelElement(id);
    if (!panel) continue;
    if (focusedPanel === id) panel.dataset.focusActive = "true";
    else delete panel.dataset.focusActive;
  }
  for (const id of PANEL_IDS) applyPanel(id);
  for (const id of FOCUSABLE_PANELS) updateFocusButton(focusButtonFor(id), id);
  updateLayout();
}
function currentScrollY() {
  return Math.max(0, window.scrollY || window.pageYOffset || 0);
}
function bindScrollTracking() {
  if (scrollTrackingBound) return;
  scrollTrackingBound = true;
  lastKnownScrollY = focusedPanel === null ? currentScrollY() : savedScrollY;
  window.addEventListener("scroll", () => {
    if (focusedPanel !== null || focusScrollTransition) return;
    lastKnownScrollY = currentScrollY();
  }, {passive: true});
}
function beginFocusScrollTransition() {
  if (focusScrollTransition) return;
  focusScrollTransition = true;
  const html = document.documentElement;
  const body = document.body;
  savedOverflowAnchor = {
    html: html?.style?.overflowAnchor ?? "",
    body: body?.style?.overflowAnchor ?? "",
  };
  // Disable browser scroll anchoring while the workspace layout swaps so
  // re-rendered panels above the viewport cannot shift the restored position.
  if (html?.style) html.style.overflowAnchor = "none";
  if (body?.style) body.style.overflowAnchor = "none";
}
function endFocusScrollTransition() {
  if (!focusScrollTransition) return;
  const html = document.documentElement;
  const body = document.body;
  if (html?.style) html.style.overflowAnchor = savedOverflowAnchor?.html ?? "";
  if (body?.style) body.style.overflowAnchor = savedOverflowAnchor?.body ?? "";
  savedOverflowAnchor = null;
  focusScrollTransition = false;
}
function restoreScrollPosition(value) {
  const target = Math.max(0, Number(value) || 0);
  try { window.scrollTo(0, target); } catch (error) { /* practical restore */ }
  if (focusedPanel === null) lastKnownScrollY = target;
}
export function enterFocusMode(id) {
  if (!FOCUSABLE_PANELS.includes(id) || focusedPanel === id) return false;
  const previous = focusedPanel;
  if (!previous) {
    bindScrollTracking();
    // Use the last stable scroll event position rather than the instantaneous
    // offset: a click may have auto-scrolled the focus button into view just
    // before the handler runs.
    savedScrollY = lastKnownScrollY;
  }
  beginFocusScrollTransition();
  focusedPanel = id;
  applyFocusLayout();
  notifyFocusChange(previous);
  // The focused analytical workspace starts at the top; the ordinary scroll
  // position is kept in memory and restored when focus mode exits.
  restoreScrollPosition(0);
  requestAnimationFrame(() => {
    if (focusedPanel !== id) return;
    restoreScrollPosition(0);
    requestAnimationFrame(() => {
      if (focusedPanel !== id) return;
      restoreScrollPosition(0);
      endFocusScrollTransition();
    });
  });
  return true;
}
export function exitFocusMode({restoreFocus = true} = {}) {
  if (!focusedPanel) return false;
  const previous = focusedPanel;
  beginFocusScrollTransition();
  focusedPanel = null;
  applyFocusLayout();
  notifyFocusChange(previous);
  const restoreY = savedScrollY;
  if (restoreFocus) {
    const button = focusButtonFor(previous);
    if (button) {
      try { button.focus({preventScroll: true}); } catch (error) { button.focus(); }
    }
  }
  restoreScrollPosition(restoreY);
  // Re-assert after layout/focus animations and deferred panel renders settle.
  requestAnimationFrame(() => {
    if (focusedPanel !== null) return;
    restoreScrollPosition(restoreY);
    requestAnimationFrame(() => {
      if (focusedPanel !== null) return;
      restoreScrollPosition(restoreY);
      endFocusScrollTransition();
    });
  });
  return true;
}
export function toggleFocusMode(id) {
  if (focusedPanel === id) return exitFocusMode();
  return enterFocusMode(id);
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
      if (event.key === "Escape") {
        event.stopPropagation();
        hide();
        button.blur();
      }
    });
  }
}
export function setupWorkspace() {
  if (workspaceSetup) return;
  workspaceSetup = true;
  readPreferences();
  bindScrollTracking();
  setupContextHelp();
  for (const id of PANEL_IDS) attachPanel(panelElement(id), id);
  document.addEventListener("click", event => {
    const focusButton = event.target.closest?.("[data-focus-toggle]");
    if (focusButton) {
      event.preventDefault();
      event.stopPropagation();
      toggleFocusMode(focusButton.dataset.focusToggle);
      return;
    }
    const button = event.target.closest?.("[data-workspace-toggle]");
    if (!button) return;
    event.preventDefault();
    const id = button.dataset.workspaceToggle;
    // Folding the focused panel is not part of focus mode; the separate
    // maximize/restore control owns that workspace state.
    if (focusedPanel === id) return;
    setPanelCollapsed(id, !isPanelCollapsed(id));
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !focusedPanel || event.defaultPrevented) return;
    // Drawers, dialogs, context popovers and any other active dismissal get
    // their normal Escape behaviour before focus mode exits.
    if (document.querySelector(
        ".drawer:not([hidden]), dialog[open], .context-popover:not([hidden])")) return;
    const active = document.activeElement;
    if (active?.matches?.("input[type=search]:not([disabled])") &&
        active.getAttribute("aria-expanded") === "true") return;
    exitFocusMode();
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
  else if (isFreshWithLimitations(status)) marks.push("degraded");
  if (measurement?.semantic_status &&
      !["validated", "confirmed", "not_applicable"].includes(measurement.semantic_status))
    marks.push("provisional");
  if (measurement?.capability_status === "unsupported") marks.push("unsupported");
  return marks.length ? ` · ${marks.join(" · ")}` : "";
};
const valueText = (measurement, name) => measurement ?
  `${formatValue(measurement.value, name, measurement.unit)} ${normalizeUnit(measurement.unit)}`.trim() :
  "not available";
const valuePart = (measurement, name, {stale = false} = {}) => {
  if (!measurement) return "not available";
  const info = electricalPresentation(name || measurement.name, measurement.value,
    measurement, {valueText: "value", stale});
  return {
    text: valueText(measurement, name),
    className: info.className,
    title: info.direction ? info.direction.accessibleLabel : "",
    direction: info.direction?.state || "",
  };
};
const find = (snapshot, name) =>
  (snapshot?.measurements || []).find(item => item.name === name) || null;
const humanState = value => {
  if (!value) return null;
  const clean = String(value).split(" (")[0].trim();
  return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : null;
};
const internalText = item => {
  if (!item?.measurement) return "not observed";
  const units = normalizeUnit(item.measurement.unit);
  const value = `${formatValue(item.measurement.value, item.measurement.name, units)} ${units}`.trim();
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
    if (part.className) span.classList.add(...part.className.split(/\s+/).filter(Boolean));
    if (part.title) span.title = part.title;
    if (part.direction) span.dataset.direction = part.direction;
    target.append(span);
  }
  target.title = target.textContent || "—";
}
export function updateSummaries({snapshot, status, quadrant} = {}) {
  const stale = telemetryIsStale(status, snapshot);
  const inverterPower = find(snapshot, "inverter_active_power_total");
  const frequency = find(snapshot, "ac_frequency");
  if (!isPanelHiddenByFocus("ac-inverter"))
    setPanelSummaryParts("ac-inverter", [
      valuePart(inverterPower, "inverter_active_power_total", {stale}), " · ",
      valuePart(frequency, "ac_frequency", {stale}),
      statusText(inverterPower || frequency, status)]);
  const pccPower = find(snapshot, "pcc_active_power_total");
  if (!isPanelHiddenByFocus("ac-pcc"))
    setPanelSummaryParts("ac-pcc", [
      valuePart(pccPower, "pcc_active_power_total", {stale}),
      statusText(pccPower, status)]);
  const loadPower = find(snapshot, "load_active_power_total");
  const loadRegister = (snapshot?.load_capability?.registers || []).find(
    item => item.measurement_id === "load_active_power_total");
  if (!isPanelHiddenByFocus("ac-load")) {
    if (!loadPower && loadRegister?.supported === false)
      setPanelSummary("ac-load", "unsupported");
    else
      setPanelSummaryParts("ac-load", [
        valuePart(loadPower, "load_active_power_total", {stale}),
        loadPower ? statusText(loadPower, status) : ""]);
  }
  const combined = snapshot?.derived?.pv_interface_combined_power;
  if (!isPanelHiddenByFocus("dc-input")) {
    if (combined) {
      const derived = {...combined, calculated: true, semantic_status: "calculated",
        sign_status: "unvalidated"};
      const info = electricalPresentation("pv_interface_combined_power",
        combined.value, derived, {valueText: "value", unit: combined.unit, stale});
      setPanelSummaryParts("dc-input", [{
        text: `${formatValue(combined.value, "pv_interface_combined_power", combined.unit)} ` +
          `${normalizeUnit(combined.unit)} *`,
        className: info.className,
        title: info.direction ? info.direction.accessibleLabel : "",
        direction: info.direction?.state || "",
      }]);
    } else setPanelSummaryParts("dc-input", ["not available"]);
  }
  const soc = find(snapshot, "battery1_soc");
  const power = find(snapshot, "battery1_power");
  if (!isPanelHiddenByFocus("battery"))
    setPanelSummaryParts("battery", [
      "SOC ", valuePart(soc, "battery1_soc", {stale}), " · ",
      valuePart(power, "battery1_power", {stale}), statusText(power || soc, status)]);
  if (!isPanelHiddenByFocus("battery-pcu")) {
    const pcuSelector = find(snapshot, "pcu_selector");
    const pcuState = find(snapshot, "pcu_selected_state_code");
    const pcuPower = find(snapshot, "pcu_selected_lv_power_w");
    const module1State = find(snapshot, "pcu_module_1_state_code");
    const module1Power = find(snapshot, "pcu_module_1_lv_power_w");
    const module2State = find(snapshot, "pcu_module_2_state_code");
    const module2Power = find(snapshot, "pcu_module_2_lv_power_w");
    const auto1 = Boolean(module1Power?.source?.startsWith("omarchy_pcu_dual"));
    const auto2 = Boolean(module2Power?.source?.startsWith("omarchy_pcu_dual"));
    const automaticPresent = Boolean(snapshot?.pcu_dual || auto1 || auto2);
    const label = item => item ? (pcuStateLabel(item.value) || "—") : "—";
    const hasDualHistory = Boolean(snapshot?.pcu_investigation ||
      snapshot?.pcu_dual || module1State || module1Power ||
      module2State || module2Power);
    if (hasDualHistory && automaticPresent) {
      const selectedPcu1Fresh = !stale && Boolean(pcuState || pcuPower) &&
        Boolean(pcuState?.fresh !== false) && Boolean(pcuPower?.fresh !== false);
      const pcu1Fresh = auto1 ? (!stale &&
        module1Power?.fresh !== false &&
        snapshot?.pcu_dual?.modules?.["1"]?.fresh === true) : selectedPcu1Fresh;
      const pcu2Fresh = !stale && auto2 &&
        module2Power?.fresh !== false &&
        snapshot?.pcu_dual?.modules?.["2"]?.fresh === true;
      const pcu2Verified = Boolean(
        pcu2Fresh ||
        (auto2 && (module2Power?.freshness === "last_verified" ||
          snapshot?.pcu_dual?.modules?.["2"]?.freshness === "last_verified")) ||
        (!auto2 && (module2State || module2Power) &&
          snapshot?.pcu_investigation?.restoration_verified === true));
      setPanelSummaryParts("battery-pcu", [
        "PCU 1 ", pcu1Fresh ? "LIVE " : "STALE ",
        label(auto1 ? module1State : (pcuState || module1State)), " ",
        valuePart(auto1 ? module1Power : (pcuPower || module1Power),
          auto1 ? "pcu_module_1_lv_power_w" : "pcu_selected_lv_power_w",
          {stale: !pcu1Fresh}),
        " · PCU 2 ", pcu2Fresh ? "LIVE " :
          (pcu2Verified ? "LAST VERIFIED " : "STALE "),
        label(module2State), " ",
        valuePart(module2Power, "pcu_module_2_lv_power_w",
          {stale: !pcu2Verified}),
        " · historical comparison separate"]);
    } else if (hasDualHistory) {
      const liveFresh = !stale && Boolean(pcuState || pcuPower) &&
        Boolean(pcuState?.fresh !== false) && Boolean(pcuPower?.fresh !== false);
      const pcu2Verified = Boolean(module2State || module2Power) &&
        snapshot?.pcu_investigation?.restoration_verified === true;
      setPanelSummaryParts("battery-pcu", [
        "PCU 1 ", liveFresh ? "LIVE " : "STALE ", label(pcuState), " ",
        valuePart(pcuPower, "pcu_selected_lv_power_w", {stale: !liveFresh}),
        " · PCU 2 ", pcu2Verified ? "LAST VERIFIED " : "STALE ",
        label(module2State), " ",
        valuePart(module2Power, "pcu_module_2_lv_power_w", {stale: !pcu2Verified}),
        " · historical comparison separate"]);
    } else {
      const selectorValue = pcuSelector && Number.isFinite(Number(pcuSelector.value)) ?
        Math.trunc(Number(pcuSelector.value)) : null;
      const stateLabel = pcuState ? pcuStateLabel(pcuState.value) : null;
      if (!pcuSelector && !pcuState && !pcuPower) {
        setPanelSummary("battery-pcu", `PCU telemetry not in current snapshot${stale ? " · stale" : ""}`);
      } else {
        setPanelSummaryParts("battery-pcu", [
          selectorValue != null ? `PCU ${selectorValue}` : "PCU —",
          stateLabel ? ` · ${stateLabel}` : "",
          " · LV ", valuePart(pcuPower, "pcu_selected_lv_power_w", {stale}),
          statusText(pcuPower || pcuSelector, status)]);
      }
    }
  }
  const bus = snapshot?.internal?.dc_bus;
  const state = snapshot?.internal?.state;
  const stateText = state?.measurement ?
    (humanState(state.interpretation) ||
      `code ${formatValue(state.measurement.value, "inverter_operating_state",
        state.measurement.unit)}`) : "state not observed";
  if (!isPanelHiddenByFocus("internal"))
    setPanelSummary("internal", `DC bus ${internalText(bus)} · ${stateText}`);
  if (quadrant && !isPanelHiddenByFocus("quadrant")) {
    const location = quadrant.location === "pcc" ? "Grid (PCC)" : "Inverter AC";
    const phase = quadrant.phase === "total" ? "Total" : quadrant.phase.toUpperCase();
    const pName = `${quadrant.location}_active_power_${quadrant.phase}`;
    const qName = `${quadrant.location}_reactive_power_${quadrant.phase}`;
    const pInfo = quadrant.p ? electricalPresentation(pName, quadrant.p.value,
      quadrant.p, {valueText: "value", unit: quadrant.p.unit, stale}) : null;
    const qInfo = quadrant.q ? electricalPresentation(qName, quadrant.q.value,
      quadrant.q, {valueText: "value", unit: quadrant.q.unit, stale}) : null;
    const p = quadrant.p ? `${formatValue(quadrant.p.value, pName, quadrant.p.unit)} ` +
      `${normalizeUnit(quadrant.p.unit)}` : "not available";
    const q = quadrant.q ? `${formatValue(quadrant.q.value, qName, quadrant.q.unit)} ` +
      `${normalizeUnit(quadrant.q.unit)}` : "not available";
    setPanelSummaryParts("quadrant", [location, " · ", phase, " · P ", {
      text: p, className: pInfo?.className || "", title: pInfo?.direction ?
        pInfo.direction.accessibleLabel : "",
      direction: pInfo?.direction?.state || "",
    }, " · Q ", {
      text: q, className: qInfo?.className || "",
    }]);
  }
}
