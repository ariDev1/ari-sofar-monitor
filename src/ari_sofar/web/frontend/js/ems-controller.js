// Phase 4A compact Viewer panel for the Omarchy shadow EMS controller.
// Communication is through the monitor backend proxy and dedicated SSH tunnel.
// Editing persists only shadow reference values; no inverter writes exist.
import {
  emsControllerStatus, emsControllerConfiguration,
  emsControllerSaveConfiguration,
} from "./api.js";

const REFRESH_MS = 5000;
const DEFAULT_BOUNDS = {
  gdes_w: {min: -500, max: 400},
  blo_w: {min: -200, max: 400},
  bup_w: {min: 0, max: 400},
};
const state = {
  open: false,
  loaded: false,
  online: null,
  status: null,
  events: [],
  configuration: null,
  editing: false,
  dirty: false,
  busy: false,
  message: "",
  error: "",
  timer: null,
  elements: {},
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

function fmtValue(value, unit = "") {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number" && Number.isFinite(value)) {
    const text = Number.isInteger(value) ? String(value) :
      (Math.abs(value) >= 100 ? value.toFixed(1) : value.toFixed(2));
    return unit ? `${text} ${unit}` : text;
  }
  return unit ? `${value} ${unit}` : String(value);
}

function fmtTime(value) {
  if (!value) return "—";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  return new Date(parsed).toLocaleString();
}

function modeLabel(value, label) {
  if (value === null || value === undefined) return "—";
  return label ? `${value} · ${label}` : String(value);
}

function configValues() {
  const desired = state.status?.controller?.configuration?.desired ||
    state.configuration?.configuration?.desired ||
    state.status?.controller?.profile?.desired || {};
  const actual = state.status?.controller?.configuration?.actual || {};
  return {desired, actual};
}

function differenceFields() {
  const differences = state.status?.controller?.configuration?.differences || [];
  return new Set(differences.map(item => item.field));
}

function renderSummary() {
  const node = document.getElementById("ems-controller-summary");
  if (!node) return;
  if (state.online === true) {
    const status = state.status?.controller?.overall_status || "unknown";
    node.textContent = status === "matches" ? "Online · matches" :
      status === "differs" ? "Online · differs" :
      status === "cannot_verify" ? "Online · cannot verify" : "Online";
  } else if (state.online === false) {
    const configured = state.status?.configured;
    node.textContent = configured === false ? "Not configured" : "Offline";
  } else {
    node.textContent = "Checking…";
  }
}

function valueRow(label, desired, actual, unit, differs, key = null) {
  const row = el("div", {className: `ems-value-row${differs ? " ems-diff" : ""}`,
                         dataset: key ? {field: key} : {}});
  row.append(el("span", {className: "ems-value-label"}, label));
  row.append(el("strong", {className: "ems-value-desired"}, fmtValue(desired, unit)));
  row.append(el("strong", {className: "ems-value-actual"}, fmtValue(actual, unit)));
  row.append(el("span", {className: `ems-match-badge${differs ? " differs" : " matches"}`},
    differs ? "DIFFERS" : (actual === null || actual === undefined ? "UNAVAILABLE" : "MATCHES")));
  return row;
}

function statusCard(title, value, stateName = "") {
  const card = el("div", {className: `ems-status-card${stateName ? ` ${stateName}` : ""}`});
  card.append(el("span", {className: "ems-card-label"}, title));
  card.append(el("strong", {}, value));
  return card;
}

function renderEditor(container) {
  const {desired} = configValues();
  const bounds = state.configuration?.configuration?.editable_bounds || DEFAULT_BOUNDS;
  const form = el("form", {className: "ems-config-form", id: "ems-config-form"});
  form.append(el("div", {className: "ems-section-title"},
    "Desired Fixed Passive reference (shadow only)"));
  const grid = el("div", {className: "ems-config-grid"});
  const fieldDefs = [
    ["gdes_w", "Gdes", "W", false],
    ["blo_w", "Blo", "W", false],
    ["bup_w", "Bup", "W", false],
    ["mode", "Mode", "", true],
    ["timeout_s", "Timeout", "s", true],
    ["timeout_action", "Timeout action", "", true],
  ];
  const inputs = {};
  for (const [key, label, unit, fixed] of fieldDefs) {
    const wrapper = el("label", {className: "ems-config-field"});
    wrapper.append(el("span", {}, `${label}${unit ? ` (${unit})` : ""}`));
    const input = el("input", {
      type: "number", step: "1", name: key,
      value: desired[key] ?? "",
      ...(fixed ? {disabled: "disabled"} : {}),
    });
    if (bounds[key]) {
      input.min = bounds[key].min;
      input.max = bounds[key].max;
      input.title = `${label} reviewed bounds ${bounds[key].min}..${bounds[key].max} ${unit}`;
      input.addEventListener("input", () => {
        state.dirty = true;
        state.message = "";
      });
    }
    inputs[key] = input;
    wrapper.append(input);
    grid.append(wrapper);
  }
  form.append(grid);
  form.append(el("p", {className: "ems-hint"},
    "Mode 3, timeout 0 and action 0 are fixed by the Fixed Passive profile. " +
    "Changes are validated (Blo <= Bup), persisted on Omarchy and affect the " +
    "shadow comparison reference only. No inverter write or correction occurs."));
  const actions = el("div", {className: "ems-config-actions"});
  const save = el("button", {type: "submit", className: "ems-primary",
    title: "Persist desired shadow reference values on Omarchy"},
    state.busy ? "Saving…" : "Save desired reference");
  save.disabled = state.busy;
  const reset = el("button", {type: "button", className: "ems-secondary",
    title: "Discard unsaved local edits"}, "Reset");
  reset.addEventListener("click", () => {
    state.dirty = false; state.message = ""; state.error = ""; render();
  });
  actions.append(save, reset);
  form.append(actions);
  form.addEventListener("submit", event => {
    event.preventDefault();
    saveConfiguration(inputs);
  });
  container.append(form);
}

async function saveConfiguration(inputs) {
  if (state.busy) return;
  const payload = {};
  for (const key of ["mode", "gdes_w", "blo_w", "bup_w", "timeout_s", "timeout_action"]) {
    const raw = inputs[key].value;
    const value = Number(raw);
    if (!Number.isInteger(value)) {
      state.error = `${inputs[key].name}: integer value required`;
      state.message = "";
      render();
      return;
    }
    payload[key] = value;
  }
  if (payload.blo_w > payload.bup_w) {
    state.error = "Blo must be <= Bup";
    state.message = "";
    render();
    return;
  }
  state.busy = true;
  state.error = "";
  state.message = "Saving and confirming configuration readback…";
  render();
  try {
    const result = await emsControllerSaveConfiguration(payload);
    if (!result?.readback?.verified) {
      throw new Error("Configuration readback verification failed");
    }
    state.configuration = {configuration: result.configuration};
    state.dirty = false;
    state.message = `Desired reference saved and verified · ${fmtTime(result.readback.read_back_at)} · ` +
      `${result.configuration.comparison_status || "updated"}`;
    await refreshStatus();
  } catch (error) {
    state.error = `Configuration save failed: ${error.message}`;
    state.message = "";
  } finally {
    state.busy = false;
    render();
  }
}

function renderPanel() {
  const host = state.elements.body;
  if (!host) return;
  host.replaceChildren();
  const status = state.status || {};
  const controller = status.controller || null;
  const online = state.online === true && controller;
  if (state.online === false && status.configured === false) {
    const banner = el("div", {className: "ems-banner warning"},
      "EMS Controller proxy is not configured for this Viewer. " +
      "Deployment requires the dedicated SSH tunnel and [ems_controller] token configuration.");
    host.append(banner);
    return;
  }
  if (!online) {
    const backend = el("div", {className: "ems-banner danger"});
    backend.append(el("strong", {}, "EMS Controller offline"));
    const error = status.error?.message || status.error || "Controller unreachable";
    backend.append(el("span", {}, ` · ${error}`));
    host.append(backend);
    if (state.events.length) renderEvents(host);
    return;
  }
  const summary = controller.configuration || {};
  const {desired, actual} = configValues();
  const differences = differenceFields();
  const overall = controller.overall_status || "unknown";
  const banner = el("div", {className: `ems-banner ${overall === "matches" ? "good" : overall === "differs" ? "warning" : "danger"}`});
  banner.append(el("strong", {}, `Shadow controller · ${overall.replaceAll("_", " ")}`));
  banner.append(el("span", {},
    ` · ${controller.shadow_only ? "Shadow only (no active control)" : "State unknown"} · ` +
    `${controller.physical_write_capability ? "write capability asserted" : "no inverter write capability"}`));
  host.append(banner);

  const strip = el("div", {className: "ems-status-grid"});
  const serviceStatus = status.service_status || (status.online ? "online" : "offline");
  strip.append(statusCard("Controller",
    `${serviceStatus} · ${controller.service || "controller"} ${controller.service_version || ""}`,
    status.online ? "good" : "danger"));
  strip.append(statusCard("Operating state",
    controller.shadow_only ? "Shadow · unarmed" : "Unknown", "good"));
  strip.append(statusCard("Last successful verification",
    fmtTime(controller.controller?.last_success_at ?? controller.communication?.last_success_at),
    controller.communication?.state === "ok" ? "good" :
      controller.communication?.state === "recovered" ? "good" : "warning"));
  strip.append(statusCard("Reference comparison", overall,
    overall === "matches" ? "good" : overall === "differs" ? "warning" : "danger"));
  host.append(strip);

  // Local acquisition health.
  const snapshot = controller.acquisition?.snapshot || {};
  const blocks = controller.evidence?.blocks || {};
  const blockValues = Object.values(blocks);
  const freshCount = blockValues.filter(item => item?.usable).length;
  const stale = (controller.freshness?.stale_or_unusable_blocks) || [];
  const localCard = el("section", {className: "ems-section"});
  localCard.append(el("div", {className: "ems-section-title"}, "Local acquisition · Omarchy"));
  const localGrid = el("div", {className: "ems-mini-grid"});
  localGrid.append(statusCard("Sequence", fmtValue(snapshot.sequence ?? controller.acquisition?.source),
    snapshot.communication_outcome === "success" ? "good" : "warning"));
  localGrid.append(statusCard("Outcome", snapshot.communication_outcome || "—",
    snapshot.communication_outcome === "success" ? "good" : "danger"));
  localGrid.append(statusCard("Fresh blocks", `${freshCount}/${blockValues.length}`,
    blockValues.length && freshCount === blockValues.length ? "good" : "warning"));
  localGrid.append(statusCard("Last cycle (UTC)",
    fmtTime(snapshot.cycle_completed_at)));
  localGrid.append(statusCard("Acquisition source",
    controller.acquisition?.source === "snapshot" ? "shared snapshot" : "direct gateway"));
  localGrid.append(statusCard("Ownership",
    snapshot.paused_for_ownership ? "yielded/paused" :
      snapshot.ownership?.lease?.mode || "—",
    snapshot.paused_for_ownership ? "warning" : "good"));
  localCard.append(localGrid);
  if (stale.length) {
    localCard.append(el("p", {className: "ems-inline-warning"},
      `Stale/unusable blocks: ${stale.join(", ")}`));
  }
  host.append(localCard);

  // Actual vs desired settings.
  const settings = el("section", {className: "ems-section"});
  settings.append(el("div", {className: "ems-section-title"}, "Actual vs desired Passive settings"));
  const header = el("div", {className: "ems-value-row ems-value-head"});
  header.append(el("span", {}, "Parameter"), el("strong", {}, "Desired"),
    el("strong", {}, "Actual"), el("span", {}, "Status"));
  settings.append(header);
  settings.append(valueRow("Operating mode",
    modeLabel(desired.mode), modeLabel(actual.mode, actual.mode_label), "",
    differences.has("mode"), "mode"));
  settings.append(valueRow("Gdes", desired.gdes_w, actual.gdes_w, "W",
    differences.has("gdes_w"), "gdes_w"));
  settings.append(valueRow("Blo", desired.blo_w, actual.blo_w, "W",
    differences.has("blo_w"), "blo_w"));
  settings.append(valueRow("Bup", desired.bup_w, actual.bup_w, "W",
    differences.has("bup_w"), "bup_w"));
  settings.append(valueRow("Timeout", desired.timeout_s, actual.timeout_s, "s",
    differences.has("timeout_s"), "timeout_s"));
  settings.append(valueRow("Timeout action", desired.timeout_action, actual.timeout_action, "",
    differences.has("timeout_action"), "timeout_action"));
  if ((controller.configuration?.differences || []).length) {
    settings.append(el("p", {className: "ems-inline-warning"},
      "Configuration differs: " +
      controller.configuration.differences.map(
        d => `${d.field} ${d.actual} → ${d.desired}`).join(", ")));
  }
  if ((controller.blockers || []).length) {
    settings.append(el("p", {className: "ems-inline-warning"},
      `Evidence blockers: ${controller.blockers.join(", ")}`));
  }
  host.append(settings);

  // Battery, protection, communication.
  const evidence = controller.evidence || {};
  const battery = evidence.battery || {};
  const protection = evidence.protection || {};
  const comm = controller.communication || {};
  const grid = el("div", {className: "ems-evidence-grid"});
  const batteryCard = el("section", {className: "ems-section"});
  batteryCard.append(el("div", {className: "ems-section-title"}, "Battery"));
  const batteryGrid = el("div", {className: "ems-mini-grid"});
  batteryGrid.append(statusCard("Power", fmtValue(battery.power_w, "W")));
  batteryGrid.append(statusCard("SOC", fmtValue(battery.soc_pct, "%")));
  batteryGrid.append(statusCard("Temperature", fmtValue(battery.temperature_c, "°C")));
  batteryGrid.append(statusCard("Voltage", fmtValue(battery.voltage_v, "V")));
  batteryGrid.append(statusCard("Current", fmtValue(battery.current_a, "A")));
  batteryGrid.append(statusCard("SOH", fmtValue(battery.soh_pct, "%")));
  batteryCard.append(batteryGrid);
  grid.append(batteryCard);

  const protectionCard = el("section", {className: "ems-section"});
  protectionCard.append(el("div", {className: "ems-section-title"}, "Protection, alarms & communication"));
  const protectionGrid = el("div", {className: "ems-mini-grid"});
  const protectionActive = Boolean(protection.bms_protection_nonzero);
  const alarmsActive = Boolean(protection.bms_alarms_nonzero);
  protectionGrid.append(statusCard("BMS protection",
    `${protection.bms_protection_0_raw ?? "—"} / ${protection.bms_protection_1_raw ?? "—"}`,
    protectionActive ? "danger" : protection.bms_protection_nonzero === false ? "good" : "warning"));
  protectionGrid.append(statusCard("BMS alarms raw",
    fmtValue(protection.bms_alarms_raw),
    alarmsActive ? "warning" : protection.bms_alarms_nonzero === false ? "good" : "warning"));
  protectionGrid.append(statusCard("Alarm bit meanings",
    protection.bms_alarm_bit_meanings_verified ? "verified" : "unresolved (never assumed clear)"));
  protectionGrid.append(statusCard("Charge limit",
    fmtValue(protection.battery_charge_current_limit_a, "A")));
  protectionGrid.append(statusCard("Discharge limit",
    fmtValue(protection.battery_discharge_current_limit_a, "A")));
  const commState = comm.state || "unknown";
  protectionGrid.append(statusCard("Communication",
    `${commState} · failures ${comm.consecutive_failures ?? 0} · backoff ${comm.backoff_s ?? "—"} s`,
    commState === "ok" || commState === "recovered" ? "good" : "warning"));
  protectionCard.append(protectionGrid);
  if (comm.last_error_message) {
    protectionCard.append(el("p", {className: "ems-inline-warning"},
      `Last communication error: ${comm.last_error_message}`));
  }
  if (alarmsActive) {
    protectionCard.append(el("p", {className: "ems-inline-warning"},
      "Raw BMS alarm bits are set; bit meanings are unresolved and are not treated as a confirmed fault or alarm-free state."));
  }
  grid.append(protectionCard);
  host.append(grid);

  // Configuration editor.
  const configSection = el("section", {className: "ems-section"});
  renderEditor(configSection);
  const storage = state.configuration?.configuration?.storage ||
    controller.configuration?.storage || {};
  configSection.append(el("p", {className: "ems-hint"},
    `Reference source: ${storage.source || "config default"}` +
    (storage.updated_at ? ` · persisted ${fmtTime(storage.updated_at)}` : "")));
  host.append(configSection);

  if (state.error) host.append(el("p", {className: "ems-banner danger"}, state.error));
  if (state.message) host.append(el("p", {className: "ems-banner good"}, state.message));
  host.append(el("p", {className: "ems-hint"},
    "Manual Inverter Control remains a separate panel. While shared acquisition is active, " +
    "manual control write transport is not available without direct-acquisition rollback/handover."));

  renderEvents(host);
}

function renderEvents(host) {
  const section = el("section", {className: "ems-section ems-events"});
  section.append(el("div", {className: "ems-section-title"},
    `Recent controller events (${state.events.length})`));
  if (!state.events.length) {
    section.append(el("p", {className: "ems-hint"}, "No controller events available."));
    host.append(section);
    return;
  }
  const table = el("div", {className: "ems-events-list", role: "list"});
  for (const event of [...state.events].reverse().slice(0, 20)) {
    const row = el("div", {className: `ems-event-row severity-${String(event.severity || "info").toLowerCase()}`, role: "listitem"});
    row.append(el("span", {className: "ems-event-time"}, fmtTime(event.timestamp)));
    row.append(el("span", {className: "ems-event-code"}, event.event || "event"));
    row.append(el("span", {className: "ems-event-detail"},
      event.details ? JSON.stringify(event.details).slice(0, 180) : ""));
    table.append(row);
  }
  section.append(table);
  host.append(section);
}

function render() {
  renderSummary();
  if (state.open) renderPanel();
}

async function refreshStatus() {
  try {
    const result = await emsControllerStatus(undefined, 50);
    state.status = result;
    state.online = Boolean(result.online);
    state.events = result.events || [];
    if (result.online) {
      try {
        const config = await emsControllerConfiguration();
        if (config.online && config.configuration) {
          state.configuration = {configuration: config.configuration};
        }
      } catch (error) {
        // Status remains usable; configuration read errors are shown below.
      }
    }
    state.error = result.error?.message ? `${result.error.category || "error"}: ${result.error.message}` : state.error && state.online ? "" : state.error;
    if (result.online && !state.error) state.error = "";
  } catch (error) {
    state.online = false;
    state.status = {configured: true, online: false,
      error: {category: "viewer_proxy_error", message: error.message}};
    state.error = `Viewer proxy error: ${error.message}`;
  }
  state.loaded = true;
  render();
}

function refreshLoop() {
  if (state.timer !== null) return;
  state.timer = window.setInterval(() => {
    if (document.visibilityState === "hidden") return;
    if (state.open) refreshStatus();
  }, REFRESH_MS);
}

export function setupEmsController() {
  const openButton = document.getElementById("ems-controller-open");
  const panel = document.getElementById("ems-controller-panel");
  const closeButton = document.getElementById("ems-controller-close");
  const body = document.getElementById("ems-controller-body");
  if (!openButton || !panel || !body) return;
  state.elements = {openButton, panel, body};
  openButton.addEventListener("click", () => {
    state.open = !state.open;
    panel.hidden = !state.open;
    openButton.setAttribute("aria-expanded", String(state.open));
    if (state.open) {
      if (!state.loaded) render();
      refreshStatus();
      refreshLoop();
    }
  });
  closeButton?.addEventListener("click", () => {
    state.open = false;
    panel.hidden = true;
    openButton.setAttribute("aria-expanded", "false");
  });
  render();
  // One bounded status fetch populates the header summary without changing
  // device acquisition or starting any polling while the panel is closed.
  refreshStatus().catch(() => {});
}
