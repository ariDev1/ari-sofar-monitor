// Local measurement-storage settings. The acquisition service owns retention;
// this module only reads statistics and applies a validated local policy.
import {storageStatus, updateRetention} from "./api.js";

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
  head.append(el("span", "storage-recording", "Recording · Continuous"));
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

export async function loadStorageSettings(force = false) {
  const root = document.getElementById(ROOT_ID);
  if (!root) return;
  try {
    const data = await storageStatus();
    render(data);
    built = true;
  } catch (error) {
    if (!built) {
      root.replaceChildren();
      const card = el("section", "storage-card");
      card.append(el("h3", "", "Measurement storage"),
        el("p", "storage-note", `Storage information unavailable: ${error.message}`));
      root.append(card);
      built = true;
    }
  }
}

export function setupStorage() {
  for (const button of document.querySelectorAll('[data-open="settings"]')) {
    button.addEventListener("click", () => loadStorageSettings(true).catch(() => {}));
  }
  loadStorageSettings().catch(() => {});
  setInterval(() => {
    if (document.querySelector('[data-drawer="settings"]:not([hidden])'))
      loadStorageSettings(true).catch(() => {});
  }, 30000);
}
