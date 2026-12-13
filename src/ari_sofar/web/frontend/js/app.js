import {version, registry, latest, diagnostic, catalogue} from "./api.js";
import {renderMeasurements} from "./measurements.js";
import {renderQuadrant, quadrantSummary} from "./quadrant.js";
import {refreshHistory, resetHistory, setupHistory, state as historyState} from "./history.js";
import {setupDrawers, updateContext, setDeviceNames} from "./drawers.js";
import {setupStorage} from "./storage.js";
import {refreshMeterSummary} from "./meter.js";
import {renderInternal, setupInternal} from "./internal.js";
import {setupWorkspace, updateSummaries, isPanelCollapsed,
  onPanelExpanded} from "./workspace.js";
const text = (id, value) => { document.getElementById(id).textContent = value ?? "—"; };
const devices = new Map();
let selected = null, generation = 0, socket = null, snapshot = null;
let lastStatus = null;
let refreshTimer = null, reconnectTimer = null;
let lastRegistryRefresh = 0;
async function refreshRegistry() {
  const result = await registry();
  for (const device of result.devices) devices.set(device.id, device);
  setDeviceNames(result.devices);
  lastRegistryRefresh = Date.now();
}
function current(id, token) { return selected === id && generation === token; }
function workerLabel(device, status) {
  if (!device?.enabled) return "Disabled";
  if (!status?.worker_running) return "Not acquiring";
  if (status.last_communication_failure?.request_started_at > (status.last_success_at || ""))
    return "Communication error";
  return status.fresh ? "Online" : status.has_history ? "Stale" : "Waiting";
}
function setChip(id, status) {
  const chip = [...document.querySelectorAll(".device-chips button")].find(b => b.dataset.id === id);
  if (!chip) return;
  const device = devices.get(id);
  chip.textContent = `${device.name} · ${workerLabel(device, status)}`;
  chip.title = `${device.name} · ${workerLabel(device, status)} · ` +
    `last success ${status?.last_success_at || "never"} · ` +
    `last failure ${status?.last_communication_failure?.error || "none"}`;
}
async function refresh(id = selected, token = generation) {
  if (!id) return;
  const [data, status] = await Promise.all([latest(id), diagnostic(id)]);
  if (!current(id, token)) return; // stale HTTP data from a previous device never renders.
  if (snapshot?.cycle?.started_at && data.cycle?.started_at &&
      data.cycle.started_at < snapshot.cycle.started_at) return;
  snapshot = data;
  renderMeasurements(data, devices.get(id), status);
  renderInternal(data);
  lastStatus = status;
  // A collapsed chart does no drawing work; expanding re-renders from the
  // latest evidence. Header summaries always update from stored measurements.
  if (!isPanelCollapsed("quadrant")) renderQuadrant(data);
  updateSummaries({snapshot: data, status, quadrant: quadrantSummary(data)});
  const device = devices.get(id), cycle = data.cycle;
  setChip(id, status);
  text("device-name", device?.name || id);
  document.getElementById("device-name").title = device?.name || id;
  text("target-address", device?.address);
  text("transport", device?.transport?.replaceAll("_", " ").toUpperCase());
  text("device-state", !status.worker_running ? "Not acquiring" :
    status.last_communication_failure?.request_started_at > (status.last_success_at || "")
      ? "Communication error" : status.fresh ? "Online" :
      status.has_history ? "No fresh response" : "No history");
  document.getElementById("device-state").title = workerLabel(device, status) +
    ` · ${status.last_communication_failure?.error || "no recorded failure"}`;
  text("acquisition-state", status.worker_running ? "Running" : "Not running");
  const qualityLabel = !cycle ? "No sample" : !data.measurements.length ? "No measurements" :
    data.measurements.some(m => m.semantic_status !== "validated" ||
      !["validated", "not_applicable"].includes(m.sign_status)) ? "Provisional" : "Validated";
  text("quality-state", qualityLabel);
  document.getElementById("quality-state").title = cycle ?
    `${cycle.communication_outcome === "success" ? "Received" : cycle.communication_outcome}` +
    ` · ${qualityLabel.toLowerCase()} measurement semantics` : "No acquisition sample";
  text("sample-age", status.age_seconds == null ? "—" : `${status.age_seconds.toFixed(2)} s`);
  text("poll-interval", `${device?.poll_interval ?? "—"} s`);
  const controller = device?.discovery?.values?.dsp_master_firmware;
  text("firmware", controller ? `${controller.value}${controller.stale ? " · stale" : ""}` :
    device?.firmware ? `${device.firmware} · local reference` : "—");
  document.getElementById("firmware").title = controller ?
    `${controller.value} · inverter master DSP · ${controller.validation_status} · ${controller.observed_at}` :
    device?.firmware ? `${device.firmware} · locally configured reference, not acquired` : "Not acquired";
  text("latency", data.blocks.map(b => b.latency_ms).filter(v => v != null)
    .reduce((a, v) => a + v, 0).toFixed(1) + " ms");
  document.getElementById("latency").title =
    "Sum of communication latencies for the latest stored cycle; not wall-clock cycle duration";
  text("diag-summary", status.fresh ? "Fresh" : status.has_history ? "Outdated" : "No data");
  text("raw-summary", `${data.blocks.reduce((n, b) => n + (b.raw_words?.length || 0), 0)} words`);
  text("footer-cycle", cycle ? `${device?.name || id} · ${
    cycle.communication_outcome === "success" ? "Received" : cycle.communication_outcome}` : "No acquisition history");
  updateContext(device, cycle?.cycle_id);
  refreshMeterSummary(id).catch(() => {});
  if (!historyState.paused && historyState.follow) await refreshHistory();
}
async function select(id) {
  if (!devices.has(id)) return;
  selected = id;
  generation++;
  const token = generation;
  document.getElementById("device-select").value = id;
  for (const chip of document.querySelectorAll(".device-chips button"))
    chip.classList.toggle("active", chip.dataset.id === id);
  snapshot = null;
  renderMeasurements(null);
  renderQuadrant(null);
  updateContext(devices.get(id), null);
  resetHistory(id);
  let response;
  try { response = await catalogue(id); }
  catch (error) { if (devices.get(id)?.enabled) throw error; response = {definitions: []}; }
  if (!current(id, token)) return;
  resetHistory(id, response.definitions);
  historyState.pollInterval = devices.get(id)?.poll_interval || 1;
  await refresh(id, token);
}
function connect() {
  if (socket) socket.close();
  socket = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws/v1/measurements`);
  text("stream-state", "Connecting");
  socket.onopen = () => text("stream-state", "Connected");
  socket.onmessage = event => {
    const payload = JSON.parse(event.data);
    if (payload.device_id === selected) {
      const token = generation;
      refresh(selected, token).catch(showError);
    }
    const chip = document.querySelector(`.device-chips button[data-id="${CSS.escape(payload.device_id)}"]`);
    if (chip && payload.device_id !== selected)
      diagnostic(payload.device_id).then(status => setChip(payload.device_id, status)).catch(showError);
  };
  socket.onclose = () => {
    text("stream-state", "Reconnecting");
    reconnectTimer = setTimeout(connect, 2000);
  };
  socket.onerror = () => text("stream-state", "Error");
}
function showError(error) {
  text("strip-state", `Data request failed · ${error.message}`);
  console.error(error);
}
async function init() {
  setupWorkspace();
  setupDrawers();
  setupStorage();
  setupHistory();
  setupInternal();
  onPanelExpanded("quadrant", () => {
    renderQuadrant(snapshot);
    updateSummaries({snapshot, status: lastStatus, quadrant: quadrantSummary(snapshot)});
  });
  const consistency = document.getElementById("ac-consistency-toggle");
  consistency.addEventListener("click", () => {
    const open = consistency.getAttribute("aria-expanded") === "true";
    consistency.setAttribute("aria-expanded", String(!open));
    document.getElementById("ac-consistency").hidden = open;
  });
  try {
    const running = await version();
    text("app-version", `v${running.version}`);
  } catch (error) {
    // Never display a guessed release number; the backend is authoritative.
    text("app-version", "v—");
    console.error(error);
  }
  for (const name of ["pq-location", "show-l1", "show-l2", "show-l3", "show-total", "pq-scale"])
    document.getElementById(name).addEventListener("change", () => {
      if (!isPanelCollapsed("quadrant")) renderQuadrant(snapshot);
      updateSummaries({snapshot, status: lastStatus,
        quadrant: quadrantSummary(snapshot)});
    });
  document.getElementById("device-select").addEventListener("change", event => select(event.target.value).catch(showError));
  const result = await registry();
  lastRegistryRefresh = Date.now();
  setDeviceNames(result.devices);
  const selector = document.getElementById("device-select"), chips = document.getElementById("device-chips");
  for (const device of result.devices) {
    devices.set(device.id, device);
    const option = document.createElement("option");
    option.value = device.id;
    option.textContent = `${device.name} · ${device.enabled ? "Enabled" : "Disabled"}`;
    selector.append(option);
    const chip = document.createElement("button");
    chip.type = "button";
    chip.dataset.id = device.id;
    chip.textContent = `${device.name} · ${device.enabled ? "Enabled" : "Disabled"}`;
    chip.addEventListener("click", () => select(device.id).catch(showError));
    chips.append(chip);
  }
  for (const [id, reason] of result.invalid_devices || []) {
    const chip = document.createElement("span");
    chip.className = "device-configuration-error";
    chip.textContent = `${id} · Configuration error`;
    chip.title = reason;
    chips.append(chip);
  }
  await Promise.all(result.devices.map(async device => {
    try { setChip(device.id, await diagnostic(device.id)); } catch (error) { showError(error); }
  }));
  if (result.devices.length) await select(result.devices.find(d => d.enabled)?.id || result.devices[0].id);
  connect();
  refreshTimer = setInterval(() => {
    if (selected) (async () => {
      if (Date.now() - lastRegistryRefresh >= 30000) await refreshRegistry();
      await refresh(selected, generation);
    })().catch(showError);
  }, 5000);
}
init().catch(showError);
