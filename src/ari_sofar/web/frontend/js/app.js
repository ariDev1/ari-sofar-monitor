import {registry, latest, diagnostic, catalogue} from "./api.js";
import {renderMeasurements} from "./measurements.js";
import {renderQuadrant} from "./quadrant.js";
import {refreshHistory, resetHistory, setupHistory, state as historyState} from "./history.js";
import {setupDrawers, updateContext} from "./drawers.js";
const text = (id, value) => { document.getElementById(id).textContent = value ?? "—"; };
const devices = new Map();
let selected = null, generation = 0, socket = null, snapshot = null;
let refreshTimer = null, reconnectTimer = null;
function current(id, token) { return selected === id && generation === token; }
async function refresh(id = selected, token = generation) {
  if (!id) return;
  const [data, status] = await Promise.all([latest(id), diagnostic(id)]);
  if (!current(id, token)) return; // stale HTTP data from a previous device never renders.
  if (snapshot?.cycle?.started_at && data.cycle?.started_at &&
      data.cycle.started_at < snapshot.cycle.started_at) return;
  snapshot = data;
  renderMeasurements(data, devices.get(id));
  renderQuadrant(data);
  const device = devices.get(id), cycle = data.cycle;
  text("device-name", device?.name || id);
  text("target-address", device?.address);
  text("transport", device?.transport?.toUpperCase());
  text("device-state", !status.worker_running ? "NO WORKER" :
    status.last_communication_failure?.request_started_at > (status.last_success_at || "")
      ? "COMMUNICATION ERROR" : status.fresh ? "ONLINE" :
      status.has_history ? "NO FRESH RESPONSE" : "NO HISTORY");
  text("acquisition-state", status.worker_running ? "RUNNING" : "NOT RUNNING");
  text("quality-state", cycle ? `${cycle.communication_outcome} · ${
    !data.measurements.length ? "NO MEASUREMENTS" :
    data.measurements.some(m => m.semantic_status !== "validated" ||
      !["validated", "not_applicable"].includes(m.sign_status)) ? "PROVISIONAL" : "VALIDATED"}` : "NO SAMPLE");
  text("sample-age", status.age_seconds == null ? "—" : `${status.age_seconds.toFixed(2)} s`);
  text("poll-interval", `${device?.poll_interval ?? "—"} s`);
  text("firmware", device?.firmware);
  text("latency", data.blocks.map(b => b.latency_ms).filter(v => v != null)
    .reduce((a, v) => a + v, 0).toFixed(1) + " ms / cycle");
  text("diag-summary", status.fresh ? "FRESH" : status.has_history ? "OUTDATED" : "NO DATA");
  text("raw-summary", `${data.blocks.reduce((n, b) => n + (b.raw_words?.length || 0), 0)} WORDS`);
  text("footer-cycle", cycle ? `${id} · ${cycle.cycle_id} · ${cycle.communication_outcome}` : "NO ACQUISITION HISTORY");
  updateContext(device, cycle?.cycle_id);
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
  const channels = document.getElementById("history-channel");
  channels.replaceChildren();
  for (const definition of response.definitions) {
    const option = document.createElement("option");
    option.value = definition.id;
    option.textContent = `${definition.id} · ${definition.location}`;
    option.dataset.location = definition.location;
    channels.append(option);
  }
  historyState.channel = response.definitions.some(d => d.id === "inverter_active_power_total")
    ? "inverter_active_power_total" : response.definitions[0]?.id;
  channels.value = historyState.channel;
  await refresh(id, token);
}
function connect() {
  if (socket) socket.close();
  socket = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws/v1/measurements`);
  text("stream-state", "CONNECTING");
  socket.onopen = () => text("stream-state", "CONNECTED");
  socket.onmessage = event => {
    const payload = JSON.parse(event.data);
    if (payload.device_id === selected) {
      const token = generation;
      refresh(selected, token).catch(showError);
    }
    const chip = document.querySelector(`.device-chips button[data-id="${CSS.escape(payload.device_id)}"]`);
    if (chip) chip.title = `${payload.type} · ${payload.cycle_id || payload.errors?.detail || "no cycle"}`;
  };
  socket.onclose = () => {
    text("stream-state", "RECONNECTING");
    reconnectTimer = setTimeout(connect, 2000);
  };
  socket.onerror = () => text("stream-state", "ERROR");
}
function showError(error) {
  text("strip-state", `QUERY ERROR · ${error.message}`);
  console.error(error);
}
async function init() {
  setupDrawers();
  setupHistory();
  for (const name of ["pq-location", "show-l1", "show-l2", "show-l3", "show-total"])
    document.getElementById(name).addEventListener("change", () => renderQuadrant(snapshot));
  document.getElementById("device-select").addEventListener("change", event => select(event.target.value).catch(showError));
  document.getElementById("history-channel").addEventListener("change", event => {
    historyState.channel = event.target.value; historyState.index = -1; refreshHistory().catch(showError);
  });
  document.getElementById("history-window").addEventListener("change", () => refreshHistory().catch(showError));
  const result = await registry();
  const selector = document.getElementById("device-select"), chips = document.getElementById("device-chips");
  for (const device of result.devices) {
    devices.set(device.id, device);
    const option = document.createElement("option");
    option.value = device.id;
    option.textContent = `${device.name} · ${device.enabled ? "ENABLED" : "DISABLED"}`;
    selector.append(option);
    const chip = document.createElement("button");
    chip.type = "button";
    chip.dataset.id = device.id;
    chip.textContent = `${device.id.toUpperCase()} · ${device.enabled ? "ON" : "OFF"}`;
    chip.addEventListener("click", () => select(device.id).catch(showError));
    chips.append(chip);
  }
  if (result.devices.length) await select(result.devices.find(d => d.enabled)?.id || result.devices[0].id);
  connect();
  refreshTimer = setInterval(() => {
    if (selected) refresh(selected, generation).catch(showError);
  }, 5000);
}
init().catch(showError);
