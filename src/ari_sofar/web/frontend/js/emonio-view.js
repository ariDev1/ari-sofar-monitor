// Independent Emonio live measurements in the Viewer.
//
// Presentation only: reads the read-only service endpoint /api/v1/emonio/live
// (which reads the already-running Emonio Viewer) and the current SOFAR
// snapshot. Values, signs, timestamps and provenance stay separate; no write
// or Emonio acquisition is performed by the browser.
import {emonioLive} from "./api.js";
import {formatValue} from "./formatting.js";

const PHASES = ["l1", "l2", "l3", "total"];
const PHASE_LABELS = {l1: "L1 / A", l2: "L2 / B", l3: "L3 / C", total: "TOTAL (meter)"};
const POLL_MS = 2000;
const state = {
  latest: null,
  snapshot: null,
  deviceId: null,
  timer: null,
  busy: false,
  drawerOpen: false,
  collapsed: false,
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
  if (typeof Node !== "undefined" && text instanceof Node) node.append(text);
  else if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function setText(node, text) {
  if (node && node.textContent !== String(text ?? "")) node.textContent = String(text ?? "");
}

function channelValue(latest, phase, quantity, unit = "") {
  const channel = latest?.channels?.[`emonio_${phase}_${quantity}`];
  if (!channel || channel.value === null || channel.value === undefined) return "—";
  return `${formatValue(Number(channel.value), `emonio_${phase}_${quantity}`, channel.unit || unit)}${channel.unit ? ` ${channel.unit}` : ""}`;
}

function sofarValues() {
  const map = {};
  for (const item of state.snapshot?.measurements || []) {
    if (item?.name) map[item.name] = item.value;
  }
  return {
    pcc: {
      l1: map.pcc_active_power_l1,
      l2: map.pcc_active_power_l2,
      l3: map.pcc_active_power_l3,
      total: map.pcc_active_power_total,
    },
  };
}

function sofarValue(values, phase) {
  const value = values.pcc[phase];
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${formatValue(Number(value), `pcc_${phase}_active_power`, "W")} W`;
}

function statusBadgeText(status) {
  return {
    available: "Live · fresh",
    stale: "Stale",
    offline: "Viewer device offline",
    disabled: "Disabled",
    viewer_unavailable: "Emonio Viewer unavailable",
    viewer_error: "Viewer error",
    device_not_found: "Configured device not found",
    no_sample: "No sample yet",
    invalid_quality: "Invalid quality",
    invalid_timestamp: "Invalid timestamp",
    empty_source: "Empty source",
    read_error: "Read error",
    parse_error: "Parse error",
  }[status] || String(status || "Unknown").replaceAll("_", " ");
}

function statusMessage(latest) {
  if (!latest) return "Emonio live source not loaded yet.";
  const meta = latest.metadata || {};
  if (latest.status === "disabled") {
    return "Independent Emonio live source is disabled in the EMS configuration (no Emonio Viewer/Modbus access performed by EMS).";
  }
  if (latest.status === "available") {
    const age = meta.age_s === null || meta.age_s === undefined ? "—" : `${Number(meta.age_s).toFixed(2)} s`;
    return `Live independent Emonio Viewer sample · age ${age} · cycle ${meta.cycle_id ?? "—"} · ${meta.data_quality || "—"} · ${meta.transport || "—"}`;
  }
  return meta.error || statusBadgeText(latest.status);
}

function freshnessText(latest) {
  if (!latest) return "Freshness —";
  const meta = latest.metadata || {};
  if (latest.status === "disabled") return "Not enabled";
  const age = meta.age_s === null || meta.age_s === undefined ? "—" : `${Number(meta.age_s).toFixed(2)} s`;
  const maxAge = meta.max_age_s === null || meta.max_age_s === undefined ? "—" : `${Number(meta.max_age_s).toFixed(0)} s`;
  return `Fresh: ${latest.fresh ? "yes" : "no"} · age ${age} / limit ${maxAge}`;
}

function phaseMappingText(latest) {
  const mapping = latest?.phase_mapping || latest?.metadata?.phase_mapping || {};
  const entries = Object.entries(mapping).map(([source, target]) => `${source}→${target}`);
  return entries.length ? `Phase alignment: ${entries.join(" · ")}` : "Phase alignment: —";
}

function renderComparison() {
  const e = state.elements;
  if (!e.badge) return;
  const latest = state.latest;
  const status = latest?.status || "loading";
  e.badge.textContent = statusBadgeText(status);
  e.badge.dataset.status = status;
  e.freshness.textContent = freshnessText(latest);
  e.phaseNote.textContent = phaseMappingText(latest);
  e.deviceNote.textContent = latest?.metadata?.device_id
    ? `Viewer device ${latest.metadata.device_id}`
    : (latest?.configured_source === "viewer_api" ? "Emonio Viewer API" : "Emonio source");
  e.provenanceLine.textContent = statusMessage(latest);
  const meta = latest?.metadata || {};
  e.sourceLine.textContent = latest?.enabled
    ? `Source: ${latest.configured_source === "viewer_api" ? "existing ARI Emonio Viewer local HTTP API (GET-only)" : "existing Emonio Viewer recording CSV"} · independent of SOFAR · no Modbus owner added`
    : "Source disabled; no Emonio Viewer, Modbus/TCP or file access performed by EMS.";
  e.body.hidden = Boolean(state.collapsed);
  e.toggle.textContent = state.collapsed ? "Expand" : "Collapse";
  e.toggle.setAttribute("aria-expanded", String(!state.collapsed));
  const sofar = sofarValues();
  const query = (selector) => e.body.querySelector(selector);
  for (const phase of PHASES) {
    setText(query(`[data-emonio-sofar-p="${phase}"]`), sofarValue(sofar, phase));
    setText(query(`[data-emonio-p="${phase}"]`), channelValue(latest, phase, "active_power_w", "W"));
    setText(query(`[data-emonio-q="${phase}"]`), channelValue(latest, phase, "reactive_power_var", "var"));
    setText(query(`[data-emonio-u="${phase}"]`), channelValue(latest, phase, "voltage_v", "V"));
    setText(query(`[data-emonio-i="${phase}"]`), channelValue(latest, phase, "current_a", "A"));
    setText(query(`[data-emonio-pf="${phase}"]`), channelValue(latest, phase, "power_factor", ""));
  }
  const stale = !latest?.fresh || ["stale", "offline", "viewer_unavailable", "viewer_error", "disabled", "device_not_found", "no_sample", "invalid_quality", "invalid_timestamp"].includes(status);
  e.body.dataset.quality = latest?.status === "available" ? "valid" : stale ? "stale" : "invalid";
  const selectedName = state.deviceId ? state.deviceId : "selected device";
  e.sofarLabel.textContent = `SOFAR PCC active power P · ${selectedName}`;
  if (state.drawerOpen) renderDrawer();
}

function renderDrawer() {
  const e = state.elements;
  if (!e.drawer || !e.drawerBody) return;
  const latest = state.latest;
  const meta = latest?.metadata || {};
  const rows = [];
  const addRow = (label, phaseValues) => {
    const tr = el("tr");
    tr.append(el("td", {}, label));
    for (const phase of PHASES) tr.append(el("td", {}, phaseValues[phase] || "—"));
    rows.push(tr);
  };
  const byPhase = (quantity, unit) => {
    const values = {};
    for (const phase of PHASES) values[phase] = channelValue(latest, phase, quantity, unit);
    return values;
  };
  const sofar = sofarValues();
  addRow("SOFAR PCC P (selected)", {l1: sofarValue(sofar, "l1"), l2: sofarValue(sofar, "l2"),
    l3: sofarValue(sofar, "l3"), total: sofarValue(sofar, "total")});
  addRow("Emonio active P", byPhase("active_power_w", "W"));
  addRow("Emonio reactive Q", byPhase("reactive_power_var", "var"));
  addRow("Emonio apparent S", byPhase("apparent_power_va", "VA"));
  addRow("Emonio voltage RMS", byPhase("voltage_v", "V"));
  addRow("Emonio current RMS", byPhase("current_a", "A"));
  addRow("Emonio power factor", byPhase("power_factor", ""));
  const table = el("table", {className: "emonio-table", id: "emonio-detail-table"});
  const thead = el("thead");
  const head = el("tr");
  head.append(el("th", {}, "Quantity"));
  for (const phase of PHASES) head.append(el("th", {}, PHASE_LABELS[phase]));
  thead.append(head);
  const tbody = el("tbody");
  for (const tr of rows) tbody.append(tr);
  table.append(thead, tbody);
  const metaRows = [
    ["Status", `${statusBadgeText(latest?.status)}${latest?.fresh ? " · fresh" : ""}`],
    ["Source", latest?.configured_source || "—"],
    ["Viewer source", meta.source || "—"],
    ["Viewer device", meta.device_id || "—"],
    ["Viewer state / acquisition", `${meta.viewer_state || "—"} / ${meta.acquisition_state || "—"}`],
    ["Transport (owned by Emonio Viewer)", meta.transport || "—"],
    ["Firmware reported by Viewer", meta.firmware_version || "—"],
    ["Register map", meta.diagnostics?.register_map_id || "—"],
    ["Quality / warnings", `${meta.data_quality || "—"}${(meta.warnings || []).length ? ` · ${JSON.stringify(meta.warnings)}` : ""}`],
    ["Cycle ID", meta.cycle_id || "—"],
    ["Cycle started / finished (UTC)", `${meta.cycle_started_at || "—"} / ${meta.cycle_finished_at || meta.record_timestamp || "—"}`],
    ["Age / max age (s)", `${meta.age_s ?? "—"} / ${meta.max_age_s ?? "—"}`],
    ["Viewer sample_age_s", meta.sample_age_s ?? "—"],
    ["Measurement location", meta.measurement_location || "—"],
    ["Phase alignment", JSON.stringify(meta.phase_alignment || []),],
    ["Phase mapping", JSON.stringify(meta.phase_mapping || {})],
    ["Sign conventions", JSON.stringify(meta.sign_conventions || {})],
    ["Synchronization uncertainty (s)", meta.synchronization_uncertainty_s ?? "—"],
    ["Viewer derived phase arithmetic", JSON.stringify(latest?.viewer_derived || {})],
    ["Provenance", JSON.stringify(latest?.provenance || {})],
    ["Boundary / sync note", `${meta.boundary_note || ""} ${meta.synchronization_note || ""}`.trim()],
    ["Error", meta.error || "—"],
  ];
  const dl = el("dl", {className: "emonio-drawer-meta"});
  for (const [label, value] of metaRows) {
    dl.append(el("dt", {}, label), el("dd", {}, typeof value === "string" ? value : JSON.stringify(value)));
  }
  const channelProvenance = {};
  for (const [name, channel] of Object.entries(latest?.channels || {})) {
    channelProvenance[name] = {
      value: channel.value, unit: channel.unit, quality: channel.quality,
      observed_at: channel.observed_at, provenance: channel.provenance,
    };
  }
  const details = el("details");
  details.append(el("summary", {}, "Channel provenance (raw values, columns, cycle, phase mapping)"));
  details.append(el("pre", {}, JSON.stringify(channelProvenance, null, 2)));
  e.drawerBody.replaceChildren(
    el("p", {className: "control-extension-status"}, statusMessage(latest)),
    el("h3", {}, "SOFAR and Emonio side-by-side"),
    el("p", {className: "emonio-meta"}, "Measurement points differ: Emonio is an independent source upstream of the transformer branch and CHINT in the present topology; values are not merged into SOFAR PCC and no sign correction is applied."),
    el("div", {className: "emonio-table-wrap"}, table),
    el("h3", {}, "Freshness, phase alignment and provenance"),
    dl,
    details,
  );
}

async function refreshEmonio() {
  if (state.busy) return;
  state.busy = true;
  try {
    const latest = await emonioLive();
    state.latest = latest;
    renderComparison();
  } catch (error) {
    state.latest = {
      enabled: false, status: "viewer_unavailable", fresh: false,
      metadata: {error: `Service endpoint unavailable: ${error?.message || error}`},
      channels: {}, phase_mapping: {},
    };
    renderComparison();
  } finally {
    state.busy = false;
  }
}

export function renderEmonioSnapshot(snapshot, deviceId = null) {
  state.snapshot = snapshot;
  if (deviceId) state.deviceId = deviceId;
  renderComparison();
}

export function setupEmonioView() {
  const strip = document.getElementById("emonio-strip");
  if (!strip) return;
  const e = state.elements;
  e.badge = document.getElementById("emonio-status-badge");
  e.freshness = document.getElementById("emonio-freshness");
  e.phaseNote = document.getElementById("emonio-phase-note");
  e.deviceNote = document.getElementById("emonio-device-note");
  e.provenanceLine = document.getElementById("emonio-provenance-line");
  e.sourceLine = document.getElementById("emonio-source-line");
  e.sofarLabel = document.getElementById("emonio-sofar-label");
  e.body = document.getElementById("emonio-body");
  e.toggle = document.getElementById("emonio-toggle");
  e.open = document.getElementById("emonio-open");
  e.drawer = document.getElementById("emonio-drawer");
  e.drawerBody = document.getElementById("emonio-drawer-body");
  e.close = document.getElementById("emonio-drawer-close");
  e.toggle?.addEventListener("click", () => {
    state.collapsed = !state.collapsed;
    renderComparison();
  });
  e.open?.addEventListener("click", () => {
    state.drawerOpen = true;
    if (e.drawer) e.drawer.hidden = false;
    renderDrawer();
    refreshEmonio();
  });
  e.close?.addEventListener("click", () => {
    state.drawerOpen = false;
    if (e.drawer) e.drawer.hidden = true;
  });
  window.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.drawerOpen) {
      state.drawerOpen = false;
      if (e.drawer) e.drawer.hidden = true;
    }
  });
  refreshEmonio();
  if (state.timer === null) {
    state.timer = setInterval(() => {
      if (!document.hidden) refreshEmonio();
    }, POLL_MS);
  }
  renderComparison();
}

export function refreshEmonioView() {
  return refreshEmonio();
}
