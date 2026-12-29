// Compact internal-measurement presentation. All values come from persisted
// observations; latest-cycle presence and independent last-success are distinct.
import {showInternalHistory} from "./history.js";
import {closeDrawers} from "./drawers.js";
import {revealPanel} from "./workspace.js";
import {electricalPresentation, applyElectricalValue} from "./color-semantics.js";
import {normalizeUnit} from "./formatting.js";

const text = (id, value) => {
  const node = document.getElementById(id);
  if (node) node.textContent = value ?? "—";
};
const num = value => value == null ? "—" :
  String(Number(Number(value).toPrecision(8)));
const utc = value => value ? value.replace("T", " ").replace("+00:00", "Z") : "—";
const age = seconds => seconds == null ? "—" :
  seconds < 120 ? `${seconds.toFixed(1)} s` :
  seconds < 7200 ? `${(seconds / 60).toFixed(1)} min` :
  `${(seconds / 3600).toFixed(1)} h`;

function statusClass(status) {
  if (["acquired_latest_cycle", "fresh_previous_observation"].includes(status))
    return "fresh";
  if (status === "last_successful_observation") return "recent";
  if (status === "stale_observation") return "stale";
  if (["communication_failure", "unsupported", "capability_unknown"].includes(status))
    return "warning";
  return "missing";
}

const STATUS_TEXT = {
  acquired_latest_cycle: "Latest observation",
  fresh_previous_observation: "Latest observation — not in current snapshot",
  last_successful_observation: "Previous observation",
  stale_observation: "Stale observation",
  communication_failure: "Communication failure",
  unsupported: "Unsupported by mask",
  capability_unknown: "Capability unknown",
  never_acquired: "Not observed",
};
const WARNING_STATUSES = ["stale_observation", "communication_failure",
  "unsupported", "capability_unknown", "never_acquired"];
const human = value => {
  if (!value) return null;
  const clean = String(value).split(" (")[0].trim();
  return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : null;
};
function renderItem(prefix, item, unitFallback) {
  const measurement = item?.measurement;
  text(`${prefix}-value`, measurement ? num(measurement.value) : "Not observed");
  if (prefix === "internal-bus") {
    const valueNode = document.getElementById(`${prefix}-value`);
    const unavailable = !measurement || ["unsupported", "capability_unknown",
      "never_acquired", "communication_failure"].includes(item?.status);
    applyElectricalValue(valueNode, electricalPresentation(
      measurement?.name || "dc_bus_voltage", measurement?.value, measurement, {
        valueText: measurement ? "value" : "—",
        stale: item?.status === "stale_observation",
        unavailable,
      }));
  }
  text(`${prefix}-unit`, measurement ? normalizeUnit(measurement.unit === "1" ? "" :
    measurement.unit || unitFallback || "") : "");
  text(`${prefix}-status`, STATUS_TEXT[item?.status] ||
    (measurement ? "Observation" : "Not observed"));
  const status = document.getElementById(`${prefix}-status`);
  if (status) status.className = `internal-meta internal-${statusClass(item?.status)}`;
  if (measurement) {
    text(`${prefix}-age`, `Observed ${utc(item.observed_at)} · age ${age(item.age_seconds)}` +
      `${item.in_latest_cycle ? " · in this cycle" : " · previous observation"}`);
  } else {
    text(`${prefix}-age`, item?.note || "No stored observation");
  }
  const capability = document.getElementById(`${prefix}-capability`);
  if (capability) {
    let label;
    if (prefix === "internal-bus" && item?.capability === "not_acquired" && measurement) {
      label = "latest observation — not in current snapshot";
    } else if (prefix === "internal-state") {
      label = item?.capability ? String(item.capability).replaceAll("_", " ") : "Code";
      if (label.toLowerCase() === "code") label = "Code";
    } else {
      label = item?.capability || "—";
      label = label.replaceAll("_", " ");
      if (label === "not acquired") label = "not in current snapshot";
    }
    capability.textContent = label;
    capability.title = item?.note || "";
  }
  text(`${prefix}-technical`, measurement ?
    `${item.status || "unknown"} · observed ${item.observed_at} · catalogue ` +
    `${measurement.catalogue_id || "—"} / ${measurement.decoder_version || "—"} · ` +
    `capability ${item.capability || "unknown"}` +
    `${item.note ? ` · ${item.note}` : ""}` : "No stored observation");
}

export function renderInternal(snapshot) {
  const internal = snapshot?.internal;
  if (!internal) {
    for (const prefix of ["internal-bus", "internal-state"])
      renderItem(prefix, null);
    const warning = document.getElementById("internal-warning");
    if (warning) { warning.textContent = "Not acquired"; warning.hidden = false; }
    text("internal-capability", "No stored capability evidence");
    text("internal-policy", "—");
    text("internal-block", "—");
    return;
  }
  renderItem("internal-bus", internal.dc_bus, "V");
  renderItem("internal-state", internal.state, "code");
  const bus = internal.dc_bus || {}, state = internal.state || {};
  // Only genuine warnings remain permanently visible; normal acquisition
  // states are available in the technical details.
  const warning = document.getElementById("internal-warning");
  if (warning) {
    const busWarning = WARNING_STATUSES.includes(bus.status);
    const stateWarning = WARNING_STATUSES.includes(state.status);
    const parts = [];
    if (busWarning) parts.push(`DC bus ${(STATUS_TEXT[bus.status] || "unavailable").toLowerCase()}`);
    if (stateWarning) parts.push(`state ${(STATUS_TEXT[state.status] || "unavailable").toLowerCase()}`);
    warning.textContent = parts.join(" · ");
    warning.hidden = !parts.length;
    warning.title = `${bus.note || ""} ${state.note || ""}`.trim();
  }
  const interpretation = human(state.interpretation);
  text("internal-state-interpretation",
    interpretation || (state.measurement ?
      `Code ${num(state.measurement.value)} · no documented interpretation` :
      "No documented interpretation available"));
  const interpretationNode = document.getElementById("internal-state-interpretation");
  if (interpretationNode && state.interpretation)
    interpretationNode.title = state.interpretation;
  text("internal-capability",
    `DC bus capability: ${(bus.capability || "not acquired").replaceAll("_", " ")}` +
    `${bus.capability_supported === true ? " · bit 12 set" : ""} · mask ` +
    `${bus.mask_words ? JSON.stringify(bus.mask_words) : "not observed"}`);
  text("internal-policy",
    `Targets: DC bus ${bus.target_interval_s ?? "—"} s · state ` +
    `${state.target_interval_s ?? "—"} s · fresh after ${bus.fresh_after_s ?? "—"} s · ` +
    `stale after ${bus.stale_after_s ?? "—"} s`);
  const block = bus.latest_block || state.latest_block;
  text("internal-block", block ?
    `Latest internal request: ${block.outcome || "unknown"}` +
    `${block.error ? ` · ${block.error}` : ""} · ${utc(block.response_received_at || block.request_started_at)}` :
    "No internal request outcome stored");
}

export function setupInternal() {
  document.addEventListener("click", event => {
    const evidence = event.target.closest("[data-open-device]");
    if (evidence) {
      document.querySelector('footer button[data-open="device"]')?.click();
      return;
    }
    const button = event.target.closest("[data-internal-history]");
    if (!button) return;
    // Device Details and the main internal strip share this navigation:
    // close any obstructing drawer and reveal history without changing its
    // selected context or violating the workspace panel/focus semantics.
    closeDrawers();
    showInternalHistory(button.dataset.internalHistory);
    revealPanel("history");
    document.querySelector(".history-panel")?.scrollIntoView(
      {behavior: "smooth", block: "start"});
    const plot = document.getElementById("history-plot");
    if (plot) {
      try { plot.focus({preventScroll: true}); } catch (error) { plot.focus(); }
    }
  });
}
