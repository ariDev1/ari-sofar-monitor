// Compact internal-measurement presentation. All values come from persisted
// observations; latest-cycle presence and independent last-success are distinct.
import {showInternalHistory} from "./history.js";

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

function renderItem(prefix, item, unitFallback) {
  const measurement = item?.measurement;
  text(`${prefix}-value`, measurement ? num(measurement.value) : "Not observed");
  text(`${prefix}-unit`, measurement ? (measurement.unit === "1" ? "" :
    measurement.unit || unitFallback || "") : "");
  text(`${prefix}-status`, item?.status_label || "No stored observation");
  const status = document.getElementById(`${prefix}-status`);
  if (status) status.className = `internal-meta internal-${statusClass(item?.status)}`;
  if (measurement) {
    text(`${prefix}-age`, `Observed ${utc(item.observed_at)} · age ${age(item.age_seconds)}` +
      `${item.in_latest_cycle ? " · in latest cycle" : " · previous observation"}`);
  } else {
    text(`${prefix}-age`, item?.note || "No stored observation");
  }
  const capability = document.getElementById(`${prefix}-capability`);
  if (capability) {
    const label = item?.capability ||
      (prefix === "internal-state" ? "code" : "—");
    capability.textContent = label.replaceAll("_", " ");
    capability.title = item?.note || "";
  }
}

export function renderInternal(snapshot) {
  const internal = snapshot?.internal;
  if (!internal) {
    for (const prefix of ["internal-bus", "internal-state"])
      renderItem(prefix, null);
    text("internal-freshness", "No internal evidence");
    text("internal-capability", "No stored capability evidence");
    text("internal-policy", "—");
    text("internal-block", "—");
    return;
  }
  renderItem("internal-bus", internal.dc_bus, "V");
  renderItem("internal-state", internal.state, "code");
  const bus = internal.dc_bus || {}, state = internal.state || {};
  const shortStatus = value => ({
    acquired_latest_cycle: "latest cycle",
    fresh_previous_observation: "fresh previous",
    last_successful_observation: "last successful",
    stale_observation: "stale",
    never_acquired: "never acquired",
    unsupported: "unsupported",
    capability_unknown: "capability unknown",
    communication_failure: "communication failure",
  }[value] || value || "unknown");
  text("internal-freshness",
    state.status === bus.status ?
      `State and bus: ${shortStatus(state.status)}` :
      `State: ${shortStatus(state.status)} · bus: ${shortStatus(bus.status)}`);
  const freshness = document.getElementById("internal-freshness");
  if (freshness) {
    const warning = [state.status, bus.status].some(value =>
      ["communication_failure", "stale_observation", "unsupported",
       "capability_unknown", "never_acquired"].includes(value));
    freshness.className = `internal-freshness ${warning ? "warning" : "ok"}`;
    freshness.title = `${state.note || ""} ${bus.note || ""}`.trim();
  }
  text("internal-state-interpretation",
    state.interpretation || "No documented interpretation available");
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
    showInternalHistory(button.dataset.internalHistory);
    document.querySelector(".history-panel")?.scrollIntoView(
      {behavior: "smooth", block: "start"});
  });
}
