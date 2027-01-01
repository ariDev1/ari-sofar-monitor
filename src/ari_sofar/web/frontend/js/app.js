import {version, application, registry, latest, diagnostic, catalogue,
  acquisitionState, setAcquisition} from "./api.js";
import {isFreshWithLimitations, limitationSummary} from "./freshness.js";
import {renderMeasurements, setAcBarsPaused, setAcWorkspaceSuppressed} from "./measurements.js";
import {renderQuadrant, quadrantSummary, setupQuadrantResize} from "./quadrant.js";
import {renderPlot, refreshHistory, resetHistory, setupHistory, focusHistoryAt, state as historyState} from "./history.js";
import {initializeThemeToggle, onThemeChange} from "./theme.js";
import {setupDrawers, updateContext, setDeviceNames} from "./drawers.js";
import {setupStorage} from "./storage.js";
import {refreshMeterSummary} from "./meter.js";
import {renderInternal, setupInternal} from "./internal.js";
import {setupWorkspace, updateSummaries, isPanelContentHidden, isFocusMode,
  onPanelExpanded, onFocusChange, revealPanel} from "./workspace.js";
import {setupMeasurementPresentation} from "./measurement-presentation.js";
import {setupExternalMeasurements} from "./external-measurements.js";
import {setupBaseline, recordSnapshot, renderBaseline} from "./baseline.js";
import {setupInverterControl} from "./inverter-control.js";
import {setupEmsController} from "./ems-controller.js";
import {setupSystemLog} from "./system-log.js";
import {setupControlExtensions} from "./control-extensions.js";
import {onVisibilityChange, pageHidden, backoffDelayMs} from "./refresh-scheduler.js";
const text = (id, value) => { document.getElementById(id).textContent = value ?? "—"; };
const devices = new Map();
const SOCKET_STALL_MS = 5000;
let selected = null, generation = 0, socket = null, snapshot = null;
let lastStatus = null;
let refreshTimer = null, reconnectTimer = null;
let lastRegistryRefresh = 0;
let refreshQueued = false, lastRefreshStarted = 0;
let activeRefresh = null, refreshRequestId = 0;
const socketDeviceMessageAt = new Map();
let statusCache = {id: null, at: 0, value: null};
const chipStatusAt = new Map();
let acquisition = null;
let acquisitionPollTimer = null;
let acquisitionPollUntil = 0;
let acquisitionPending = false;
let acquisitionPollInFlight = false;
let acquisitionPollController = null;
let reconnectAttempt = 0;
async function refreshRegistry() {
  const result = await registry(undefined, {fresh: true});
  for (const device of result.devices) devices.set(device.id, device);
  setDeviceNames(result.devices);
  lastRegistryRefresh = Date.now();
}
function current(id, token) { return selected === id && generation === token; }
function workerLabel(device, status) {
  if (!device?.enabled) return "Disabled";
  const actual = status?.acquisition?.actual;
  if (!status?.worker_running) return "Worker not running";
  if (actual === "paused") return "Paused";
  if (actual === "pausing") return "Pausing…";
  if (actual === "resuming") return "Resuming…";
  if (actual === "offline") return "Offline";
  if (status.last_communication_failure?.request_started_at > (status.last_success_at || ""))
    return "Communication error";
  if (isFreshWithLimitations(status)) return "Fresh with limitations";
  return status.fresh ? "Online" : status.has_history ? "Stale" : "Waiting";
}
function setChip(id, status) {
  const chip = [...document.querySelectorAll(".device-chips button")].find(b => b.dataset.id === id);
  if (!chip) return;
  const device = devices.get(id);
  const limitation = isFreshWithLimitations(status) ?
    ` · degraded: ${limitationSummary(status)}` : "";
  chip.textContent = `${device.name} · ${workerLabel(device, status)}`;
  chip.title = `${device.name} · ${workerLabel(device, status)}${limitation} · ` +
    `last success ${status?.last_success_at || "never"} · ` +
    `last failure ${status?.last_communication_failure?.error || "none"}`;
}
function acquisitionLabel(actual) {
  return {online: "Online", paused: "Paused", pausing: "Pausing…",
          resuming: "Resuming…", offline: "Offline"}[actual] || "Unknown";
}
function acquisitionTimestamp(value) {
  const parsed = Date.parse(value?.updated_at || "");
  return Number.isFinite(parsed) ? parsed : null;
}
function acceptAcquisition(value) {
  if (!value) return !acquisition;
  if (selected && value.device_id && value.device_id !== selected) return false;
  if (!acquisition) return true;
  if (value.device_id && acquisition.device_id &&
      value.device_id !== acquisition.device_id) return true;
  const next = acquisitionTimestamp(value);
  const current = acquisitionTimestamp(acquisition);
  return next == null || current == null || next >= current;
}
function clearAcquisitionPoll() {
  if (acquisitionPollTimer !== null) {
    clearInterval(acquisitionPollTimer);
    acquisitionPollTimer = null;
  }
  acquisitionPollController?.abort();
  acquisitionPollController = null;
  acquisitionPollInFlight = false;
}
function renderAcquisition(value) {
  if (!acceptAcquisition(value)) return;
  acquisition = value || null;
  const actual = value?.actual || "unknown";
  const button = document.getElementById("acquisition-toggle");
  const note = document.getElementById("acquisition-note");
  if (!button) return;
  const workerState = document.getElementById("acquisition-state");
  if (workerState) workerState.title =
    "Actual local acquisition worker state. Requested vs actual state and transition errors are shown in Diagnostics.";
  const deviceState = document.getElementById("device-state");
  if (deviceState) {
    const limitation = lastStatus &&
      isFreshWithLimitations(lastStatus) && lastStatus.fresh !== false ?
      ` · degraded limitation: ${limitationSummary(lastStatus)}` : "";
    deviceState.title =
      "Communication/freshness state of completed cycles; distinct from " +
      "inverter operating-state code and browser stream connection." +
      limitation;
  }
  if (lastStatus && lastStatus.worker_running === false) {
    // No local worker exists to perform a transition. Do not start a
    // transition poll and do not offer a control that cannot take effect.
    button.dataset.state = "offline";
    button.disabled = true;
    button.textContent = "Worker not running";
    button.setAttribute("aria-label", "Acquisition worker not running");
    button.title = "No local acquisition worker is running. This browser cannot change acquisition; see Diagnostics for the worker error.";
    if (note) note.hidden = actual !== "paused";
    text("acquisition-state", "Not running");
    text("device-state", "Not acquiring");
    setAcBarsPaused(actual === "paused" || actual === "pausing");
    if (selected) setChip(selected, {...lastStatus, acquisition: value});
    clearAcquisitionPoll();
    return;
  }
  button.dataset.state = actual;
  button.disabled = actual === "pausing" || actual === "resuming";
  button.textContent = actual === "paused" ? "Resume acquisition" :
    actual === "pausing" ? "Pausing…" :
    actual === "resuming" ? "Resuming…" : "Pause acquisition";
  button.setAttribute("aria-label",
    actual === "paused" ? "Resume acquisition for the selected device" :
    "Pause acquisition for the selected device");
  button.title = actual === "paused"
    ? "Resume read-only acquisition for the selected device; no inverter setting is changed. This is independent of Pause chart."
    : "Pause read-only acquisition for the selected device; no inverter setting is changed. This is independent of Pause chart.";
  if (note) note.hidden = actual !== "paused";
  text("acquisition-state", acquisitionLabel(actual));
  if (actual === "paused" || actual === "pausing") {
    text("device-state", acquisitionLabel(actual));
    setAcBarsPaused(true);
  } else if (actual === "resuming") {
    text("device-state", "Resuming…");
    setAcBarsPaused(false);
  } else if (actual === "offline") {
    text("device-state", "Offline");
    setAcBarsPaused(false);
  } else {
    setAcBarsPaused(false);
  }
  if (selected && lastStatus) setChip(selected, {...lastStatus, acquisition: value});
  if (actual === "pausing" || actual === "resuming") startAcquisitionPoll();
  else clearAcquisitionPoll();
}
async function syncAcquisitionAfterControl(deviceId) {
  if (!deviceId || deviceId !== selected) return;
  const token = generation;
  statusCache = {id: null, at: 0, value: null};
  chipStatusAt.delete(deviceId);
  try {
    const state = await acquisitionState(deviceId);
    if (!current(deviceId, token)) return;
    renderAcquisition(state);
    if (lastStatus) lastStatus = {...lastStatus, acquisition: state};
  } catch (error) {
    if (current(deviceId, token))
      text("strip-state", `Acquisition state unavailable · ${error.message}`);
  }
}

function startAcquisitionPoll() {
  if (!selected) return;
  if (lastStatus && lastStatus.worker_running === false) return;
  if (acquisitionPollTimer !== null) return;
  acquisitionPollUntil = Date.now() + 30000;
  acquisitionPollTimer = setInterval(async () => {
    if (pageHidden() || !selected ||
        (lastStatus && lastStatus.worker_running === false)) {
      clearAcquisitionPoll();
      return;
    }
    if (acquisitionPollInFlight) return;
    acquisitionPollInFlight = true;
    const controller = new AbortController();
    acquisitionPollController = controller;
    try {
      const state = await acquisitionState(selected, controller.signal);
      if (!controller.signal.aborted) renderAcquisition(state);
      if (["paused", "online", "offline"].includes(state.actual)) {
        clearAcquisitionPoll();
        return;
      }
    } catch (error) {
      if (error?.name === "AbortError") return;
      clearAcquisitionPoll();
      text("strip-state", `Acquisition state unavailable · ${error.message}`);
      return;
    } finally {
      if (acquisitionPollController === controller) {
        acquisitionPollController = null;
        acquisitionPollInFlight = false;
      }
    }
    if (Date.now() > acquisitionPollUntil) {
      clearAcquisitionPoll();
      text("strip-state",
        "Acquisition transition did not settle; see Diagnostics for the recorded state.");
      const button = document.getElementById("acquisition-toggle");
      if (button) button.disabled = false;
    }
  }, 500);
}
async function toggleAcquisition() {
  if (!selected || !acquisition) return;
  const deviceId = selected;
  const token = generation;
  const action = acquisition.actual === "paused" ? "resume" : "pause";
  const button = document.getElementById("acquisition-toggle");
  if (button) {
    button.disabled = true;
    button.dataset.state = "pending";
    button.textContent = action === "pause" ? "Requesting pause…" : "Requesting resume…";
  }
  text("strip-state", action === "pause" ? "Requesting pause…" : "Requesting resume…");
  const prior = acquisition;
  acquisitionPending = true;
  try {
    const state = await setAcquisition(deviceId, action);
    if (!current(deviceId, token)) return;
    text("strip-state", "");
    acquisitionPending = false;
    renderAcquisition(state);
    startAcquisitionPoll();
  } catch (error) {
    if (!current(deviceId, token)) return;
    acquisitionPending = false;
    text("strip-state", `Acquisition control failed · ${error.message}`);
    renderAcquisition(prior);
    const toggle = document.getElementById("acquisition-toggle");
    if (toggle) toggle.disabled = false;
  }
}
async function currentStatus(id, force = false, signal = undefined) {
  const now = Date.now();
  if (!force && statusCache.id === id && now - statusCache.at < 10000)
    return statusCache.value;
  const value = await diagnostic(id, signal);
  if (selected === id) statusCache = {id, at: Date.now(), value};
  return value;
}
function refreshChipStatus(id) {
  if (!id) return;
  const now = Date.now();
  if (now - (chipStatusAt.get(id) || 0) < 15000) return;
  chipStatusAt.set(id, now);
  diagnostic(id).then(status => setChip(id, status)).catch(() => {});
}
function abortActiveRefresh() {
  if (activeRefresh?.controller) activeRefresh.controller.abort();
  activeRefresh = null;
  refreshQueued = false;
}
async function refresh(id = selected, token = generation, options = {}) {
  if (!id || !current(id, token)) return;
  const now = Date.now();
  if (activeRefresh) {
    if (activeRefresh.id !== id || activeRefresh.token !== token) {
      abortActiveRefresh();
    } else {
      refreshQueued = true;
      return;
    }
  }
  if (!options.force && now - lastRefreshStarted < 900) {
    refreshQueued = true;
    return;
  }
  const requestId = ++refreshRequestId;
  const requestController = new AbortController();
  const active = {requestId, id, token, controller: requestController};
  activeRefresh = active;
  lastRefreshStarted = now;
  try {
    const [data, status] = await Promise.all([
      latest(id, requestController.signal, {compact: true}),
      currentStatus(id, Boolean(options.forceStatus), requestController.signal)]);
    if (!current(id, token) || requestController.signal.aborted ||
        activeRefresh?.requestId !== requestId) return;
    if ((data?.device_id && data.device_id !== id) ||
        (status?.device_id && status.device_id !== id)) return;
    if (snapshot?.cycle?.started_at && data.cycle?.started_at &&
        data.cycle.started_at < snapshot.cycle.started_at) return;
    snapshot = data;
    recordSnapshot(data, {render: !isFocusMode()});
    // Focus mode hides the measurement workspace; do not redraw hidden tables
    // or animated bars while focused. Leaving focus re-renders this same data.
    if (!isFocusMode()) {
      renderMeasurements(data, devices.get(id), status);
      renderInternal(data);
    }
    lastStatus = status;
    // A collapsed or focus-hidden chart does no drawing work; revealing
    // re-renders from the latest stored evidence.
    if (!isPanelContentHidden("quadrant")) renderQuadrant(data);
    updateSummaries({snapshot: data, status, quadrant: quadrantSummary(data)});
    const device = devices.get(id), cycle = data.cycle;
    text("device-name", device?.name || id);
    document.getElementById("device-name").title = device?.name || id;
    text("target-address", device?.address);
    text("target-address-label", device?.transport === "modbus_rtu"
      ? "Serial path" : device?.transport === "remote_rtu"
      ? "Gateway" : "Device IP");
    document.getElementById("target-address").title = device?.transport === "modbus_rtu"
      ? "Configured persistent serial device path; not proof of current physical link"
      : "Configured logger address; not proof of current physical link";
    text("transport", device?.transport?.replaceAll("_", " ").toUpperCase());
    const cycleAt = cycle?.completed_at ? Date.parse(cycle.completed_at) : null;
    const sampleAge = cycleAt != null
      ? Math.max(0, (Date.now() - cycleAt) / 1000) : status.age_seconds;
    const freshNow = sampleAge != null && sampleAge <= 10;
    const freshWithLimitations = isFreshWithLimitations(status) &&
      status.fresh !== false;
    const limitation = freshWithLimitations ? limitationSummary(status) : "";
    text("device-state", !status.worker_running ? "Not acquiring" :
      status.last_communication_failure?.request_started_at > (status.last_success_at || "")
        ? "Communication error" : freshNow ?
        (freshWithLimitations ? "Fresh with limitations" : "Online") :
        status.has_history ? "No fresh response" : "No history");
    document.getElementById("device-state").title =
      "Completed-cycle communication/freshness state (not inverter operating-state code): " +
      workerLabel(device, status) +
      (limitation ? ` · degraded limitation: ${limitation}` : "") +
      ` · ${status.last_communication_failure?.error || "no recorded failure"}`;
    if (!acquisitionPending)
      renderAcquisition(status.acquisition || {
        device_id: id,
        actual: status.worker_running ? (status.fresh ? "online" : "offline") : "paused",
        requested: status.worker_running,
      });
    if (!status.worker_running && acquisition?.actual !== "paused" &&
        acquisition?.actual !== "pausing") {
      text("acquisition-state", "Not running");
      text("device-state", "Not acquiring");
    }
    const qualityLabel = !cycle ? "No sample" :
      !data.measurements.length ? "No measurements" :
      data.measurements.some(m => m.semantic_status !== "validated" ||
        !["validated", "not_applicable"].includes(m.sign_status))
        ? "Provisional" : "Validated";
    text("quality-state", qualityLabel);
    document.getElementById("quality-state").title = cycle ?
      `Evidence semantics/qualification (not communication validity or freshness): ` +
      `${cycle.communication_outcome === "success" ? "Received" : cycle.communication_outcome}` +
      ` · ${qualityLabel.toLowerCase()} measurement semantics` : "No acquisition sample";
    document.getElementById("sample-age").title =
      "Age of the latest completed persisted cycle response; not browser stream age or acquisition request age";
    text("sample-age", sampleAge == null ? "—" : `${sampleAge.toFixed(2)} s`);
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
    text("diag-summary", acquisition?.actual === "paused" ? "Paused" :
      freshNow ? (freshWithLimitations ? "Fresh with limitations" : "Fresh") :
      status.has_history ? "Outdated" : "No data");
    text("raw-summary", `${data.blocks.reduce((n, b) =>
      n + (b.raw_word_count ?? b.raw_words?.length ?? 0), 0)} words`);
    text("footer-cycle", cycle ? `${device?.name || id} · ${
      cycle.communication_outcome === "success" ? "Received" : cycle.communication_outcome}` :
      "No acquisition history");
    updateContext(device, cycle?.cycle_id);
    refreshMeterSummary(id).catch(() => {});
    if (!historyState.paused && historyState.follow &&
        !isPanelContentHidden("history") && document.visibilityState === "visible" &&
        (acquisition?.actual !== "paused" && acquisition?.actual !== "pausing" ||
         !historyState.samples?.length))
      await refreshHistory();
  } catch (error) {
    if (error?.name === "AbortError" || requestController.signal.aborted ||
        !current(id, token) || activeRefresh?.requestId !== requestId) return;
    showError(error);
  } finally {
    if (activeRefresh?.requestId === requestId) {
      activeRefresh = null;
      if (refreshQueued) {
        refreshQueued = false;
        const wait = Math.max(0, 900 - (Date.now() - lastRefreshStarted));
        setTimeout(() => refresh(selected, generation).catch(showError), wait);
      }
    }
  }
}
async function select(id) {
  if (!devices.has(id)) return;
  selected = id;
  generation++;
  const token = generation;
  abortActiveRefresh();
  acquisitionPending = false;
  window.dispatchEvent(new CustomEvent("ari:selected-device", {detail: {deviceId: id}}));
  document.getElementById("device-select").value = id;
  for (const chip of document.querySelectorAll(".device-chips button"))
    chip.classList.toggle("active", chip.dataset.id === id);
  snapshot = null;
  lastStatus = null;
  if (!isFocusMode()) renderMeasurements(null);
  if (!isPanelContentHidden("quadrant")) renderQuadrant(null);
  updateContext(devices.get(id), null);
  resetHistory(id, [], false);
  let response;
  try { response = await catalogue(id); }
  catch (error) {
    if (!current(id, token)) return;
    if (devices.get(id)?.enabled) throw error;
    response = {definitions: []};
  }
  if (!current(id, token)) return;
  resetHistory(id, response.definitions, true);
  historyState.pollInterval = devices.get(id)?.poll_interval || 1;
  statusCache = {id: null, at: 0, value: null};
  chipStatusAt.delete(id);
  clearAcquisitionPoll();
  acquisition = null;
  renderAcquisition(null);
  await refresh(id, token, {force: true, forceStatus: true});
}
function scheduleReconnect(delay = null) {
  if (reconnectTimer !== null) return;
  if (pageHidden()) return;
  const wait = delay === null ? backoffDelayMs(reconnectAttempt, {
    baseMs: 1000, maxMs: 30000, jitter: 0.25,
  }) : delay;
  reconnectAttempt = Math.min(6, reconnectAttempt + 1);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!pageHidden()) connect();
  }, wait);
}
function connect() {
  if (reconnectTimer !== null) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (socket) socket.close();
  socket = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws/v1/measurements`);
  const connection = socket;
  text("stream-state", "Connecting");
  socket.onopen = () => {
    if (socket !== connection) return;
    reconnectAttempt = 0;
    window.dispatchEvent(new CustomEvent("ari:progress-reset"));
    text("stream-state", "Connected");
    // Per-device freshness starts from the socket open; each device must
    // receive its own measurement cycle to clear its independent watchdog.
    socketDeviceMessageAt.clear();
    const openedAt = Date.now() - SOCKET_STALL_MS - 1000;
    for (const id of devices.keys()) socketDeviceMessageAt.set(id, openedAt);
  };
  socket.onmessage = event => {
    if (socket !== connection) return;
    let payload;
    try { payload = JSON.parse(event.data); } catch { return; }
    if (payload.type === "control_progress") {
      window.dispatchEvent(new CustomEvent("ari:control-progress", {detail: payload}));
      return;
    }
    if (payload.device_id && payload.type !== "worker_error")
      socketDeviceMessageAt.set(payload.device_id, Date.now());
    // Background tabs keep socket freshness timestamps current but perform
    // no measurement/status HTTP work or DOM rendering until visible again.
    if (document.visibilityState === "hidden") return;
    window.dispatchEvent(new CustomEvent("ari:measurement-cycle", {detail: payload}));
    if (payload.device_id === selected) {
      refresh(selected, generation).catch(showError);
    } else {
      refreshChipStatus(payload.device_id);
    }
  };
  socket.onclose = () => {
    if (socket !== connection) return;
    text("stream-state", "Reconnecting");
    scheduleReconnect();
  };
  socket.onerror = () => text("stream-state", "Error");
}
function showError(error) {
  text("strip-state", `Data request failed · ${error.message}`);
  console.error(error);
}
async function init() {
  initializeThemeToggle();
  setupMeasurementPresentation();
  setupBaseline();
  setupInverterControl();
  setupEmsController();
  setupWorkspace();
  setupExternalMeasurements();
  setupSystemLog();
  setupDrawers();
  setupControlExtensions();
  setupStorage();
  setupHistory();
  setupInternal();
  setupQuadrantResize();
  // A physical command briefly pauses/drains the acquisition gate. Refresh the
  // actual backend acquisition state once after every command outcome so a
  // transient "paused" display can never outlive the command. No polling is
  // added; this is one request per completed/refused/failed command.
  window.addEventListener("ari:control-command-completed", event => {
    syncAcquisitionAfterControl(event?.detail?.deviceId);
  });
  window.addEventListener("ari:open-history", event => {
    (async () => {
      const detail = event.detail || {};
      const {deviceId, timestamp, windowSeconds} = detail;
      if (!timestamp) return;
      try {
        if (deviceId && devices.has(deviceId) && selected !== deviceId)
          await select(deviceId);
        revealPanel("history");
        const focused = await focusHistoryAt(timestamp, windowSeconds);
        if (focused) {
          document.querySelector('[data-workspace-panel="history"]')?.scrollIntoView({
            behavior: "smooth", block: "start"});
        }
      } catch (error) {
        showError(error);
      }
    })();
  });
  // SVG presentation attributes are resolved from the theme tokens at draw
  // time, so redraw charts immediately on a theme change without any fetch.
  onThemeChange(() => {
    if (!isPanelContentHidden("quadrant")) renderQuadrant(snapshot);
    if (snapshot) updateSummaries({snapshot, status: lastStatus,
      quadrant: quadrantSummary(snapshot)});
    if (historyState.deviceId) renderPlot();
  });
  onPanelExpanded("quadrant", () => {
    renderQuadrant(snapshot);
    updateSummaries({snapshot, status: lastStatus, quadrant: quadrantSummary(snapshot)});
  });
  onFocusChange(({panel}) => {
    if (panel) {
      // Hidden measurement-bar rendering is suspended without pausing devices.
      setAcWorkspaceSuppressed(true);
    } else {
      // Return to the ordinary dashboard using the latest accepted snapshot;
      // no new device request is made to restore hidden panels.
      if (snapshot) {
        renderMeasurements(snapshot, devices.get(selected), lastStatus);
        renderInternal(snapshot);
        renderBaseline();
        updateSummaries({snapshot, status: lastStatus,
          quadrant: quadrantSummary(snapshot)});
        if (!acquisitionPending && acquisition) renderAcquisition(acquisition);
      }
      setAcWorkspaceSuppressed(false);
    }
    requestAnimationFrame(() => {
      const focused = panel;
      if (!focused && snapshot && !isPanelContentHidden("quadrant")) {
        renderQuadrant(snapshot);
        updateSummaries({snapshot, status: lastStatus,
          quadrant: quadrantSummary(snapshot)});
      } else if (focused === "quadrant" && !isPanelContentHidden("quadrant")) {
        renderQuadrant(snapshot);
        updateSummaries({snapshot, status: lastStatus,
          quadrant: quadrantSummary(snapshot)});
      }
    });
  });
  const consistency = document.getElementById("ac-consistency-toggle");
  consistency.addEventListener("click", () => {
    const open = consistency.getAttribute("aria-expanded") === "true";
    consistency.setAttribute("aria-expanded", String(!open));
    document.getElementById("ac-consistency").hidden = open;
  });
  let headerVersion = null;
  let headerRevision = null;
  const renderHeaderVersion = () => {
    const node = document.getElementById("app-version");
    if (!node) return;
    if (headerVersion === null) {
      node.textContent = "v—";
      node.removeAttribute("title");
      return;
    }
    node.textContent = headerRevision
      ? `v${headerVersion} · ${headerRevision.slice(0, 7)}`
      : `v${headerVersion}`;
    if (headerRevision) node.title = headerRevision;
    else node.removeAttribute("title");
  };
  try {
    const running = await version();
    headerVersion = typeof running.version === "string" && running.version
      ? running.version : null;
  } catch (error) {
    // Never display a guessed release number; the backend is authoritative.
    headerVersion = null;
    console.error(error);
  }
  renderHeaderVersion();
  try {
    const running = await application();
    const revision = typeof running.running_revision === "string"
      ? running.running_revision.trim() : "";
    headerRevision = revision || null;
    renderHeaderVersion();
    const short = headerRevision
      ? `${headerRevision.slice(0, 12)}${running.running_dirty ? "-dirty" : ""}`
      : "unmanaged";
    text("running-revision", short);
    const node = document.getElementById("running-revision");
    if (node) node.title = headerRevision
      ? `Running deployment ${short} (${running.running_branch || "unknown branch"}); manifest ${running.deployment_id || "—"}`
      : "Running process was not started from a managed deployment snapshot";
  } catch (error) {
    headerRevision = null;
    renderHeaderVersion();
    text("running-revision", "unavailable");
    console.error(error);
  }
  for (const name of ["pq-location", "show-l1", "show-l2", "show-l3", "show-total", "pq-scale"])
    document.getElementById(name).addEventListener("change", () => {
      if (!isPanelContentHidden("quadrant")) renderQuadrant(snapshot);
      updateSummaries({snapshot, status: lastStatus,
        quadrant: quadrantSummary(snapshot)});
    });
  document.getElementById("device-select").addEventListener("change", event => select(event.target.value).catch(showError));
  document.getElementById("acquisition-toggle").addEventListener("click", toggleAcquisition);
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
  const initialDevice = result.devices.find(d => d.enabled)?.id ||
    result.devices[0]?.id;
  // The selected device's diagnostic is fetched by select()/refresh(); fetch
  // only the other chips here so startup does not duplicate /diagnostics.
  await Promise.all(result.devices
    .filter(device => device.id !== initialDevice)
    .map(async device => {
      try { setChip(device.id, await diagnostic(device.id)); }
      catch (error) { showError(error); }
    }));
  if (initialDevice) await select(initialDevice);
  connect();
  onVisibilityChange(hidden => {
    if (hidden) {
      abortActiveRefresh();
      clearAcquisitionPoll();
      return;
    }
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    reconnectAttempt = 0;
    if (acquisition &&
        ["pausing", "resuming"].includes(acquisition.actual)) {
      startAcquisitionPoll();
    }
    if (!socket || socket.readyState === WebSocket.CLOSED ||
        socket.readyState === WebSocket.CLOSING) {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      connect();
    }
    if (Date.now() - lastRegistryRefresh >= 30000)
      refreshRegistry().catch(() => {});
    if (selected) {
      abortActiveRefresh();
      refresh(selected, generation, {force: true, forceStatus: true})
        .catch(showError);
    }
  });
  window.addEventListener("online", () => {
    if (!socket || socket.readyState === WebSocket.CLOSED ||
        socket.readyState === WebSocket.CLOSING) {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      connect();
    }
  });
  refreshTimer = setInterval(() => {
    if (pageHidden()) return;
    (async () => {
      if (Date.now() - lastRegistryRefresh >= 30000) await refreshRegistry();
      // WebSocket cycle events drive live refresh. The fallback watchdog is
      // tracked independently per device so one healthy stream never hides a
      // stalled inverter, and no extra physical polling is introduced.
      const now = Date.now();
      const open = socket && socket.readyState === WebSocket.OPEN;
      if (!open || !selected) {
        if (selected)
          await refresh(selected, generation, {force: true, forceStatus: true});
        return;
      }
      if (now - (socketDeviceMessageAt.get(selected) || 0) > SOCKET_STALL_MS)
        await refresh(selected, generation, {force: true, forceStatus: true});
      for (const id of devices.keys()) {
        if (id === selected) continue;
        if (now - (socketDeviceMessageAt.get(id) || 0) > SOCKET_STALL_MS)
          refreshChipStatus(id);
      }
    })().catch(showError);
  }, 5000);
}
init().catch(showError);
