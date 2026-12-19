// Operator-controlled EMS research recording drawer. Software-only research
// lifecycle UI: no physical control, no acquisition changes, no device requests.
import {
  registry, emsStatus, emsRecordingStatus, emsRecordingSessions,
  emsRecordingStart, emsRecordingStop,
} from "./api.js";

const STRATEGIES = [
  {
    id: "observe_autonomous",
    label: "Autonomous observation",
    help: "Records normalized operating conditions and an autonomous reference observation; proposes no control target.",
  },
  {
    id: "phase_aware_research",
    label: "Phase-aware analysis",
    help: "Calculates per-phase PCC power, cancellation and imbalance indicators; descriptive analysis only unless an aggregate target is configured.",
  },
  {
    id: "zero_pcc",
    label: "Zero PCC",
    help: "Hypothetical aggregate PCC grid-import target of 0 W; evaluated through research constraints only and never sent to an inverter.",
  },
  {
    id: "charge_only",
    label: "Charge only",
    help: "Hypothetical battery-charging research target within configured research bounds; actual charging depends on inverter, grid and BMS limits and is not guaranteed.",
  },
  {
    id: "fixed_battery_power",
    label: "Fixed battery power",
    help: "Hypothetical equal battery-power bounds (Blo = Bup at the configured research value); a research hypothesis, not a guaranteed fixed physical exchange.",
  },
];
const STRATEGY_BY_ID = new Map(STRATEGIES.map(item => [item.id, item]));
const STATE_LABELS = {
  inactive: "Inactive",
  starting: "Starting",
  recording: "Recording",
  stopping: "Stopping",
  failed: "Failed",
  unavailable: "Unavailable",
};
const POLL_ACTIVE_MS = 4000;
const POLL_IDLE_MS = 30000;
const POLL_HIDDEN_MS = 60000;
const HISTORY_STALE_MS = 30000;

let initialized = false;
let currentStatus = null;
let lastStatusError = null;
let lastStatusAt = 0;
let statusInFlight = false;
let statusRequestSeq = 0;
let pollTimer = null;
let elapsedTimer = null;
let localState = null;
let actionPending = false;
let actionMessage = "";
let actionTone = "";
let drawerOpen = false;
let configLoaded = false;
let configLoading = false;
let configError = null;
let emsConfigInfo = null;
let deviceNames = new Map();
let selectedDevices = new Set();
let selectedStrategies = new Set();
let selectionInitialized = false;
let durationChoice = "3600";
let customMinutes = "60";
let sessions = [];
let sessionsError = null;
let sessionsLoadedAt = 0;
let sessionsInFlight = false;
let configStructureKey = "";

const byId = id => document.getElementById(id);
const pad2 = value => String(value).padStart(2, "0");

function parseDate(value) {
  if (!value) return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
}

function formatUtc(value) {
  const ms = parseDate(value);
  if (ms == null) return "—";
  const date = new Date(ms);
  return `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}-${pad2(date.getUTCDate())} ` +
    `${pad2(date.getUTCHours())}:${pad2(date.getUTCMinutes())}:${pad2(date.getUTCSeconds())} UTC`;
}

function setTimeNode(node, value) {
  if (!node) return;
  const ms = parseDate(value);
  if (ms == null) {
    node.textContent = "—";
    node.removeAttribute("datetime");
    node.title = "";
    return;
  }
  node.dateTime = new Date(ms).toISOString();
  node.textContent = formatUtc(value);
  node.title = `Exact UTC timestamp · local ${new Date(ms).toLocaleString()}`;
}

function formatClock(seconds) {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  let total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  return `${String(hours).padStart(2, "0")}:${pad2(minutes)}:${pad2(remainder)}`;
}

function formatDuration(seconds) {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} s`;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rem = total % 60;
  if (hours > 0) return `${hours} h ${pad2(minutes)} min`;
  return `${minutes} min ${pad2(rem)} s`;
}

function formatBytes(value) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  let bytes = Math.max(0, Number(value));
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let index = 0;
  while (bytes >= 1024 && index < units.length - 1) {
    bytes /= 1024;
    index++;
  }
  return `${bytes.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function formatSignedBytes(value) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  const amount = Number(value);
  return `${amount >= 0 ? "+" : "−"}${formatBytes(Math.abs(amount))}`;
}

function shortId(value) {
  const text = String(value || "");
  return text.length > 12 ? `${text.slice(0, 8)}…` : text;
}

function isStatusRecording(status = currentStatus) {
  return Boolean(status && (status.recording === true || status.recording_active === true ||
    status.state === "recording"));
}

function effectiveState() {
  if (localState) return localState;
  if (!currentStatus) return lastStatusError ? "unavailable" : "inactive";
  if (currentStatus.recording === true || currentStatus.state === "recording") return "recording";
  if (currentStatus.state === "stopping") return "stopping";
  if (currentStatus.state === "failed") return "failed";
  if (currentStatus.state === "disabled" || currentStatus.configured === false) return "unavailable";
  return "inactive";
}

function isLockedState(state = effectiveState()) {
  return actionPending || state === "starting" || state === "recording" ||
    state === "stopping";
}

function configuredDeviceIds() {
  if (!emsConfigInfo || emsConfigInfo.enabled === false ||
      (emsConfigInfo.mode && emsConfigInfo.mode !== "shadow")) return [];
  const active = emsConfigInfo.active_devices || {};
  return Object.keys(active).filter(id => {
    const item = active[id];
    return item && item.enabled !== false && Array.isArray(item.strategies) &&
      item.strategies.length > 0;
  });
}

function configuredStrategiesFor(deviceId) {
  const list = emsConfigInfo?.active_devices?.[deviceId]?.strategies;
  return new Set(Array.isArray(list) ? list : []);
}

function selectedDeviceList() {
  const configured = new Set(configuredDeviceIds());
  return [...selectedDevices].filter(id => configured.has(id));
}

function availableStrategySet() {
  const devices = selectedDeviceList();
  if (!devices.length) return new Set();
  return new Set(STRATEGIES.map(item => item.id).filter(strategyId =>
    devices.every(deviceId => configuredStrategiesFor(deviceId).has(strategyId))));
}

function chosenStrategyIds() {
  const available = availableStrategySet();
  return STRATEGIES.map(item => item.id).filter(strategyId =>
    selectedStrategies.has(strategyId) && available.has(strategyId));
}

function deviceDisplayName(deviceId) {
  if (deviceNames.has(deviceId)) return deviceNames.get(deviceId);
  if (deviceId === "inverter_home") return "ARI";
  if (deviceId === "inverter_lab") return "Labor";
  return String(deviceId).replaceAll("_", " ").replace(/\b\w/g, char => char.toUpperCase());
}

function recordingAvailable() {
  if (configError) return false;
  if (currentStatus && currentStatus.configured === false) return false;
  if (emsConfigInfo && emsConfigInfo.enabled === false) return false;
  if (currentStatus && currentStatus.mode && currentStatus.mode !== "shadow") return false;
  return Boolean(configLoaded && configuredDeviceIds().length);
}

function resolvedDurationSeconds() {
  if (durationChoice === "custom") {
    const minutes = Number(customMinutes);
    if (!Number.isFinite(minutes) || minutes <= 0 || minutes > 1440) return null;
    const seconds = Number((minutes * 60).toFixed(3));
    return seconds > 0 && seconds <= 86400 ? seconds : null;
  }
  const seconds = Number(durationChoice);
  return Number.isFinite(seconds) && seconds > 0 && seconds <= 86400 ? seconds : null;
}

function elapsedSeconds() {
  if (!currentStatus) return null;
  const start = parseDate(currentStatus.started_at);
  if (start == null) return null;
  const state = effectiveState();
  if (state === "inactive" || state === "failed" || state === "unavailable") {
    const end = parseDate(currentStatus.ended_at);
    return end != null && end >= start ? (end - start) / 1000 : null;
  }
  const end = parseDate(currentStatus.ended_at);
  if (end != null && !isStatusRecording(currentStatus)) {
    return Math.max(0, (end - start) / 1000);
  }
  return Math.max(0, (Date.now() - start) / 1000);
}

function remainingSeconds() {
  if (effectiveState() !== "recording" || !currentStatus) return null;
  if (!currentStatus.expires_at) return null;
  const expires = parseDate(currentStatus.expires_at);
  if (expires == null) return null;
  return Math.max(0, (expires - Date.now()) / 1000);
}

function setText(id, value) {
  const node = byId(id);
  if (node) node.textContent = value == null ? "—" : String(value);
}

function renderStrategyHelp() {
  const host = byId("rr-strategy-help-list");
  if (!host || host.childElementCount) return;
  for (const item of STRATEGIES) {
    const dt = document.createElement("dt");
    dt.textContent = item.label;
    const dd = document.createElement("dd");
    dd.textContent = item.help;
    host.append(dt, dd);
  }
}

function renderConfigStructure(force = false) {
  renderStrategyHelp();
  const devicesHost = byId("rr-devices");
  const strategiesHost = byId("rr-strategies");
  if (!devicesHost || !strategiesHost) return;
  const configuredIds = configLoaded ? configuredDeviceIds() : [];
  const key = configLoaded
    ? `ready|${configuredIds.join(",")}|${configuredIds.map(deviceDisplayName).join("|")}`
    : `pending|${configLoading ? "loading" : ""}|${configError?.message || ""}`;
  if (!force && key === configStructureKey && devicesHost.childElementCount) {
    updateConfigControls();
    return;
  }
  configStructureKey = key;
  devicesHost.replaceChildren();
  strategiesHost.replaceChildren();
  if (!configLoaded) {
    const message = document.createElement("p");
    message.className = "rr-note";
    message.textContent = configError
      ? `Recording configuration unavailable: ${configError.message || configError}`
      : "Loading configured research devices…";
    devicesHost.append(message);
    updateConfigControls();
    return;
  }
  const configured = configuredDeviceIds();
  if (!configured.length) {
    const message = document.createElement("p");
    message.className = "rr-note rr-error";
    message.textContent = "No enabled configured research devices are available.";
    devicesHost.append(message);
  }
  for (const deviceId of configured) {
    const label = document.createElement("label");
    label.className = "rr-option";
    label.title = `${deviceDisplayName(deviceId)} · configured research device ${deviceId}`;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = deviceId;
    input.dataset.rrDevice = deviceId;
    input.id = `rr-device-${deviceId.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
    const name = document.createElement("span");
    name.textContent = deviceDisplayName(deviceId);
    label.append(input, name);
    devicesHost.append(label);
  }
  for (const item of STRATEGIES) {
    const label = document.createElement("label");
    label.className = "rr-strategy";
    label.dataset.strategy = item.id;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = item.id;
    input.dataset.rrStrategy = item.id;
    input.id = `rr-strategy-${item.id}`;
    const text = document.createElement("span");
    text.textContent = item.label;
    label.append(input, text);
    label.title = item.help;
    strategiesHost.append(label);
  }
  updateConfigControls();
}

function updateConfigControls() {
  const state = effectiveState();
  const locked = isLockedState(state) || state === "unavailable";
  const configured = new Set(configuredDeviceIds());
  const available = availableStrategySet();
  for (const input of document.querySelectorAll('[data-rr-device]')) {
    const deviceId = input.dataset.rrDevice;
    input.checked = selectedDevices.has(deviceId) && configured.has(deviceId);
    input.disabled = locked || !configured.has(deviceId);
  }
  for (const input of document.querySelectorAll('[data-rr-strategy]')) {
    const strategyId = input.dataset.rrStrategy;
    const item = STRATEGY_BY_ID.get(strategyId);
    const canUse = available.has(strategyId);
    const activeLocked = state === "recording" || state === "starting" || state === "stopping";
    input.checked = selectedStrategies.has(strategyId) &&
      (canUse || activeLocked);
    input.disabled = locked || !canUse;
    const row = input.closest(".rr-strategy");
    if (row) {
      row.classList.toggle("is-unavailable", !canUse);
      row.title = canUse ? item.help :
        `${item.help} Not configured for all selected devices.`;
    }
  }
  const duration = byId("rr-duration");
  const custom = byId("rr-custom-minutes");
  const customWrap = byId("rr-custom-wrap");
  if (duration) duration.disabled = locked;
  if (custom) custom.disabled = locked;
  if (customWrap) customWrap.hidden = durationChoice !== "custom";
  const hint = byId("rr-config-hint");
  if (hint) {
    if (!configLoaded) hint.textContent = configError ? "Unavailable" : "Loading…";
    else if (!configured.size) hint.textContent = "No eligible devices";
    else hint.textContent = "Software-only · no inverter commands";
  }
}

function updateControls() {
  const state = effectiveState();
  const locked = isLockedState(state);
  updateConfigControls();
  const start = byId("rr-start");
  const stop = byId("rr-stop");
  const refresh = byId("rr-refresh");
  const hasSelection = selectedDeviceList().length > 0 && chosenStrategyIds().length > 0;
  const canStart = recordingAvailable() && hasSelection && !locked &&
    state !== "unavailable";
  if (start) {
    start.disabled = !canStart;
    start.title = !recordingAvailable()
      ? "Research recording is unavailable in the current configuration"
      : !hasSelection
        ? "Select at least one configured device and strategy"
        : locked ? "A recording transition is already in progress" :
        "Start a software-only research recording; acquisition is independent";
  }
  if (stop) {
    stop.disabled = actionPending || state !== "recording";
    stop.title = state === "recording"
      ? "Stop research recording safely; measurement acquisition and the inverter are not affected"
      : "Recording is not active";
  }
  if (refresh) refresh.disabled = actionPending;
  const startButton = byId("rr-start");
  if (startButton) startButton.dataset.state = state;
  const stopButton = byId("rr-stop");
  if (stopButton) stopButton.dataset.state = state;
}

function renderActionMessage() {
  const node = byId("rr-action-status");
  if (!node) return;
  node.textContent = actionMessage || "";
  node.dataset.tone = actionTone || "";
}

function renderState() {
  const state = effectiveState();
  const body = byId("research-recording-body");
  if (body) {
    body.classList.toggle("is-recording",
      state === "recording" || state === "stopping");
  }
  const badge = byId("rr-state");
  if (badge) {
    badge.textContent = STATE_LABELS[state] || "Failed";
    badge.dataset.state = state;
  }
  const message = byId("rr-message");
  if (message) {
    let text = "";
    let tone = "";
    if (lastStatusError) {
      text = `Recording status unavailable: ${lastStatusError.message || lastStatusError}`;
      tone = "error";
    } else if (state === "failed") {
      text = currentStatus?.last_error ||
        "Research recording failed. Check the action message and System Log.";
      tone = "error";
    } else if (state === "unavailable") {
      text = currentStatus?.configured === false
        ? "Recording unavailable: enable EMS shadow mode with a configured research database."
        : "Recording status unavailable in the current configuration.";
      tone = "error";
    } else if (state === "starting") {
      text = "Starting recording…";
      tone = "info";
    } else if (state === "stopping") {
      text = "Stopping recording safely…";
      tone = "info";
    } else if (state === "recording") {
      text = currentStatus?.expires_at
        ? `Recording active · auto-stop ${formatUtc(currentStatus.expires_at)}.`
        : "Recording active · no duration limit.";
      tone = "ok";
    } else if (currentStatus?.startup_recording_mode === "manual") {
      text = "Inactive · manual mode.";
    } else if (currentStatus) {
      text = "Inactive.";
    } else {
      text = "Loading recording status…";
    }
    message.textContent = text;
    message.dataset.tone = tone;
  }
}

function renderLive() {
  const status = currentStatus || {};
  const counts = status.counts || {};
  const state = effectiveState();
  const sessionIdNode = byId("rr-session-id");
  if (sessionIdNode) {
    sessionIdNode.textContent = status.session_id || "No active or recent session";
    sessionIdNode.title = status.session_id || "";
    sessionIdNode.dataset.active = String(state === "recording");
  }
  const meta = byId("rr-session-meta");
  if (meta) {
    const parts = [];
    if (state === "recording") parts.push("Active recording");
    else if (state === "starting") parts.push("Starting");
    else if (state === "stopping") parts.push("Stopping");
    else if (status.session_id) parts.push("Most recent session");
    if (status.selected_devices || status.devices) {
      const devices = Array.isArray(status.devices) ? status.devices : [];
      if (devices.length) parts.push(devices.map(deviceDisplayName).join(" · "));
    }
    meta.textContent = parts.join(" · ") || "No session data";
  }
  setTimeNode(byId("rr-start-time"), status.started_at);
  setTimeNode(byId("rr-end-time"), status.ended_at);
  setText("rr-elapsed", elapsedSeconds() == null ? "—" : formatClock(elapsedSeconds()));
  const remaining = byId("rr-remaining");
  if (remaining) {
    if (state === "recording") {
      const value = remainingSeconds();
      remaining.textContent = value == null ? "Not bounded" : formatClock(value);
    } else if (state === "stopping") {
      remaining.textContent = "Stopping…";
    } else {
      remaining.textContent = "—";
    }
  }
  setText("rr-frames", counts.frames != null ? String(counts.frames) : "0");
  setText("rr-decisions", counts.decisions != null ? String(counts.decisions) : "0");
  setText("rr-simulations", counts.simulations != null ? String(counts.simulations) : "0");
  const storage = status.storage || {};
  const footprint = storage.recording_current_footprint_bytes ?? storage.database_total_bytes;
  const footprintNode = byId("rr-footprint");
  if (footprintNode) {
    footprintNode.textContent = formatBytes(footprint);
    footprintNode.title = footprint == null ? "No EMS database footprint available" :
      `Total EMS database filesystem footprint (main + WAL + SHM): ${footprint} bytes`;
  }
  const delta = storage.recording_storage_delta_bytes;
  const deltaNode = byId("rr-delta");
  if (deltaNode) {
    deltaNode.textContent = formatSignedBytes(delta);
    deltaNode.title = delta == null
      ? "No stored footprint change is available for the current session"
      : `Database footprint change since recording-start baseline: ${delta} bytes (includes SQLite WAL/checkpoint/page reuse; not exact session payload size)`;
  }
  const filesystem = storage.filesystem || {};
  const filesystemNode = byId("rr-filesystem");
  if (filesystemNode) {
    const available = filesystem.available_bytes;
    const total = filesystem.total_bytes;
    filesystemNode.textContent = available == null
      ? "—"
      : `${formatBytes(available)} free` + (total == null ? "" : ` of ${formatBytes(total)}`);
    filesystemNode.title = available == null
      ? "Filesystem capacity unavailable for the EMS database location"
      : `Filesystem containing the EMS research database: ${available} bytes available of ${total} bytes ` +
        `(${filesystem.level || "unknown"}; ${filesystem.basis || "filesystem capacity"})`;
  }
  const liveTitle = byId("rr-live-caption");
  if (liveTitle) {
    liveTitle.textContent = state === "recording"
      ? "Current recording session"
      : status.session_id ? "Most recent session" : "No recording session yet";
  }
}

function renderHeader() {
  const state = effectiveState();
  const active = state === "recording";
  const indicator = byId("research-recording-indicator");
  if (indicator) {
    indicator.hidden = !active;
    indicator.dataset.state = state;
    if (active) {
      const elapsed = elapsedSeconds();
      const text = elapsed == null ? "00:00:00" : formatClock(elapsed);
      setText("research-recording-elapsed", text);
      indicator.title = `Research recording active · elapsed ${text}. Open Research recording details; acquisition is independent.`;
      indicator.setAttribute("aria-label",
        `Research recording active, elapsed ${text}. Open Research recording details`);
    }
  }
  const summary = byId("research-recording-summary");
  if (summary) summary.textContent = STATE_LABELS[state] || "Inactive";
}

function renderAll() {
  renderState();
  renderLive();
  renderHeader();
  updateControls();
  renderActionMessage();
  ensureElapsedTimer();
}

function applyActiveSelectionFromStatus(status) {
  if (!status) return;
  const configured = configuredDeviceIds();
  const activeDevices = Array.isArray(status.devices) ? status.devices : [];
  if (activeDevices.length) {
    const filtered = configured.length
      ? activeDevices.filter(id => configured.includes(id))
      : activeDevices;
    selectedDevices = new Set(filtered.length ? filtered : activeDevices);
    selectionInitialized = true;
  }
  const activeStrategies = new Set();
  for (const list of Object.values(status.strategies || {})) {
    if (Array.isArray(list)) list.forEach(item => activeStrategies.add(item));
  }
  if (activeStrategies.size) {
    selectedStrategies = activeStrategies;
    selectionInitialized = true;
  }
}

function applyStatus(status) {
  currentStatus = status;
  lastStatusError = null;
  lastStatusAt = Date.now();
  if (isStatusRecording(status) || status.state === "stopping") {
    applyActiveSelectionFromStatus(status);
  } else if (configLoaded && !selectionInitialized) {
    initializeDefaultSelection();
  }
  updateConfigControls();
  renderAll();
}

function initializeDefaultSelection() {
  const configured = configuredDeviceIds();
  selectedDevices = new Set(configured);
  selectionInitialized = true;
  selectedStrategies = new Set(availableStrategySet());
}

async function refreshStatus({force = false} = {}) {
  if (statusInFlight) return currentStatus;
  if (!force && lastStatusAt && Date.now() - lastStatusAt < 1500) {
    return currentStatus;
  }
  statusInFlight = true;
  const sequence = ++statusRequestSeq;
  try {
    const value = await emsRecordingStatus();
    if (sequence !== statusRequestSeq) return currentStatus;
    applyStatus(value);
    return value;
  } catch (error) {
    if (sequence === statusRequestSeq) {
      lastStatusError = error;
      renderAll();
      if (drawerOpen) renderSessions();
    }
    throw error;
  } finally {
    statusInFlight = false;
  }
}

async function loadConfig(force = false) {
  if (configLoading) return;
  if (configLoaded && !force && !configError) return;
  configLoading = true;
  try {
    const [statusResult, registryResult] = await Promise.allSettled([
      emsStatus(), registry(),
    ]);
    if (statusResult.status !== "fulfilled") throw statusResult.reason;
    emsConfigInfo = statusResult.value;
    if (registryResult.status === "fulfilled") {
      deviceNames = new Map((registryResult.value.devices || [])
        .map(device => [device.id, device.name]));
    }
    configError = null;
    configLoaded = true;
    const configured = configuredDeviceIds();
    if (isStatusRecording(currentStatus)) {
      applyActiveSelectionFromStatus(currentStatus);
    }
    if (!selectionInitialized) {
      initializeDefaultSelection();
    } else {
      selectedDevices = new Set([...selectedDevices].filter(id => configured.includes(id)));
      if (!selectedDevices.size && configured.length) {
        selectedDevices = new Set(configured);
      }
      const available = availableStrategySet();
      selectedStrategies = new Set([...selectedStrategies].filter(id => available.has(id)));
      if (!selectedStrategies.size && available.size) {
        selectedStrategies = new Set(available);
      }
    }
    renderConfigStructure(true);
    renderAll();
  } catch (error) {
    configError = error;
    configLoaded = false;
    renderConfigStructure();
    renderState();
    updateControls();
  } finally {
    configLoading = false;
  }
}

function ensureElapsedTimer() {
  const needed = drawerOpen || effectiveState() === "recording";
  if (needed && elapsedTimer === null) {
    elapsedTimer = setInterval(() => {
      renderHeader();
      if (drawerOpen) renderLive();
    }, 1000);
  } else if (!needed && elapsedTimer !== null) {
    clearInterval(elapsedTimer);
    elapsedTimer = null;
  }
}

function desiredPollDelay() {
  if (document.visibilityState === "hidden" && !isStatusRecording(currentStatus)) {
    return POLL_HIDDEN_MS;
  }
  if (drawerOpen || isStatusRecording(currentStatus) || localState) return POLL_ACTIVE_MS;
  return POLL_IDLE_MS;
}

function schedulePoll() {
  if (pollTimer !== null) clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    try { await refreshStatus(); } catch { /* renderAll shows the unavailable state */ }
    schedulePoll();
  }, desiredPollDelay());
}

function setActionMessage(message, tone = "") {
  actionMessage = message || "";
  actionTone = tone;
  renderActionMessage();
}

function selectedDurationLabel(seconds) {
  if (seconds == null) return "invalid duration";
  if (seconds % 3600 === 0) return `${seconds / 3600} h`;
  if (seconds % 60 === 0) return `${seconds / 60} min`;
  return `${seconds} s`;
}

function afterDeviceSelectionChange() {
  const available = availableStrategySet();
  for (const strategyId of [...selectedStrategies]) {
    if (!available.has(strategyId)) selectedStrategies.delete(strategyId);
  }
  if (!selectedStrategies.size && available.size) {
    selectedStrategies = new Set(available);
  }
  updateConfigControls();
  updateControls();
  renderActionMessage();
}

async function startRecording() {
  if (actionPending) return;
  if (effectiveState() !== "inactive" && effectiveState() !== "failed") return;
  if (!recordingAvailable()) {
    setActionMessage("Recording is unavailable in the current configuration.", "error");
    return;
  }
  const devices = selectedDeviceList();
  if (!devices.length) {
    setActionMessage("Select at least one configured research device.", "error");
    return;
  }
  const strategyIds = chosenStrategyIds();
  if (!strategyIds.length) {
    setActionMessage("Select at least one configured research strategy.", "error");
    return;
  }
  const duration = resolvedDurationSeconds();
  if (duration == null) {
    setActionMessage("Enter a custom duration greater than 0 and at most 1440 minutes (24 hours).", "error");
    return;
  }
  const strategies = {};
  for (const deviceId of devices) strategies[deviceId] = [...strategyIds];
  actionPending = true;
  localState = "starting";
  setActionMessage(`Starting research recording for ${devices.map(deviceDisplayName).join(" and ")} (${selectedDurationLabel(duration)})…`, "info");
  renderAll();
  try {
    const result = await emsRecordingStart({
      devices, strategies, duration_s: duration,
    });
    localState = null;
    actionPending = false;
    currentStatus = result;
    lastStatusError = null;
    lastStatusAt = Date.now();
    updateConfigControls();
    renderAll();
    setActionMessage(`Recording started · session ${shortId(result.session_id)}. Measurement acquisition was not changed.`, "ok");
    schedulePoll();
    if (drawerOpen && byId("rr-history")?.open) loadSessions({force: true});
  } catch (error) {
    localState = null;
    actionPending = false;
    setActionMessage(`Start failed: ${error.message || error}`, "error");
    renderAll();
    try { await refreshStatus({force: true}); } catch { /* status error already rendered */ }
    schedulePoll();
  }
}

async function stopRecording() {
  if (actionPending) return;
  if (effectiveState() !== "recording") return;
  actionPending = true;
  localState = "stopping";
  setActionMessage("Stopping research recording safely… Measurement acquisition and the inverter are not affected.", "info");
  renderAll();
  try {
    const result = await emsRecordingStop();
    localState = null;
    actionPending = false;
    currentStatus = result;
    lastStatusError = null;
    lastStatusAt = Date.now();
    updateConfigControls();
    renderAll();
    setActionMessage(`Recording stopped · session ${shortId(result.session_id)} finalized. Measurement acquisition was not affected.`, "ok");
    if (drawerOpen && byId("rr-history")?.open) loadSessions({force: true});
    schedulePoll();
  } catch (error) {
    localState = null;
    actionPending = false;
    setActionMessage(`Stop failed: ${error.message || error}`, "error");
    renderAll();
    try { await refreshStatus({force: true}); } catch { /* status error already rendered */ }
    schedulePoll();
  }
}

function sessionDuration(session) {
  const start = parseDate(session?.started_at);
  const end = parseDate(session?.ended_at);
  if (start == null || end == null || end < start) return null;
  return (end - start) / 1000;
}

function makeSessionRow(label, valueNode) {
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  dd.append(valueNode);
  return [dt, dd];
}

function renderSessions() {
  const host = byId("rr-history-body");
  const summary = byId("rr-history-summary");
  if (!host) return;
  host.replaceChildren();
  if (summary) {
    if (sessionsInFlight) summary.textContent = "loading…";
    else if (sessionsError) summary.textContent = "unavailable";
    else if (sessionsLoadedAt) summary.textContent = `${sessions.length} stored`;
    else summary.textContent = "collapsed";
  }
  if (sessionsError) {
    const message = document.createElement("p");
    message.className = "rr-note rr-error";
    message.textContent = `Session history unavailable: ${sessionsError.message || sessionsError}`;
    host.append(message);
    return;
  }
  if (!sessionsLoadedAt && !sessionsInFlight) {
    const note = document.createElement("p");
    note.className = "rr-note";
    note.textContent = "Open this section to load stored research sessions.";
    host.append(note);
    return;
  }
  if (sessionsInFlight && !sessions.length) {
    const note = document.createElement("p");
    note.className = "rr-note";
    note.textContent = "Loading previous research sessions…";
    host.append(note);
    return;
  }
  if (!sessions.length) {
    const note = document.createElement("p");
    note.className = "rr-note";
    note.textContent = "No recording or replay sessions are stored yet.";
    host.append(note);
    return;
  }
  for (const session of sessions) {
    const article = document.createElement("article");
    article.className = "rr-session";
    article.dataset.sessionId = session.session_id || "";
    article.dataset.status = session.status || "";
    const head = document.createElement("header");
    const title = document.createElement("strong");
    title.textContent = `${session.kind || "research"} · ${session.status || "unknown"}`;
    const id = document.createElement("code");
    id.className = "rr-session-id";
    id.textContent = session.session_id || "—";
    id.title = session.session_id || "";
    head.append(title, id);
    const dl = document.createElement("dl");
    dl.className = "rr-session-stats";
    const start = document.createElement("time");
    setTimeNode(start, session.started_at);
    const end = document.createElement("time");
    setTimeNode(end, session.ended_at);
    const devices = document.createElement("span");
    devices.textContent = (session.devices || [])
      .map(item => item.device_name || deviceDisplayName(item.device_id))
      .filter(Boolean).join(" · ") || "—";
    const duration = document.createElement("span");
    const durationSeconds = sessionDuration(session);
    duration.textContent = durationSeconds == null ? "—" : formatDuration(durationSeconds);
    if (durationSeconds != null) duration.title = `${durationSeconds.toFixed(1)} s`;
    const counts = document.createElement("span");
    counts.textContent = `${session.frame_count ?? 0} frames · ` +
      `${session.decision_count ?? 0} decisions · ${session.simulation_count ?? 0} simulations`;
    const status = document.createElement("span");
    status.textContent = session.status || "—";
    if (session.summary?.stopped_reason) {
      status.textContent += ` · ${session.summary.stopped_reason}`;
    }
    dl.append(
      ...makeSessionRow("Start (UTC)", start),
      ...makeSessionRow("End (UTC)", end),
      ...makeSessionRow("Duration", duration),
      ...makeSessionRow("Devices", devices),
      ...makeSessionRow("Status", status),
      ...makeSessionRow("Counts", counts),
    );
    article.append(head, dl);
    host.append(article);
  }
}

async function loadSessions({force = false} = {}) {
  if (sessionsInFlight) return;
  if (!force && sessionsLoadedAt && Date.now() - sessionsLoadedAt < HISTORY_STALE_MS) {
    renderSessions();
    return;
  }
  sessionsInFlight = true;
  renderSessions();
  try {
    const payload = await emsRecordingSessions(25);
    sessions = Array.isArray(payload.sessions) ? payload.sessions : [];
    sessionsLoadedAt = Date.now();
    sessionsError = null;
  } catch (error) {
    sessionsError = error;
  } finally {
    sessionsInFlight = false;
    renderSessions();
  }
}

async function refreshAll({force = true, configForce = false} = {}) {
  const tasks = [refreshStatus({force}), loadConfig(configForce)];
  if (byId("rr-history")?.open) tasks.push(loadSessions({force}));
  await Promise.allSettled(tasks);
  if (drawerOpen) renderSessions();
}

function enterDrawer() {
  const drawer = byId("research-recording-panel");
  const open = Boolean(drawer && !drawer.hidden);
  if (open === drawerOpen) return;
  drawerOpen = open;
  if (drawerOpen) {
    renderConfigStructure();
    renderAll();
    renderSessions();
    refreshAll({force: true, configForce: false});
    ensureElapsedTimer();
    schedulePoll();
  } else {
    ensureElapsedTimer();
    schedulePoll();
  }
}

export async function loadResearchRecordingDrawer() {
  const drawer = byId("research-recording-panel");
  if (!drawer || drawer.hidden) return;
  drawerOpen = true;
  renderConfigStructure();
  renderAll();
  renderSessions();
  await refreshAll({force: true, configForce: false});
  ensureElapsedTimer();
  schedulePoll();
}

export function setupResearchRecording() {
  if (initialized) return;
  initialized = true;
  renderStrategyHelp();
  const devicesHost = byId("rr-devices");
  const strategiesHost = byId("rr-strategies");
  devicesHost?.addEventListener("change", event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.dataset.rrDevice == null) return;
    if (isLockedState()) {
      input.checked = selectedDevices.has(input.dataset.rrDevice);
      return;
    }
    if (input.checked) selectedDevices.add(input.dataset.rrDevice);
    else selectedDevices.delete(input.dataset.rrDevice);
    afterDeviceSelectionChange();
  });
  strategiesHost?.addEventListener("change", event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.dataset.rrStrategy == null) return;
    if (isLockedState()) {
      input.checked = selectedStrategies.has(input.dataset.rrStrategy);
      return;
    }
    if (input.checked) selectedStrategies.add(input.dataset.rrStrategy);
    else selectedStrategies.delete(input.dataset.rrStrategy);
    updateConfigControls();
    updateControls();
  });
  const duration = byId("rr-duration");
  duration?.addEventListener("change", () => {
    durationChoice = duration.value;
    updateConfigControls();
    setActionMessage("", "");
  });
  const custom = byId("rr-custom-minutes");
  custom?.addEventListener("input", () => {
    customMinutes = custom.value;
    setActionMessage("", "");
  });
  byId("rr-start")?.addEventListener("click", () => { startRecording(); });
  byId("rr-stop")?.addEventListener("click", () => { stopRecording(); });
  byId("rr-refresh")?.addEventListener("click", async () => {
    if (actionPending) return;
    setActionMessage("Refreshing recording status…", "info");
    await refreshAll({force: true, configForce: true});
    setActionMessage("Recording status refreshed.", "ok");
  });
  const history = byId("rr-history");
  history?.addEventListener("toggle", () => {
    if (history.open) loadSessions({force: false});
  });
  const drawer = byId("research-recording-panel");
  if (drawer) {
    new MutationObserver(() => enterDrawer()).observe(drawer, {
      attributes: true, attributeFilter: ["hidden"],
    });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      refreshStatus().catch(() => {});
      schedulePoll();
    } else {
      schedulePoll();
    }
  });
  window.addEventListener("online", () => {
    refreshStatus({force: true}).catch(() => {});
    schedulePoll();
  });
  renderConfigStructure();
  renderAll();
  refreshStatus().catch(() => {});
  schedulePoll();
}
