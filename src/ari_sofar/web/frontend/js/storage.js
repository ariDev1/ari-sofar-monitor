// Local measurement-storage settings. The acquisition service owns retention;
// this module only reads statistics and applies a validated local policy.
import {storageStatus, updateRetention, startRecordingSession,
  stopRecordingSession} from "./api.js";
import {createRefreshScheduler} from "./refresh-scheduler.js";

const ROOT_ID = "storage-settings";
const SUMMARY_ID = "settings-summary";
const RETENTION_OPTIONS = [
  [6, "6 hours"], [12, "12 hours"], [24, "24 hours"],
  [48, "48 hours"], [168, "7 days"], ["unlimited", "Unlimited"],
];
let built = false;
let current = null;
let pending = null;
let busy = false;
let loadSeq = 0;
let loadController = null;
let loadInFlight = false;
let storageScheduler = null;

const el = (tag, className = "", text = "") => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== "") node.textContent = text;
  return node;
};
const bytes = value => {
  if (value === null || value === undefined) return "Unavailable";
  const units = ["B", "kB", "MB", "GB", "TB"];
  let size = Number(value), index = 0;
  while (Math.abs(size) >= 1024 && index < units.length - 1) {
    size /= 1024; index += 1;
  }
  return `${size.toFixed(index >= 3 ? 1 : 0)} ${units[index]}`;
};
const duration = seconds => {
  if (seconds === null || seconds === undefined) return "No stored measurements";
  let remaining = Math.max(0, Math.round(Number(seconds)));
  if (remaining < 60) return "< 1 min";
  const days = Math.floor(remaining / 86400); remaining -= days * 86400;
  const hours = Math.floor(remaining / 3600); remaining -= hours * 3600;
  const minutes = Math.floor(remaining / 60);
  return [days ? `${days} d` : null, hours ? `${hours} h` : null,
    !days && (minutes || !hours) ? `${minutes} min` : null]
    .filter(Boolean).join(" ") || "< 1 min";
};
const timestamp = value => {
  if (!value) return "Never";
  try {
    return `${new Date(value).toISOString().slice(0, 16).replace("T", " ")} UTC`;
  } catch (error) {
    return String(value);
  }
};
const selectedHours = () => {
  const value = document.getElementById("retention-policy")?.value;
  return value === "unlimited" ? null : Number(value);
};
const destructive = hours => hours !== null &&
  (current?.hours === null || current?.hours === undefined || hours < current.hours);

function row(label, value, title = "") {
  const item = el("div", "storage-item");
  item.append(el("span", "storage-label", label), el("strong", "", value));
  if (title) item.title = title;
  return item;
}

function setStatus(message, kind = "") {
  const status = document.getElementById("retention-status");
  if (!status) return;
  status.textContent = message || "";
  status.className = `storage-status ${kind}`.trim();
}

function renderConfirmation(show, hours) {
  const box = document.getElementById("retention-confirm");
  if (!box) return;
  box.hidden = !show;
  if (!show) return;
  const label = hours === null ? "Unlimited" :
    (hours === 168 ? "7 days" : `${hours} hours`);
  box.querySelector("p").textContent =
    `Measurements older than ${label} will be permanently removed. ` +
    "Previously deleted measurements cannot be restored. Existing device " +
    "knowledge (identity, firmware, latest capability/metadata) is preserved.";
  pending = hours;
}

function ramFirstPanel(info) {
  const panel = el("section", "storage-ram-first");
  panel.id = "ram-first-storage";
  const recording = info.recording || {};
  const summaries = recording.summaries || {};
  const ring = recording.ram_history || {};
  const sessions = recording.sessions || info.sessions || {};
  const active = sessions.active || null;
  const grid = el("div", "storage-grid");
  grid.append(
    row("ARI live/history", info.online ? "RAM-first" : "Offline",
      "Omarchy is authoritative for ARI live state, energy integration and compact summaries."),
    row("RAM history", ring.history_seconds != null ?
      `${Math.round(ring.history_seconds / 60)} min · ${Number(ring.measurement_rows || 0).toLocaleString("en-GB")} samples` : "—"),
    row("Summaries", `${Number((summaries.counts || {}).minute || 0).toLocaleString("en-GB")} min · ` +
      `${Number((summaries.counts || {}).hour || 0).toLocaleString("en-GB")} h · ` +
      `${Number((summaries.counts || {}).day || 0).toLocaleString("en-GB")} d`,
      `${bytes(summaries.db_bytes)} bounded summary store`),
    row("Operator capture", active ? `Active · ${(active.channels || []).length} channels` :
      "Idle · minute summaries only"));
  panel.append(grid);
  const usage = el("p", "storage-note",
    "Normal operation keeps only a 15-minute detailed ring in RAM, integrates energy continuously " +
    "and writes compact minute/hour/day summaries in the background. Detailed Research/Diagnostics " +
    "capture is explicit, channel-selective, time-limited and quota-bounded.");
  panel.append(usage);
  if (!info.online) {
    const unavailable = el("p", "storage-status error",
      `ARI Omarchy storage unavailable: ${info.error || "not configured"}`);
    unavailable.id = "recording-session-status";
    panel.append(unavailable);
    return panel;
  }
  const controls = el("div", "storage-session");
  const channels = document.createElement("select");
  channels.id = "recording-session-channels";
  channels.multiple = true;
  channels.size = 4;
  channels.setAttribute("aria-label", "Recording session channels");
  const available = sessions.available_channels || [];
  const defaults = new Set(["battery1_power", "battery1_soc", "bms_soc",
    "bms_total_voltage", "bms_total_current", "integrated_battery_charge_wh",
    "integrated_battery_discharge_wh"]);
  for (const channel of available) {
    const option = document.createElement("option");
    option.value = channel;
    option.textContent = channel;
    option.selected = defaults.has(channel);
    channels.append(option);
  }
  const labelInput = document.createElement("input");
  labelInput.id = "recording-session-label";
  labelInput.type = "text";
  labelInput.maxLength = 120;
  labelInput.placeholder = "Purpose (battery investigation)";
  labelInput.value = "battery investigation";
  const durationInput = document.createElement("input");
  durationInput.id = "recording-session-duration";
  durationInput.type = "number";
  durationInput.min = "1";
  durationInput.max = String(sessions.max_duration_s || 3600);
  durationInput.value = "600";
  const quotaInput = document.createElement("input");
  quotaInput.id = "recording-session-quota";
  quotaInput.type = "number";
  quotaInput.min = "1";
  quotaInput.max = String(Math.floor((sessions.max_bytes || 67108864) / 1048576));
  quotaInput.value = "64";
  const fields = el("div", "storage-grid");
  for (const [caption, node] of [
    ["Channels", channels], ["Purpose", labelInput],
    ["Duration (s)", durationInput], ["Quota (MiB)", quotaInput],
  ]) {
    const control = el("label", "storage-control");
    control.append(el("span", "storage-label", caption), node);
    fields.append(control);
  }
  controls.append(fields);
  const actions = el("div", "storage-actions");
  const start = el("button", "storage-apply", "Start capture");
  start.type = "button"; start.id = "recording-session-start";
  start.disabled = Boolean(active);
  const stop = el("button", "", "Stop capture");
  stop.type = "button"; stop.id = "recording-session-stop";
  stop.disabled = !active;
  const status = el("span", "storage-status", active ?
    `Active until ${timestamp(active.expires_at)}` : "No operator capture active");
  status.id = "recording-session-status";
  actions.append(start, stop, status);
  controls.append(actions);
  panel.append(controls);
  const setSessionStatus = (message, kind = "") => {
    status.textContent = message;
    status.className = `storage-status ${kind}`.trim();
  };
  start.addEventListener("click", async () => {
    const selected = [...channels.selectedOptions].map(option => option.value);
    if (!selected.length) {
      setSessionStatus("Select at least one channel.", "error");
      return;
    }
    const duration = Number(durationInput.value);
    const quotaMb = Number(quotaInput.value);
    if (!Number.isFinite(duration) || duration < 1 ||
        !Number.isFinite(quotaMb) || quotaMb < 1) {
      setSessionStatus("Duration and quota must be positive.", "error");
      return;
    }
    start.disabled = true;
    setSessionStatus("Starting bounded capture…");
    try {
      await startRecordingSession({
        channels: selected, duration_s: duration,
        quota_bytes: Math.round(quotaMb * 1048576),
        label: labelInput.value || "operator",
      });
      setSessionStatus("Capture started. It stops automatically at its duration/quota.", "ok");
      await loadStorageSettings(true);
    } catch (error) {
      setSessionStatus(error.message, "error");
      start.disabled = false;
    }
  });
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    setSessionStatus("Stopping capture…");
    try {
      await stopRecordingSession(active?.session_id || null);
      setSessionStatus("Capture stopped.", "ok");
      await loadStorageSettings(true);
    } catch (error) {
      setSessionStatus(error.message, "error");
      stop.disabled = false;
    }
  });
  return panel;
}

function render(data) {
  const root = document.getElementById(ROOT_ID);
  if (!root) return;
  current = data.policy;
  const database = data.database || {};
  const history = data.history || {};
  const cleanup = data.cleanup || {};
  root.replaceChildren();
  const card = el("section", "storage-card");
  const head = el("div", "storage-head");
  head.append(el("h3", "", "Measurement storage"));
  const ramFirst = data.ram_first;
  head.append(el("span", "storage-recording",
    ramFirst ? (ramFirst.online ? "ARI RAM-first · summaries" :
      "ARI RAM-first · unavailable") : "Recording · Continuous"));
  card.append(head);

  const grid = el("div", "storage-grid");
  const control = el("label", "storage-control");
  control.append(el("span", "storage-label", "Retain measurements"));
  const select = document.createElement("select");
  select.id = "retention-policy";
  select.setAttribute("aria-label", "Measurement retention period");
  for (const [value, text] of RETENTION_OPTIONS) {
    const option = document.createElement("option");
    option.value = String(value); option.textContent = text;
    select.append(option);
  }
  select.value = current?.hours === null || current?.hours === undefined ?
    "unlimited" : String(current.hours);
  control.append(select);
  grid.append(control,
    row("Database size", bytes(database.bytes),
        "Allocated SQLite database file; WAL is reported separately"),
    row("Available disk space", bytes(database.free_disk_bytes),
        "Free space on the database filesystem"),
    row("Recorded history", duration(history.duration_seconds),
        history.oldest_at ? `Oldest ${timestamp(history.oldest_at)} · newest ${timestamp(history.newest_at)}` : ""));
  card.append(grid);

  const note = el("p", "storage-note",
    "Measurements older than the selected recording period are removed automatically. " +
    "Cleanup runs in the acquisition service, in bounded batches, even when no browser is open. " +
    "Latest device identity, capability and metadata observations are retained as current " +
    "device knowledge regardless of the recording window.");
  card.append(note);
  if (ramFirst) card.append(ramFirstPanel(ramFirst));

  const actions = el("div", "storage-actions");
  const apply = el("button", "storage-apply", "Apply retention");
  apply.type = "button"; apply.id = "retention-apply";
  actions.append(apply, el("span", "storage-status", ""));
  actions.lastChild.id = "retention-status";
  card.append(actions);

  const confirm = el("div", "storage-confirm");
  confirm.id = "retention-confirm"; confirm.hidden = true;
  const warning = el("p", "");
  const confirmRow = el("div", "storage-confirm-actions");
  const confirmButton = el("button", "danger-button", "Remove older measurements");
  confirmButton.type = "button"; confirmButton.id = "retention-confirm-apply";
  const cancel = el("button", "", "Cancel");
  cancel.type = "button"; cancel.id = "retention-cancel";
  confirmRow.append(confirmButton, cancel);
  confirm.append(warning, confirmRow);
  card.append(confirm);

  const warningBox = el("div", "storage-warning");
  warningBox.id = "storage-warning"; warningBox.hidden = true;
  card.append(warningBox);

  const details = document.createElement("details");
  details.className = "storage-details";
  details.append(el("summary", "", "SQLite storage details"));
  const list = el("dl");
  const technical = [
    ["Allocated pages", database.page_count === null ? "Unavailable" :
      `${database.page_count} × ${database.page_size} B`],
    ["Reusable free pages", database.freelist_count === null ? "Unavailable" :
      `${database.freelist_count} (${bytes(database.reusable_bytes)})`],
    ["WAL file", bytes(database.wal_bytes)],
    ["Journal mode", database.journal_mode || "Unavailable"],
    ["Auto-vacuum", database.auto_vacuum === 0 ? "Off (pages reused in place)" :
      String(database.auto_vacuum)],
    ["Last cleanup", timestamp(cleanup.last_success_at)],
    ["Last cleanup attempt", timestamp(cleanup.last_attempt_at)],
  ];
  for (const [key, value] of technical) {
    const dt = el("dt", "", key), dd = el("dd", "", value);
    list.append(dt, dd);
  }
  details.append(list);
  const cleanupText = cleanup.last_error ?
    `Last cleanup did not complete: ${cleanup.last_error}` :
    cleanup.backlog ? "Expired evidence is still being removed in bounded batches." :
      "Cleanup is up to date.";
  details.append(el("p", "storage-cleanup", cleanupText));
  card.append(details);
  root.append(card);

  const warnings = data.warnings || [];
  if (warnings.length) {
    warningBox.hidden = false;
    warningBox.textContent = warnings.join(" ");
  }
  const summary = document.getElementById(SUMMARY_ID);
  if (summary) {
    summary.textContent = warnings.length ? "Storage warning" : "Storage & snapshots";
    summary.title = warnings.length ? warnings.join(" ") :
      "Measurement storage and stored settings snapshots";
  }
  select.addEventListener("change", () => {
    const hours = selectedHours();
    const isDestructive = destructive(hours);
    apply.disabled = busy || hours === current?.hours;
    renderConfirmation(isDestructive && !busy, hours);
    setStatus(isDestructive ? "Confirmation required before removing older measurements." : "");
  });
  apply.disabled = true;
  apply.addEventListener("click", () => {
    const hours = selectedHours();
    if (destructive(hours)) {
      renderConfirmation(true, hours);
      setStatus("Confirm the permanent removal of older measurements.");
      return;
    }
    submit(hours, false);
  });
  confirmButton.addEventListener("click", () => submit(pending, true));
  cancel.addEventListener("click", () => renderConfirmation(false, null));
}

async function submit(hours, confirm) {
  if (busy) return;
  busy = true;
  const apply = document.getElementById("retention-apply");
  const confirmButton = document.getElementById("retention-confirm-apply");
  if (apply) apply.disabled = true;
  if (confirmButton) confirmButton.disabled = true;
  setStatus("Applying retention policy…");
  try {
    const result = await updateRetention(hours, confirm);
    render(result.stats);
    setStatus("Retention policy saved. Cleanup runs in the acquisition service.", "ok");
    renderConfirmation(false, null);
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    busy = false;
    const nextApply = document.getElementById("retention-apply");
    if (nextApply) nextApply.disabled = false;
    const nextConfirm = document.getElementById("retention-confirm-apply");
    if (nextConfirm) nextConfirm.disabled = false;
  }
}

export async function loadStorageSettings(force = false, {signal = undefined} = {}) {
  const root = document.getElementById(ROOT_ID);
  if (!root || loadInFlight) return;
  if (!force && built &&
      document.getElementById("retention-confirm")?.hidden === false) return;
  loadInFlight = true;
  const seq = ++loadSeq;
  const controller = signal ? null : new AbortController();
  const activeSignal = signal || controller.signal;
  if (controller) loadController = controller;
  try {
    const data = await storageStatus(activeSignal);
    if (activeSignal.aborted || seq !== loadSeq) return;
    render(data);
    built = true;
  } catch (error) {
    if (error?.name === "AbortError" || seq !== loadSeq) return;
    if (!built) {
      root.replaceChildren();
      const card = el("section", "storage-card");
      card.append(el("h3", "", "Measurement storage"),
        el("p", "storage-note", `Storage information unavailable: ${error.message}`));
      root.append(card);
      built = true;
    }
  } finally {
    if (loadController === controller) loadController = null;
    if (!signal || !controller) loadInFlight = false;
  }
}

function storageDrawerVisible() {
  return Boolean(document.querySelector('[data-drawer="settings"]:not([hidden])'));
}

export function setupStorage() {
  for (const button of document.querySelectorAll('[data-open="settings"]')) {
    button.addEventListener("click", () => {
      if (storageScheduler) {
        storageScheduler.start();
        storageScheduler.trigger({force: true}).catch(() => {});
      } else {
        loadStorageSettings(true).catch(() => {});
      }
    });
  }
  // One bounded startup fetch populates the settings warning summary while
  // the drawer is closed; no hidden-tab periodic polling is started.
  loadStorageSettings().catch(() => {});
  if (!storageScheduler) {
    storageScheduler = createRefreshScheduler({
      intervalMs: 30000,
      refresh: ({signal}) => loadStorageSettings(false, {signal}),
      shouldRun: () => storageDrawerVisible(),
      onHidden: () => {
        loadController?.abort();
        loadController = null;
        loadInFlight = false;
      },
    });
    storageScheduler.start();
  }
}
