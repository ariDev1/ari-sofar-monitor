// Persistent real-time System Log docked console. Read-only: opening,
// filtering, pausing, clearing the visible rows or exporting never sends a
// physical inverter request and never deletes stored evidence.
import {systemLog, systemLogExport, systemLogHealth, storageOverview, registry} from "./api.js";
import {isFocusMode, onFocusChange} from "./workspace.js";
import {backoffDelayMs} from "./refresh-scheduler.js";

const STORAGE_KEY = "ari-sofar.system-log.v1";
const PAGE_SIZE = 250;
const MAX_EVENTS = 5000;
const MAX_DOM_ROWS = 2500;
const DEFAULT_SEVERITIES = ["INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"];
const ALL_SEVERITIES = ["DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"];
const CATEGORY_LABELS = {
  system: "System",
  communication: "Communication",
  inverter: "Inverter",
  control: "Control",
  battery_bms: "Battery / BMS",
  meter_pcc: "Meter / PCC",
  faults_protection: "Faults & protection",
  acquisition: "Acquisition",
  gateway_transport: "Gateway / transport",
  storage: "Storage",
};
const SOURCE_OPTIONS = [
  "Application", "System", "Acquisition", "Storage", "Retention", "Control",
  "Operator", "Inverter", "BMS", "Meter", "Gateway", "RS485", "Solarman",
  "Identity", "Transport", "Modbus", "Communication", "Omarchy local acquisition",
  "EMS controller", "PCU acquisition", "PCU commissioning", "Serial",
  "Snapshot", "SSH tunnel", "Viewer",
];

const state = {
  initialized: false,
  open: false,
  collapsed: false,
  full: false,
  height: 330,
  device: "all",
  severities: new Set(DEFAULT_SEVERITIES),
  category: "",
  source: "",
  search: "",
  start: "",
  end: "",
  follow: true,
  paused: false,
  events: new Map(),
  selectedId: null,
  selected: new Set(),
  rowsByEvent: new Map(),
  pending: 0,
  newest: null,
  oldest: null,
  hasOlder: false,
  socket: null,
  reconnectTimer: null,
  reconnectAttempt: 0,
  connected: false,
  loadSequence: 0,
  controller: null,
  renderFrame: null,
  renderMode: "bottom",
  loadingOlder: false,
  catchUpInFlight: false,
  devicesLoaded: false,
  deviceNames: new Map(),
  health: null,
  sourceStatus: [],
  historyGaps: [],
  filterTimer: null,
  healthTimer: null,
  storageTimer: null,
  rowsDirty: false,
  reconnectPending: false,
  searchTimer: null,
  statusMessage: "",
  statusTone: "",
  lastRenderedEvents: [],
};

const el = id => document.getElementById(id);
const panel = () => el("system-log-panel");
const scrollHost = () => el("system-log-scroll");
const rowsHost = () => el("system-log-rows");

function pad(value, width = 2) { return String(value).padStart(width, "0"); }
function localTimeParts(value) {
  if (!value) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  const year = date.getFullYear();
  const month = pad(date.getMonth() + 1);
  const day = pad(date.getDate());
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
  const offsetMinutes = -date.getTimezoneOffset();
  const sign = offsetMinutes >= 0 ? "+" : "-";
  const abs = Math.abs(offsetMinutes);
  const zone = `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
  return {date: `${year}-${month}-${day}`, time, full: `${year}-${month}-${day} ${time}`, zone,
          localDateKey: `${year}-${month}-${day}`};
}
function localTimeText(value) {
  if (!value) return "—";
  const parsed = localTimeParts(value);
  return parsed ? `${parsed.full} ${parsed.zone}` : String(value);
}
function utcText(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString() : String(value);
}
function parseLocalInput(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/.exec(String(value || ""));
  if (!match) return null;
  const [, year, month, day, hour, minute, second = "0", millis = "0"] = match;
  const ms = Number(millis.padEnd(3, "0"));
  const date = new Date(Number(year), Number(month) - 1, Number(day),
    Number(hour), Number(minute), Number(second), ms);
  if (date.getFullYear() !== Number(year) ||
      date.getMonth() !== Number(month) - 1 ||
      date.getDate() !== Number(day) ||
      date.getHours() !== Number(hour) ||
      date.getMinutes() !== Number(minute) ||
      date.getSeconds() !== Number(second) ||
      date.getMilliseconds() !== ms) return null;
  return date;
}
function formatLocalInput(value) {
  if (!value) return "";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
}
function formatJson(value) {
  if (value === undefined) return "—";
  try { return JSON.stringify(value, null, 2); }
  catch (error) { return String(value); }
}
function compact(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try { return JSON.stringify(value); }
  catch (error) { return String(value); }
}

function readPreferences() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.version !== 1) return;
    if (typeof parsed.open === "boolean") state.open = parsed.open;
    if (typeof parsed.collapsed === "boolean") state.collapsed = parsed.collapsed;
    if (typeof parsed.height === "number" && Number.isFinite(parsed.height))
      state.height = Math.max(140, Math.min(parsed.height, 1200));
    if (typeof parsed.follow === "boolean") state.follow = parsed.follow;
    if (typeof parsed.device === "string") state.device = parsed.device;
    if (typeof parsed.category === "string") state.category = parsed.category;
    if (typeof parsed.source === "string") state.source = parsed.source;
    if (Array.isArray(parsed.severities)) {
      const values = parsed.severities.filter(item => ALL_SEVERITIES.includes(item));
      if (values.length) state.severities = new Set(values);
    }
  } catch (error) {
    // Missing/corrupt/browser-private storage uses safe defaults.
  }
}
function savePreferences() {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
      version: 1,
      open: state.open,
      collapsed: state.collapsed,
      height: Math.round(state.height),
      follow: state.follow,
      device: state.device,
      category: state.category,
      source: state.source,
      severities: [...state.severities],
    }));
  } catch (error) {
    // Storage unavailable: UI preferences remain session-local.
  }
}

function setStatus(message, tone = "") {
  state.statusMessage = message || "";
  state.statusTone = tone;
  const node = el("system-log-status");
  if (node) {
    node.textContent = state.statusMessage;
    node.dataset.tone = tone;
  }
  updateSummary();
}
function updateSummary() {
  const summary = el("system-log-summary");
  if (!summary) return;
  const count = state.events.size;
  const live = state.connected ? "LIVE" : "reconnecting";
  const paused = state.paused ? "paused" : "";
  summary.textContent = `${count} event${count === 1 ? "" : "s"} · ${live}${paused ? ` · ${paused}` : ""}`;
  const pending = el("system-log-pending");
  if (pending) {
    pending.hidden = state.pending <= 0;
    pending.textContent = state.pending > 0 ? `${state.pending} new event${state.pending === 1 ? "" : "s"}` : "";
  }
}
function updateSeveritySummary() {
  const summary = el("system-log-severity-summary");
  if (!summary) return;
  const selected = ALL_SEVERITIES.filter(name => state.severities.has(name));
  if (!selected.length) summary.textContent = "Levels: none";
  else if (selected.length === ALL_SEVERITIES.length) summary.textContent = "Levels: all";
  else if (selected.join(",") === DEFAULT_SEVERITIES.join(",")) summary.textContent = "Levels: INFO+";
  else summary.textContent = `Levels: ${selected.join(", ")}`;
  const filter = el("system-log-severity-filter");
  if (filter) filter.classList.toggle("has-debug", state.severities.has("DEBUG"));
}

function ensureDeviceOptions(devices) {
  const select = el("system-log-device");
  if (!select) return;
  const list = devices || [];
  for (const device of list) {
    if (!device?.id) continue;
    state.deviceNames.set(device.id, device.name || device.id);
  }
  const existing = new Set([...select.options].map(option => option.value));
  for (const device of list) {
    if (!device?.id || existing.has(device.id)) continue;
    const option = document.createElement("option");
    option.value = device.id;
    option.textContent = device.name || device.id;
    const systemOption = select.querySelector('option[value="system"]');
    if (systemOption) select.insertBefore(option, systemOption);
    else select.append(option);
  }
  if (state.device && ![...select.options].some(option => option.value === state.device))
    state.device = "all";
  select.value = state.device;
}
async function loadRegistryDevices() {
  if (state.devicesLoaded) return;
  try {
    const result = await registry();
    ensureDeviceOptions(result.devices || []);
    state.devicesLoaded = true;
  } catch (error) {
    // Device options from System Log payload remain usable.
  }
}

function populateFacetSelects(payload) {
  ensureDeviceOptions(payload.devices || []);
  const categorySelect = el("system-log-category");
  if (categorySelect) {
    const labels = payload.facets?.category_labels || CATEGORY_LABELS;
    const current = state.category;
    categorySelect.replaceChildren();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "All categories";
    categorySelect.append(all);
    const keys = Object.keys(labels);
    for (const key of keys) {
      const option = document.createElement("option");
      option.value = key;
      option.textContent = labels[key] || key;
      categorySelect.append(option);
    }
    categorySelect.value = keys.includes(current) ? current : "";
    state.category = categorySelect.value;
  }
  const sourceSelect = el("system-log-source");
  if (sourceSelect) {
    const current = state.source;
    const seen = new Set();
    sourceSelect.replaceChildren();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "All sources";
    sourceSelect.append(all);
    for (const source of [...SOURCE_OPTIONS, ...Object.keys(payload.facets?.counts?.by_source || {})]) {
      if (!source || seen.has(source)) continue;
      seen.add(source);
      const option = document.createElement("option");
      option.value = source;
      option.textContent = source;
      sourceSelect.append(option);
    }
    sourceSelect.value = seen.has(current) ? current : "";
    state.source = sourceSelect.value;
  }
}

function buildParams(options = {}) {
  const params = {
    page: "1",
    page_size: String(PAGE_SIZE),
    order: options.order || "desc",
  };
  if (state.device && state.device !== "all") params.device = state.device;
  if (state.severities.size) params.severity = ALL_SEVERITIES
    .filter(name => state.severities.has(name)).join(",");
  if (state.category) params.category = state.category;
  if (state.source) params.source = state.source;
  if (state.search.trim()) params.search = state.search.trim();
  if (state.start) {
    const start = parseLocalInput(state.start);
    if (!start) throw new Error("From time is not a valid local date/time");
    params.start = start.toISOString();
  }
  if (state.end) {
    const end = parseLocalInput(state.end);
    if (!end) throw new Error("To time is not a valid local date/time");
    params.end = end.toISOString();
  }
  if (params.start && params.end && Date.parse(params.start) > Date.parse(params.end))
    throw new Error("From time must not be later than To time");
  if (options.before) {
    params.before = options.before;
    if (options.beforeEventId) params.before_event_id = options.beforeEventId;
  }
  if (options.after) {
    params.after = options.after;
    if (options.afterEventId) params.after_event_id = options.afterEventId;
  }
  if (options.format) params.format = options.format;
  return params;
}

function sortEvents(events) {
  return events.sort((left, right) => {
    const a = Date.parse(left.timestamp_utc || "") || 0;
    const b = Date.parse(right.timestamp_utc || "") || 0;
    if (a !== b) return a - b;
    return String(left.event_id || "").localeCompare(String(right.event_id || ""));
  });
}

function matchesCurrentFilters(event) {
  if (state.device && state.device !== "all") {
    if (state.device === "system") {
      if (event.device_id) return false;
    } else if (event.device_id !== state.device) return false;
  }
  if (!state.severities.has(event.severity)) return false;
  if (state.category && event.category !== state.category) return false;
  if (state.source && String(event.source || "").toLowerCase() !== state.source.toLowerCase())
    return false;
  if (state.search.trim()) {
    const term = state.search.trim().toLowerCase();
    const haystack = [
      event.message, event.event_type, event.source, event.category,
      event.category_label, event.device_name, event.device_id,
      event.verification_status, event.register_hex,
    ].filter(Boolean).join(" ").toLowerCase();
    if (!haystack.includes(term)) return false;
  }
  if (state.start) {
    const start = parseLocalInput(state.start);
    const ts = Date.parse(event.timestamp_utc || "");
    if (start && Number.isFinite(ts) && ts < start.getTime()) return false;
  }
  if (state.end) {
    const end = parseLocalInput(state.end);
    const ts = Date.parse(event.timestamp_utc || "");
    if (end && Number.isFinite(ts) && ts > end.getTime()) return false;
  }
  return true;
}

function rememberEvent(event) {
  if (!event?.event_id) return false;
  const existing = state.events.get(event.event_id);
  if (existing) {
    const updated = {...existing, ...event};
    const changed = updated.occurrence_count !== existing.occurrence_count ||
      updated.message !== existing.message ||
      updated.last_occurrence_utc !== existing.last_occurrence_utc;
    state.events.set(event.event_id, updated);
    if (updated.timestamp_utc < (state.oldest?.timestamp_utc || "~"))
      state.oldest = updated;
    if (updated.timestamp_utc > (state.newest?.timestamp_utc || ""))
      state.newest = updated;
    return changed;
  }
  state.events.set(event.event_id, event);
  if (!state.newest || event.timestamp_utc > state.newest.timestamp_utc ||
      (event.timestamp_utc === state.newest.timestamp_utc &&
       event.event_id > state.newest.event_id)) state.newest = event;
  if (!state.oldest || event.timestamp_utc < state.oldest.timestamp_utc ||
      (event.timestamp_utc === state.oldest.timestamp_utc &&
       event.event_id < state.oldest.event_id)) state.oldest = event;
  while (state.events.size > MAX_EVENTS) {
    const [oldestId, oldestEvent] = state.events.entries().next().value;
    state.events.delete(oldestId);
    state.selected.delete(oldestId);
    if (state.selectedId === oldestId) state.selectedId = null;
    if (state.oldest?.event_id === oldestId) state.oldest = null;
    if (oldestEvent) break;
  }
  return true;
}

function updateCursorFromEvents() {
  let newest = null;
  let oldest = null;
  for (const event of state.events.values()) {
    if (!newest || event.timestamp_utc > newest.timestamp_utc ||
        (event.timestamp_utc === newest.timestamp_utc &&
         event.event_id > newest.event_id)) newest = event;
    if (!oldest || event.timestamp_utc < oldest.timestamp_utc ||
        (event.timestamp_utc === oldest.timestamp_utc &&
         event.event_id < oldest.event_id)) oldest = event;
  }
  state.newest = newest;
  state.oldest = oldest;
}

function isNearBottom() {
  const host = scrollHost();
  if (!host) return true;
  return host.scrollHeight - host.scrollTop - host.clientHeight <= 36;
}
function scrollToBottom() {
  const host = scrollHost();
  if (!host) return;
  host.scrollTop = host.scrollHeight;
}

function badge(text, className) {
  const span = document.createElement("span");
  span.className = `syslog-level ${className || ""}`.trim();
  span.textContent = text;
  return span;
}

function eventDevice(event) {
  return event.device_name || event.device_id || "System";
}

function rowForEvent(event) {
  const tr = document.createElement("tr");
  tr.className = "syslog-row";
  tr.dataset.eventId = event.event_id;
  tr.dataset.severity = event.severity;
  tr.dataset.category = event.category;
  tr.dataset.deviceId = event.device_id || "";
  tr.tabIndex = 0;
  if (state.selectedId === event.event_id || state.selected.has(event.event_id))
    tr.classList.add("is-selected");
  const time = localTimeParts(event.timestamp_utc);
  const timeCell = document.createElement("td");
  timeCell.className = "syslog-col-time";
  const timeNode = document.createElement("time");
  timeNode.dateTime = utcText(event.timestamp_utc);
  timeNode.title = `UTC ${utcText(event.timestamp_utc)}`;
  timeNode.textContent = time ? time.time : "—";
  timeCell.append(timeNode);
  const levelCell = document.createElement("td");
  levelCell.className = "syslog-col-level";
  levelCell.append(badge(event.severity || "INFO", `severity-${String(event.severity || "INFO").toLowerCase()}`));
  const deviceCell = document.createElement("td");
  deviceCell.className = "syslog-col-device";
  deviceCell.textContent = eventDevice(event);
  const sourceCell = document.createElement("td");
  sourceCell.className = "syslog-col-source";
  sourceCell.textContent = event.source || "—";
  const messageCell = document.createElement("td");
  messageCell.className = "syslog-message";
  if (Number(event.occurrence_count) > 1) {
    const count = document.createElement("span");
    count.className = "syslog-count";
    count.textContent = `×${event.occurrence_count}`;
    messageCell.append(count);
  }
  const text = document.createElement("span");
  text.textContent = consoleText(event);
  messageCell.append(text);
  const registerHint = event.register_hex ? ` · ${event.register_hex}` : "";
  messageCell.title = `${event.message || ""}${registerHint}`;
  tr.append(timeCell, levelCell, deviceCell, sourceCell, messageCell);
  tr.addEventListener("click", clickEvent => {
    if (clickEvent.ctrlKey || clickEvent.metaKey) {
      if (state.selectedId && state.selectedId !== event.event_id &&
          !state.selected.has(state.selectedId)) {
        state.selected.add(state.selectedId);
      }
      if (state.selected.has(event.event_id)) {
        state.selected.delete(event.event_id);
        state.selectedId = event.event_id;
      } else {
        state.selected.add(event.event_id);
        state.selectedId = event.event_id;
      }
    } else {
      state.selectedId = event.event_id;
      state.selected.clear();
    }
    applySelectionClasses();
    renderDetails();
    updateCopyButtons();
  });
  tr.addEventListener("keydown", keyEvent => {
    if (keyEvent.key === "Enter" || keyEvent.key === " ") {
      keyEvent.preventDefault();
      tr.click();
    }
  });
  return tr;
}

function renderAll(preserve = "top") {
  const host = scrollHost();
  const rows = rowsHost();
  const empty = el("system-log-empty");
  if (!rows) return;
  state.rowsDirty = false;
  const wasAtBottom = isNearBottom();
  const previousTop = host ? host.scrollTop : 0;
  const previousHeight = host ? host.scrollHeight : 0;
  const events = sortEvents([...state.events.values()].filter(matchesCurrentFilters));
  const visible = events.length > MAX_DOM_ROWS ? events.slice(events.length - MAX_DOM_ROWS) : events;
  state.lastRenderedEvents = visible;
  const fragment = document.createDocumentFragment();
  state.rowsByEvent.clear();
  let previousDateKey = null;
  for (const event of visible) {
    const parts = localTimeParts(event.timestamp_utc);
    if (parts && parts.localDateKey !== previousDateKey) {
      const dateRow = document.createElement("tr");
      dateRow.className = "syslog-date-row";
      const cell = document.createElement("td");
      cell.colSpan = 5;
      cell.textContent = parts.date;
      dateRow.append(cell);
      fragment.append(dateRow);
      previousDateKey = parts.localDateKey;
    }
    const row = rowForEvent(event);
    state.rowsByEvent.set(event.event_id, row);
    fragment.append(row);
  }
  rows.replaceChildren(fragment);
  if (empty) {
    empty.hidden = visible.length > 0;
    if (!visible.length) {
      empty.textContent = state.events.size
        ? "No loaded events match the current filter."
        : "No events in the current filter.";
    }
  }
  const loadOlder = el("system-log-load-older");
  if (loadOlder) loadOlder.disabled = !state.hasOlder || state.loadingOlder;
  if (host) {
    if (preserve === "bottom" && state.follow && !state.paused && wasAtBottom) {
      scrollToBottom();
    } else if (preserve === "prepend") {
      const delta = host.scrollHeight - previousHeight;
      host.scrollTop = previousTop + Math.max(0, delta);
    } else if (preserve === "bottom") {
      host.scrollTop = previousTop;
    } else {
      host.scrollTop = previousTop;
    }
  }
  updateSummary();
  updateCopyButtons();
}

function renderAllowed() {
  return state.open && !state.collapsed &&
    document.visibilityState !== "hidden";
}

function scheduleRender(mode = "top") {
  if (!renderAllowed()) {
    state.rowsDirty = true;
    return;
  }
  state.renderMode = mode === "bottom" ? "bottom" : state.renderMode === "prepend" ? "prepend" : "top";
  if (state.renderFrame !== null) return;
  state.renderFrame = requestAnimationFrame(() => {
    state.renderFrame = null;
    const modeValue = state.renderMode;
    state.renderMode = "top";
    renderAll(modeValue);
  });
}

function applySelectionClasses() {
  for (const [eventId, row] of state.rowsByEvent.entries()) {
    row.classList.toggle("is-selected",
      eventId === state.selectedId || state.selected.has(eventId));
  }
}
function updateCopyButtons() {
  const hasSelection = Boolean(state.selectedId || state.selected.size);
  for (const id of ["system-log-copy-event", "system-log-copy-entries"]) {
    const node = el(id);
    if (node) node.disabled = !hasSelection;
  }
}
function detailRow(dl, label, value) {
  if (value === undefined || value === null || value === "") return;
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  if (typeof value === "object") dd.textContent = formatJson(value);
  else dd.textContent = String(value);
  dl.append(dt, dd);
}
function preBlock(value) {
  const pre = document.createElement("pre");
  pre.className = "syslog-pre";
  pre.textContent = typeof value === "string" ? value : formatJson(value);
  return pre;
}
function renderDetails() {
  const host = el("system-log-details");
  const body = el("system-log-details-body");
  if (!host || !body) return;
  const event = state.selectedId ? state.events.get(state.selectedId) : null;
  if (!event) {
    host.hidden = true;
    body.replaceChildren();
    return;
  }
  host.hidden = false;
  const fragment = document.createDocumentFragment();
  const head = document.createElement("div");
  head.className = "syslog-details-title";
  const level = badge(event.severity || "INFO",
    `severity-${String(event.severity || "INFO").toLowerCase()}`);
  const title = document.createElement("strong");
  title.textContent = event.event_type || "event";
  head.append(level, title);
  fragment.append(head);
  const dl = document.createElement("dl");
  dl.className = "syslog-detail-list";
  detailRow(dl, "Occurrence timestamp (local)", localTimeText(event.timestamp_utc));
  detailRow(dl, "Occurrence timestamp (UTC)", utcText(event.timestamp_utc));
  detailRow(dl, "Occurrence observation timestamp (UTC)", event.observation_timestamp ? utcText(event.observation_timestamp) : null);
  detailRow(dl, "Reception / ingestion timestamp (UTC)", event.ingestion_timestamp ? utcText(event.ingestion_timestamp) : null);
  detailRow(dl, "Event ID", event.event_id);
  detailRow(dl, "Severity", event.severity);
  detailRow(dl, "Category", event.category_label || CATEGORY_LABELS[event.category] || event.category);
  detailRow(dl, "Device", eventDevice(event));
  detailRow(dl, "Source", event.source);
  detailRow(dl, "Provenance", event.provenance_label || event.provenance);
  detailRow(dl, "Event type", event.event_type);
  detailRow(dl, "Message", event.message);
  detailRow(dl, "Verification status", event.verification_status);
  detailRow(dl, "Session", event.session_id);
  detailRow(dl, "Correlation", event.correlation_id);
  detailRow(dl, "Evidence reference", event.evidence_reference);
  detailRow(dl, "Register", event.register_hex ? `${event.register_hex} · address ${event.register_address ?? "—"}` : event.register_address);
  detailRow(dl, "Function code", event.function_code);
  detailRow(dl, "Previous value", event.previous_value);
  detailRow(dl, "Requested value", event.requested_value);
  detailRow(dl, "Actual / observed value",
    event.observed_value !== null && event.observed_value !== undefined
      ? event.observed_value : null);
  detailRow(dl, "Unit", event.unit);
  detailRow(dl, "Occurrence count", event.occurrence_count);
  detailRow(dl, "First occurrence", event.first_occurrence_utc ? utcText(event.first_occurrence_utc) : null);
  detailRow(dl, "Last occurrence", event.last_occurrence_utc ? utcText(event.last_occurrence_utc) : null);
  fragment.append(dl);
  if (event.metadata && Object.keys(event.metadata).length) {
    const metaHead = document.createElement("h4");
    metaHead.textContent = "Structured metadata";
    fragment.append(metaHead, preBlock(event.metadata));
  }
  if (event.details && Object.keys(event.details).length) {
    const detailHead = document.createElement("h4");
    detailHead.textContent = "Structured details";
    fragment.append(detailHead, preBlock(event.details));
  }
  body.replaceChildren(fragment);
}

async function reload(options = {}) {
  if (!state.open && !options.force) return;
  let params;
  try {
    params = buildParams();
  } catch (error) {
    setStatus(error.message, "error");
    return;
  }
  const sequence = ++state.loadSequence;
  if (state.controller) state.controller.abort();
  const controller = new AbortController();
  state.controller = controller;
  state.loadingOlder = false;
  if (!options.silent) setStatus("Loading persisted System Log history…");
  try {
    const payload = await systemLog(params, controller.signal);
    if (sequence !== state.loadSequence) return;
    populateFacetSelects(payload);
    state.health = payload.health || state.health;
    state.sourceStatus = Array.isArray(payload.source_status) ? payload.source_status : [];
    state.historyGaps = Array.isArray(payload.history_gaps) ? payload.history_gaps : [];
    renderSourceStatus();
    state.events.clear();
    state.selected.clear();
    state.selectedId = null;
    state.oldest = null;
    state.newest = null;
    for (const event of payload.events || []) rememberEvent(event);
    updateCursorFromEvents();
    state.hasOlder = Boolean(payload.pagination?.has_more);
    state.pending = 0;
    renderAll("bottom");
    if (state.follow && !state.paused) scrollToBottom();
    renderDetails();
    const total = payload.pagination?.total ?? payload.total ?? state.events.size;
    const truncated = payload.history_truncated ? " · history truncated" : "";
    const healthNote = healthWarning(payload.health);
    const warningGaps = state.historyGaps.filter(gap =>
      gap.severity !== "info" && gap.classification !== "retention_boundary");
    const retentionNotes = state.historyGaps.filter(gap =>
      gap.classification === "retention_boundary").length;
    const gapNote = warningGaps.length ? ` · ${warningGaps.length} source gap(s)` : "";
    const retentionNote = retentionNotes ? ` · ${retentionNotes} retention note(s)` : "";
    const liveLabel = state.connected ? "Live follow" : "Live reconnecting";
    setStatus(`${total} event${total === 1 ? "" : "s"} · showing ${state.events.size}${truncated}${healthNote}${gapNote}${retentionNote} · ${liveLabel}`,
      (healthNote || gapNote) ? "warning" : "ok");
  } catch (error) {
    if (error?.name === "AbortError") return;
    if (sequence !== state.loadSequence) return;
    setStatus(`System Log request failed · ${error.message}`, "error");
  } finally {
    if (sequence === state.loadSequence) {
      if (state.controller === controller) state.controller = null;
    }
  }
}

function healthWarning(health) {
  if (!health) return "";
  const parts = [];
  if (health.storage_error) parts.push("storage unavailable");
  if (health.retention_error) parts.push("retention failure");
  if (health.dropped_events) parts.push(`${health.dropped_events} writer drops`);
  return parts.length ? ` · ${parts.join(" · ")}` : "";
}

async function loadOlder() {
  if (state.loadingOlder || !state.oldest || !state.hasOlder) return;
  const loadSequence = state.loadSequence;
  let params;
  try {
    params = buildParams({order: "desc", before: state.oldest.timestamp_utc,
                          beforeEventId: state.oldest.event_id});
  } catch (error) {
    setStatus(error.message, "error");
    return;
  }
  state.loadingOlder = true;
  const button = el("system-log-load-older");
  if (button) button.disabled = true;
  setStatus("Loading older persisted events…");
  try {
    const payload = await systemLog(params);
    if (loadSequence !== state.loadSequence) return;
    if (state.health) state.health = payload.health || state.health;
    for (const event of payload.events || []) rememberEvent(event);
    state.hasOlder = Boolean(payload.pagination?.has_more);
    updateCursorFromEvents();
    renderAll("prepend");
    setStatus(`Loaded ${payload.events?.length || 0} older event(s) · ${state.events.size} loaded`,
      "ok");
  } catch (error) {
    setStatus(`Load older failed · ${error.message}`, "error");
  } finally {
    state.loadingOlder = false;
    if (button) button.disabled = !state.hasOlder;
  }
}

function streamAllowed() {
  return state.open && document.visibilityState !== "hidden" && !isFocusMode();
}
function suspendStream() {
  if (state.reconnectTimer) {
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
  const socket = state.socket;
  state.socket = null;
  state.connected = false;
  if (socket) {
    // Intentional release: detach handlers before closing so no reconnect
    // timer or status churn survives a closed/hidden panel.
    socket.onopen = null;
    socket.onmessage = null;
    socket.onclose = null;
    socket.onerror = null;
    try { socket.close(); } catch (error) { /* already closed */ }
  }
  updateSummary();
}

async function catchUp() {
  if (!state.open || document.visibilityState === "hidden" || isFocusMode() ||
      state.catchUpInFlight) return;
  state.catchUpInFlight = true;
  const loadSequence = state.loadSequence;
  try {
  if (!state.newest) {
    await reload({silent: true});
    return;
  }
  let cursor = state.newest;
  for (let pass = 0; pass < 4; pass += 1) {
    let params;
    try {
      params = buildParams({
        order: "asc", after: cursor.timestamp_utc,
        afterEventId: cursor.event_id,
      });
    } catch (error) {
      return;
    }
    let payload;
    try {
      payload = await systemLog(params);
    } catch (error) {
      return;
    }
    if (Array.isArray(payload.source_status)) {
      state.sourceStatus = payload.source_status;
      renderSourceStatus();
    }
    if (Array.isArray(payload.history_gaps)) {
      state.historyGaps = payload.history_gaps;
      renderSourceStatus();
    }
    const events = payload.events || [];
    if (!events.length) break;
    let added = 0;
    for (const event of events) {
      if (!state.events.has(event.event_id)) added += 1;
      rememberEvent(event);
    }
    updateCursorFromEvents();
    if (state.newest) cursor = state.newest;
    if (added > 0) {
      if (state.paused || !state.follow || !isNearBottom()) state.pending += added;
      scheduleRender(state.follow && !state.paused && isNearBottom() ? "bottom" : "top");
      updateSummary();
    }
    if (loadSequence !== state.loadSequence) break;
    if (!payload.pagination?.has_more) break;
  }
  } finally {
    state.catchUpInFlight = false;
  }
}

function connectStream() {
  if (!streamAllowed()) return;
  if (state.socket && (state.socket.readyState === WebSocket.OPEN ||
      state.socket.readyState === WebSocket.CONNECTING)) return;
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${location.host}/ws/v1/system-log`);
  state.socket = socket;
  socket.onopen = () => {
    if (state.socket !== socket) return;
    state.connected = true;
    state.reconnectPending = false;
    state.reconnectAttempt = 0;
    const health = state.health ? healthWarning(state.health) : "";
    setStatus(`Live follow · backend recording active${health}`, "ok");
    updateSummary();
    if (state.open && state.newest && document.visibilityState !== "hidden" &&
        !isFocusMode())
      catchUp();
  };
  socket.onmessage = event => {
    let message;
    try { message = JSON.parse(event.data); }
    catch (error) { return; }
    if (message.type === "status") {
      state.connected = true;
      state.health = message.health || state.health;
      const health = healthWarning(state.health);
      setStatus(`${state.paused ? "Display paused (backend recording active)" : "Live follow · backend recording active"}${health}`,
        health ? "warning" : "ok");
      return;
    }
    if (message.type === "overflow") {
      setStatus("Live stream backlog overflow; catching up from stored history…", "warning");
      catchUp();
      return;
    }
    if (message.type === "health") {
      state.health = message.health || state.health;
      const warning = healthWarning(state.health);
      setStatus(`${state.paused ? "Display paused (backend recording active)" : "Live follow · backend recording active"}${warning}`,
        warning ? "warning" : "ok");
      return;
    }
    if (message.type === "event" || message.type === "event_update") {
      const incoming = message.event;
      if (!incoming?.event_id) return;
      const existed = state.events.has(incoming.event_id);
      const changed = rememberEvent(incoming);
      if (!existed && matchesCurrentFilters(incoming)) {
        if (state.paused || !state.follow || !isNearBottom()) state.pending += 1;
        if (!state.paused && renderAllowed()) scheduleRender(
          state.follow && isNearBottom() ? "bottom" : "top");
        else {
          if (!renderAllowed()) state.rowsDirty = true;
          updateSummary();
        }
      } else if (changed) {
        if (state.selectedId === incoming.event_id && renderAllowed())
          renderDetails();
        if (!state.paused && matchesCurrentFilters(incoming) && renderAllowed())
          scheduleRender("top");
        else {
          if (!renderAllowed()) state.rowsDirty = true;
          updateSummary();
        }
      }
      updateSummary();
    }
  };
  socket.onclose = () => {
    if (state.socket === socket) state.socket = null;
    state.connected = false;
    updateSummary();
    setStatus("Live stream reconnecting…", "warning");
    if (!streamAllowed()) {
      state.reconnectPending = state.open;
      return;
    }
    if (!state.reconnectTimer) {
      const delay = backoffDelayMs(state.reconnectAttempt, {
        baseMs: 1000, maxMs: 30000, jitter: 0.25,
      });
      state.reconnectAttempt = Math.min(6, state.reconnectAttempt + 1);
      state.reconnectTimer = setTimeout(() => {
        state.reconnectTimer = null;
        connectStream();
      }, delay);
    }
  };
  socket.onerror = () => {
    if (state.socket !== socket) return;
    state.connected = false;
    updateSummary();
    setStatus("Live stream error · reconnecting", "warning");
  };
}

async function pollHealth() {
  if (!state.open || state.collapsed ||
      document.visibilityState === "hidden" || isFocusMode()) return;
  try {
    const payload = await systemLogHealth();
    state.health = payload.health || state.health;
    const warning = healthWarning(state.health);
    if (warning) setStatus(`Live follow · backend recording active${warning}`, "warning");
  } catch (error) {
    // Do not disturb normal live status for a background health query.
  }
  if (el("system-log-storage")?.open) await loadStorageOverview();
}

function renderSourceStatus() {
  const body = el("system-log-sources-body");
  const summaryNode = el("system-log-sources-summary");
  if (!body) return;
  const statuses = state.sourceStatus || [];
  const gaps = state.historyGaps || [];
  const warningGaps = gaps.filter(gap =>
    gap.severity !== "info" && gap.classification !== "retention_boundary");
  const retentionNotes = gaps.filter(gap =>
    gap.classification === "retention_boundary").length;
  if (summaryNode) {
    summaryNode.textContent = `Sources & gaps${warningGaps.length ? ` · ${warningGaps.length} gap(s)` : ""}${retentionNotes ? ` · ${retentionNotes} retention note(s)` : ""}`;
    summaryNode.title = statuses.length
      ? `${statuses.length} source(s); ${gaps.length} explicit availability/gap note(s)`
      : "Available event sources, history bounds and explicit unavailable-history gaps";
  }
  const dl = document.createElement("dl");
  dl.className = "syslog-storage-list";
  for (const item of statuses) {
    const range = item.oldest_occurrence_utc || item.newest_occurrence_utc
      ? `${item.oldest_occurrence_utc || "—"} → ${item.newest_occurrence_utc || "—"}`
      : "no events in retained source";
    const pieces = [
      `${String(item.status || "unknown").replace(/_/g, " ")}`,
      `${item.event_count ?? 0} event(s)`,
      range,
    ];
    if (item.bounded_limit != null) pieces.push(`bound ${item.bounded_limit}`);
    if (item.truncated_by_limit) pieces.push("bounded read window (retention limit, not failure)");
    if (Array.isArray(item.sequence_gaps) && item.sequence_gaps.length)
      pieces.push(`${item.sequence_gaps.length} sequence gap(s)`);
    if (item.pruned_before_retained) pieces.push("earlier events outside retention window");
    if (item.error) pieces.push(`error: ${item.error}`);
    if (item.note) pieces.push(item.note);
    storageRow(dl, item.label || item.source || "Source", pieces.join(" · "));
  }
  if (gaps.length) {
    const head = document.createElement("h4");
    head.textContent = "Explicit history gaps / limitations";
    head.className = "syslog-source-gap-head";
    body.replaceChildren(dl, head);
    for (const gap of gaps) {
      const note = document.createElement("p");
      note.className = `syslog-source-gap ${gap.severity === "info" ? "is-info" : "is-warning"}`;
      const classification = gap.classification === "retention_boundary"
        ? "retention boundary"
        : gap.classification === "acquisition_failure"
          ? "source failure"
          : gap.classification === "event_sequence_gap"
            ? "event sequence gap"
            : gap.classification === "limited_history"
              ? "limited history"
              : "history note";
      note.textContent = `${gap.label || gap.source || "Source"} · ${classification} · ${String(gap.kind || "gap").replace(/_/g, " ")}: ${gap.message || ""}`;
      body.append(note);
    }
  } else {
    const note = document.createElement("p");
    note.className = "syslog-storage-note";
    note.textContent = "All configured sources are available within their retained bounds.";
    body.replaceChildren(dl, note);
  }
}
function formatBytes(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value)))
    return "—";
  let number = Number(value);
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let index = 0;
  while (number >= 1024 && index < units.length - 1) {
    number /= 1024;
    index += 1;
  }
  return `${number.toFixed(index === 0 ? 0 : 2)} ${units[index]}`;
}
function storageRow(dl, label, value) {
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  dd.textContent = value ?? "—";
  dl.append(dt, dd);
}
function renderStorageOverview(payload) {
  const body = el("system-log-storage-body");
  if (!body) return;
  const measurement = payload.measurement_database || {};
  const ems = payload.ems_research_database || {};
  const system = payload.system_log_database || {};
  const audit = payload.control_audit_database || {};
  const wal = payload.wal_shm || {};
  const filesystem = payload.filesystem || {};
  const retention = payload.retention || {};
  const totals = payload.totals || {};
  const physicalGrowth = payload.physical_growth || {};
  const logical = payload.logical_generation || {};
  const databaseSummary = db =>
    `${formatBytes(db.total_bytes)} footprint · main ${formatBytes(db.main_bytes)} · ` +
    `occupied ${formatBytes(db.estimated_occupied_bytes)} · reusable ${formatBytes(db.reusable_bytes)} · ` +
    `WAL ${formatBytes(db.wal_bytes)} · SHM ${formatBytes(db.shm_bytes)} · ` +
    `retention ${db.retention?.configured_hours == null ? "not time-limited" : `${db.retention.configured_hours} h`} · ` +
    `${db.automatic_pruning ? "automatic pruning" : "no automatic pruning"}`;
  const growthLabel = (() => {
    if (physicalGrowth.status === "estimated") {
      return `${formatBytes(physicalGrowth.growth_bytes_per_hour)}/h physical main-file growth ` +
        `(${Math.round(physicalGrowth.elapsed_seconds ?? 0)} s observation)`;
    }
    if (physicalGrowth.status === "collecting") {
      return `Collecting data (${Math.round(physicalGrowth.elapsed_seconds ?? 0)} s of ` +
        `${Math.round(physicalGrowth.minimum_elapsed_seconds ?? 0)} s minimum)`;
    }
    return "Unavailable";
  })();
  const dl = document.createElement("dl");
  dl.className = "syslog-storage-list";
  storageRow(dl, "Measurement DB", databaseSummary(measurement));
  storageRow(dl, "EMS research DB", databaseSummary(ems));
  storageRow(dl, "Control audit DB", databaseSummary(audit));
  storageRow(dl, "System Log DB", databaseSummary(system));
  storageRow(dl, "Monitored DB footprint",
    `${formatBytes(totals.monitored_database_footprint_bytes ?? totals.total_bytes)} across ` +
    `${totals.monitored_database_count ?? 4} databases` +
    (totals.estimated_occupied_bytes == null ? "" :
      ` (occupied ${formatBytes(totals.estimated_occupied_bytes)}, reuse ${formatBytes(totals.reusable_bytes)})`));
  storageRow(dl, "WAL / SHM total",
    `${formatBytes(wal.wal_bytes)} / ${formatBytes(wal.shm_bytes)}`);
  storageRow(dl, "Filesystem available",
    `${formatBytes(filesystem.available_bytes)} of ${formatBytes(filesystem.total_bytes)} (${filesystem.level || "—"})`);
  storageRow(dl, "Growth estimate", growthLabel);
  storageRow(dl, "Logical data generation",
    logical.status === "estimated" && logical.bytes_per_hour != null ?
      `${formatBytes(logical.bytes_per_hour)}/h` :
      "Unavailable (not inferred from file allocation)");
  storageRow(dl, "Steady-state estimate",
    payload.estimated_steady_state_bytes == null ? "Unavailable" :
      formatBytes(payload.estimated_steady_state_bytes));
  storageRow(dl, "Retention",
    `measurement ${retention.measurement_retention_hours ?? "unlimited"} h · ` +
    `EMS ${retention.ems_retention_hours ?? "—"} h · ` +
    `System Log ${retention.system_log_retention_hours ?? "unlimited"} h (inherited) · ` +
    `control audit immutable`);
  storageRow(dl, "System Log size budget",
    `${retention.system_log_max_size_mb ?? "—"} MB · ${system.budget_satisfied === false ? "OVER BUDGET" : "within budget"}`);
  storageRow(dl, "System Log events",
    `${system.stored_events ?? 0}`);
  const note = document.createElement("p");
  note.className = "syslog-storage-note";
  note.textContent = "Read-only overview. No archives, backups or measurement exports are created automatically; immutable control audit history is not deleted. Physical growth uses bounded in-memory observations; logical data generation is not inferred from file allocation.";
  body.replaceChildren(dl, note);
  const summary = el("system-log-storage-summary");
  if (summary) {
    const footprint = totals.monitored_database_footprint_bytes ??
      (measurement.total_bytes || 0) + (ems.total_bytes || 0) +
      (system.total_bytes || 0) + (audit.total_bytes || 0);
    summary.textContent = `Storage · ${formatBytes(footprint)}`;
  }
}
async function loadStorageOverview() {
  if (!state.open || state.collapsed ||
      document.visibilityState === "hidden") return;
  const body = el("system-log-storage-body");
  if (body && !body.childElementCount) body.textContent = "Loading read-only storage overview…";
  try {
    const payload = await storageOverview();
    renderStorageOverview(payload);
  } catch (error) {
    if (body) body.textContent = `Storage overview unavailable · ${error.message}`;
  }
}

function localOrDefault(select, fallback) {
  return select ? select.value : fallback;
}

function bindFilterChange() {
  state.newest = null;
  state.oldest = null;
  state.hasOlder = false;
  if (state.open) reload();
}
function debounceFilter(delay = 250) {
  if (state.searchTimer) clearTimeout(state.searchTimer);
  state.searchTimer = setTimeout(() => {
    state.searchTimer = null;
    state.search = el("system-log-search")?.value || "";
    bindFilterChange();
  }, delay);
}

function pauseDisplay() {
  if (state.paused) return;
  state.paused = true;
  const pause = el("system-log-pause");
  const resume = el("system-log-resume");
  if (pause) pause.disabled = true;
  if (resume) resume.disabled = false;
  setStatus("Display paused · backend recording continues", "warning");
}
function resumeDisplay() {
  if (!state.paused) return;
  state.paused = false;
  const pause = el("system-log-pause");
  const resume = el("system-log-resume");
  if (pause) pause.disabled = false;
  if (resume) resume.disabled = true;
  const atBottom = isNearBottom();
  state.pending = 0;
  if (state.follow && atBottom) scrollToBottom();
  renderAll(atBottom && state.follow ? "bottom" : "top");
  setStatus("Live follow · backend recording active", "ok");
}

function jumpToLatest() {
  state.pending = 0;
  state.follow = true;
  state.paused = false;
  const follow = el("system-log-follow");
  if (follow) {
    follow.setAttribute("aria-pressed", "true");
    follow.classList.add("is-active");
  }
  const pause = el("system-log-pause");
  const resume = el("system-log-resume");
  if (pause) pause.disabled = false;
  if (resume) resume.disabled = true;
  renderDetails();
  renderAll("bottom");
  scrollToBottom();
  updateSummary();
  setStatus("Live follow · backend recording active", "ok");
}

function toggleFollow() {
  state.follow = !state.follow;
  const button = el("system-log-follow");
  if (button) {
    button.setAttribute("aria-pressed", String(state.follow));
    button.classList.toggle("is-active", state.follow);
  }
  if (state.follow) {
    state.pending = 0;
    scrollToBottom();
  }
  savePreferences();
  updateSummary();
  setStatus(state.follow ? "Live Follow enabled" : "Live Follow disabled · new events count as pending",
    state.follow ? "ok" : "info");
}

async function copyText(text, label) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      setStatus(`${label} copied`, "ok");
      return;
    }
  } catch (error) { /* fall through to selection copy */ }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "true");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    setStatus(ok ? `${label} copied` : `Could not copy ${label}`, ok ? "ok" : "error");
  } catch (error) {
    setStatus(`Could not copy ${label} · ${error.message}`, "error");
  }
}
function selectedEntries() {
  const ids = new Set(state.selected);
  if (state.selectedId) ids.add(state.selectedId);
  return [...ids].map(id => state.events.get(id)).filter(Boolean);
}
function copySelectedEvent() {
  const event = state.selectedId ? state.events.get(state.selectedId) : null;
  if (!event) {
    setStatus("Select an event first", "info");
    return;
  }
  copyText(JSON.stringify(event, null, 2), "Selected event");
}
function copySelectedEntries() {
  const entries = selectedEntries();
  if (!entries.length) {
    setStatus("Select one or more events first", "info");
    return;
  }
  copyText(JSON.stringify(entries, null, 2), `${entries.length} selected entr${entries.length === 1 ? "y" : "ies"}`);
}

function exportEvents(format) {
  let params;
  try {
    params = buildParams({format, order: "asc"});
  } catch (error) {
    setStatus(error.message, "error");
    return;
  }
  delete params.page;
  delete params.page_size;
  setStatus(`Preparing ${String(format).toUpperCase()} export from filtered stored events…`);
  systemLogExport(params).then(({blob, filename}) => {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    setStatus(`${String(format).toUpperCase()} export started · ${filename} · read-only`, "ok");
  }).catch(error => setStatus(`Export failed · ${error.message}`, "error"));
}

function applyPanelState() {
  const node = panel();
  if (!node) return;
  const button = el("system-log-open");
  node.hidden = !state.open;
  if (button) button.setAttribute("aria-expanded", String(state.open));
  node.dataset.collapsed = String(state.collapsed);
  node.dataset.full = String(state.full);
  node.style.setProperty("--syslog-height", `${Math.round(state.height)}px`);
  const collapseButton = el("system-log-collapse");
  if (collapseButton) {
    collapseButton.textContent = state.collapsed ? "Show log" : "Collapse";
    collapseButton.setAttribute("aria-expanded", String(!state.collapsed));
  }
  const expandButton = el("system-log-expand");
  if (expandButton) {
    expandButton.textContent = state.full ? "Restore size" : "Maximize";
    expandButton.setAttribute("aria-pressed", String(state.full));
  }
}
function openSystemLog() {
  if (!state.open) {
    state.open = true;
    state.full = false;
    state.reconnectPending = false;
    applyPanelState();
    savePreferences();
    loadRegistryDevices();
    connectStream();
    reload();
    loadStorageOverview();
  }
  const node = panel();
  if (node) {
    applyPanelState();
    node.scrollIntoView({block: "nearest"});
  }
}
function closeSystemLog() {
  state.open = false;
  state.full = false;
  state.reconnectPending = false;
  applyPanelState();
  savePreferences();
  if (state.controller) {
    state.controller.abort();
    state.controller = null;
  }
  // Closed/hidden panels are not live subscribers: release the WebSocket and
  // refresh with a full bounded query when the panel is opened again.
  suspendStream();
}
function toggleCollapse() {
  state.collapsed = !state.collapsed;
  applyPanelState();
  savePreferences();
  if (!state.collapsed) {
    renderAll("top");
    if (state.follow && !state.paused) scrollToBottom();
    if (el("system-log-storage")?.open) loadStorageOverview();
  }
}
function toggleFull() {
  state.full = !state.full;
  if (!state.full) applyPanelState();
  else applyPanelState();
  savePreferences();
  if (state.follow && !state.paused) requestAnimationFrame(scrollToBottom);
}

function setupResize() {
  const handle = el("system-log-resize");
  const node = panel();
  if (!handle || !node) return;
  let drag = null;
  handle.addEventListener("pointerdown", event => {
    if (state.full || state.collapsed) return;
    drag = {startY: event.clientY, startHeight: state.height,
            pointerId: event.pointerId};
    handle.setPointerCapture?.(event.pointerId);
    node.classList.add("is-resizing");
    event.preventDefault();
  });
  const move = event => {
    if (!drag || (drag.pointerId !== undefined && event.pointerId !== drag.pointerId)) return;
    const maxHeight = Math.max(220, window.innerHeight * 0.82);
    state.height = Math.max(140, Math.min(maxHeight,
      drag.startHeight - (event.clientY - drag.startY)));
    applyPanelState();
  };
  const end = event => {
    if (!drag) return;
    if (drag.pointerId !== undefined && event.pointerId !== drag.pointerId) return;
    drag = null;
    node.classList.remove("is-resizing");
    savePreferences();
  };
  document.addEventListener("pointermove", move);
  document.addEventListener("pointerup", end);
  document.addEventListener("pointercancel", end);
  handle.addEventListener("keydown", event => {
    if (state.full || state.collapsed) return;
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const step = event.shiftKey ? 60 : 20;
    if (event.key === "ArrowUp") state.height = Math.min(window.innerHeight * 0.82, state.height + step);
    else if (event.key === "ArrowDown") state.height = Math.max(140, state.height - step);
    else if (event.key === "Home") state.height = 140;
    else state.height = Math.min(520, window.innerHeight * 0.7);
    applyPanelState();
    savePreferences();
  });
}

function scrollBehavior() {
  const host = scrollHost();
  if (!host) return;
  host.addEventListener("scroll", () => {
    if (!state.follow) return;
    if (isNearBottom()) {
      if (state.pending === 0) updateSummary();
    }
  }, {passive: true});
}

function setupSystemLog() {
  if (state.initialized) return;
  state.initialized = true;
  readPreferences();
  applyPanelState();
  // Initialize severity checkboxes from stored preferences (DEBUG default off).
  const severities = el("system-log-severities");
  if (severities) {
    for (const input of severities.querySelectorAll("input[data-severity]")) {
      input.checked = state.severities.has(input.dataset.severity);
      input.addEventListener("change", () => {
        if (input.checked) state.severities.add(input.dataset.severity);
        else state.severities.delete(input.dataset.severity);
        updateSeveritySummary();
        savePreferences();
        bindFilterChange();
      });
    }
    updateSeveritySummary();
  }
  const deviceSelect = el("system-log-device");
  if (deviceSelect) {
    deviceSelect.value = state.device;
    deviceSelect.addEventListener("change", () => {
      state.device = deviceSelect.value || "all";
      savePreferences();
      bindFilterChange();
    });
  }
  for (const id of ["system-log-category", "system-log-source"]) {
    const select = el(id);
    if (!select) continue;
    select.addEventListener("change", () => {
      if (id === "system-log-category") state.category = select.value;
      else state.source = select.value;
      savePreferences();
      bindFilterChange();
    });
  }
  const search = el("system-log-search");
  if (search) search.addEventListener("input", () => {
    state.search = search.value || "";
    debounceFilter();
  });
  const start = el("system-log-start");
  const end = el("system-log-end");
  if (start) {
    start.value = state.start;
    start.addEventListener("change", () => {
      state.start = start.value;
      bindFilterChange();
    });
  }
  if (end) {
    end.value = state.end;
    end.addEventListener("change", () => {
      state.end = end.value;
      bindFilterChange();
    });
  }
  el("system-log-open")?.addEventListener("click", () => {
    if (!state.open) openSystemLog();
    else closeSystemLog();
  });
  el("system-log-close")?.addEventListener("click", closeSystemLog);
  el("system-log-collapse")?.addEventListener("click", toggleCollapse);
  el("system-log-expand")?.addEventListener("click", toggleFull);
  el("system-log-follow")?.addEventListener("click", toggleFollow);
  el("system-log-pause")?.addEventListener("click", pauseDisplay);
  el("system-log-resume")?.addEventListener("click", resumeDisplay);
  el("system-log-latest")?.addEventListener("click", jumpToLatest);
  el("system-log-clear")?.addEventListener("click", () => {
    state.events.clear();
    state.selected.clear();
    state.selectedId = null;
    state.newest = null;
    state.oldest = null;
    state.pending = 0;
    state.hasOlder = false;
    renderAll("top");
    renderDetails();
    updateSummary();
    setStatus("Visible rows cleared in this browser · stored history and audit evidence unchanged", "ok");
  });
  el("system-log-refresh")?.addEventListener("click", () => reload({force: true}));
  el("system-log-load-older")?.addEventListener("click", loadOlder);
  el("system-log-copy-event")?.addEventListener("click", copySelectedEvent);
  el("system-log-copy-entries")?.addEventListener("click", copySelectedEntries);
  el("system-log-export-txt")?.addEventListener("click", () => exportEvents("txt"));
  el("system-log-export-csv")?.addEventListener("click", () => exportEvents("csv"));
  el("system-log-export-jsonl")?.addEventListener("click", () => exportEvents("jsonl"));
  el("system-log-details-close")?.addEventListener("click", () => {
    state.selectedId = null;
    state.selected.clear();
    applySelectionClasses();
    renderDetails();
    updateCopyButtons();
  });
  el("system-log-storage")?.addEventListener("toggle", event => {
    if (event.target.open) loadStorageOverview();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.full && !document.querySelector(".console-options:popover-open")) {
      state.full = false;
      applyPanelState();
      savePreferences();
      event.preventDefault();
    }
  });
  setupResize();
  scrollBehavior();
  const follow = el("system-log-follow");
  if (follow) {
    follow.classList.toggle("is-active", state.follow);
    follow.setAttribute("aria-pressed", String(state.follow));
  }
  if (state.open) {
    // Restore an open panel on page reload and perform its initial load.
    state.open = false;
    applyPanelState();
    queueMicrotask(() => openSystemLog());
  } else {
    applyPanelState();
    updateSummary();
  }
  setupCompactNavigation();
  state.healthTimer = setInterval(pollHealth, 30000);
  state.storageTimer = setInterval(() => {
    if (state.open && !state.collapsed &&
        document.visibilityState !== "hidden" &&
        el("system-log-storage")?.open) loadStorageOverview();
  }, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (state.controller) {
        state.controller.abort();
        state.controller = null;
      }
      if (state.open) state.reconnectPending = true;
      suspendStream();
      return;
    }
    if (!state.open || isFocusMode()) return;
    state.reconnectAttempt = 0;
    if (!state.socket && (state.reconnectPending || streamAllowed())) {
      state.reconnectPending = false;
      connectStream();
    }
    if (state.rowsDirty && !state.collapsed) renderAll("top");
    if (state.connected && state.newest) catchUp();
  });
  onFocusChange(() => {
    if (!streamAllowed()) {
      if (state.open) state.reconnectPending = true;
      suspendStream();
      return;
    }
    if (!state.open) return;
    state.reconnectPending = false;
    connectStream();
    if (state.connected && state.newest) catchUp();
  });
}

export function openSystemLogPanel() {
  setupSystemLog();
  if (!state.open) openSystemLog();
}
export {setupSystemLog};

function setupCompactNavigation() {
  for (const button of document.querySelectorAll(".console-group-toggle[popovertarget]")) {
    const menu = el(button.getAttribute("popovertarget"));
    if (!menu) continue;
    const position = () => {
      const rect = button.getBoundingClientRect();
      const width = menu.offsetWidth || menu.getBoundingClientRect().width;
      const height = menu.offsetHeight || menu.getBoundingClientRect().height;
      menu.style.left = Math.max(6, Math.min(rect.left, innerWidth - width - 6)) + "px";
      menu.style.top = Math.max(6, Math.min(rect.bottom + 4, innerHeight - height - 6)) + "px";
    };
    menu.addEventListener("toggle", () => {
      if (!menu.matches(":popover-open")) return;
      position();
      requestAnimationFrame(position);
    });
    menu.addEventListener("click", event => {
      if (event.target.closest("button")) menu.hidePopover();
    });
  }
  el("activity-open")?.addEventListener("click", () => {
    if (state.full) toggleFull();
  }, true);
}

const TECHNICAL_PHRASES = {
  REFUSED_PRECONDITIONS_NOT_SATISFIED: "Preconditions not satisfied",
  REFUSED_AUTHORIZATION_REQUIRED: "Authorization required",
  REFUSED_SESSION_REQUIRED: "Active session required",
  REFUSED_SESSION_ACTIVE: "Control session already active",
  REFUSED_RESTORATION_OUTSTANDING: "Restoration outstanding",
  REFUSED_DEVICE_IDENTITY: "Device identity not verified",
  REFUSED_GATEWAY_UNAVAILABLE: "Gateway unavailable",
  FAILED_PHYSICAL_TRANSMISSION: "Physical transmission failed",
  FAILED_READBACK: "Readback failed",
  FAILED_READBACK_MISMATCH: "Readback mismatch",
  UNCERTAIN_OUTCOME: "Outcome uncertain",
  UNVERIFIED_READBACK: "Readback unverified",
  PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED: "Command verified",
  PHYSICAL_WRITE_ACKNOWLEDGED_UNVERIFIED: "Command acknowledged; readback unverified",
  PHYSICAL_WRITE_ACKNOWLEDGED: "Command acknowledged",
  PHYSICAL_WRITE_REFUSED: "Command refused",
  PHYSICAL_WRITE_FAILED: "Command failed",
  PHYSICAL_WRITE_TRANSMITTED: "Command transmitted",
  RESTORATION_VERIFIED: "Restoration verified",
  RESTORATION_FAILED: "Restoration failed",
  RESTORATION_UNCERTAIN: "Restoration uncertain",
  RESTORED_AND_VERIFIED: "Restored and verified",
};
function humanizeTechnicalMessage(raw) {
  let text = String(raw || "").trim();
  if (!text) return "";
  text = text.replace(/^Physical restore refused;\s*no write transmitted\.?$/i,
    "Restoration refused — no command sent");
  text = text.replace(/^Physical write acknowledged and readback verified\b/i,
    "Command verified");
  text = text.replace(/^Physical write acknowledged\b/i, "Command acknowledged");
  text = text.replace(
    /^Physical apply(?:\s+(0x[0-9A-Fa-f]+))?\s+REFUSED_PRECONDITIONS_NOT_SATISFIED\b/i,
    (_, register) => `Apply refused${register ? ` (${register})` : ""} — Preconditions not satisfied`);
  text = text.replace(/\bno write transmitted\b/gi, "no command sent");
  text = text.replace(/\bphysical_transmission\s*=\s*True\b/gi, "transmitted");
  text = text.replace(/\bphysical_transmission\s*=\s*False\b/gi, "not transmitted");
  text = text.replace(/^Physical write refused\b/i, "Command refused");
  text = text.replace(/^Physical write failed\b/i, "Command failed");
  text = text.replace(/^Physical write transmitted\b/i, "Command transmitted");
  text = text.replace(/^Physical write\b/i, "Command");
  text = text.replace(/^Physical command\b/i, "Command");
  text = text.replace(/^Physical apply\b/i, "Apply");
  text = text.replace(/^Physical restore\b/i, "Restoration");
  text = text.replace(/\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\b/g, token => {
    if (TECHNICAL_PHRASES[token]) return TECHNICAL_PHRASES[token];
    const words = token.toLowerCase().split("_").join(" ");
    if (token.startsWith("REFUSED_")) return `refused — ${words.replace(/^refused /, "")}`;
    if (token.startsWith("FAILED_")) return `failed — ${words.replace(/^failed /, "")}`;
    if (token.startsWith("RESTORED_")) return words.replace(/^restored /, "restored — ");
    return words;
  });
  text = text.replace(/\s+/g, " ").trim();
  return text.replace(/^([a-z])/, (_, first) => first.toUpperCase());
}
function consoleText(event) {
  const raw = event.message || event.event_type || "";
  if (/^Observed Passive schedul(e|ing block) changed: \{/.test(raw))
    return raw.split(":")[0] + " · Select for values";
  return humanizeTechnicalMessage(raw)
    .replace(/ \((?:\w+: None → None(?:, )?)+\)$/, "");
}
