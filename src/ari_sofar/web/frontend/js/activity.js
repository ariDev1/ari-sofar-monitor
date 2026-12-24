// Read-only Activity Log drawer: persisted audit, physical-command and
// independently observed history. No control writes or device requests occur.
import {activityLog, activityExport, registry} from "./api.js";

const PAGE_SIZE = 25;
const AUTO_REFRESH_MS = 5000;
const FALLBACK_CATEGORY_LABELS = {
  session: "Session",
  authorization: "Authorization",
  configuration: "Configuration / proposal",
  review: "Command review",
  apply: "Apply request (software)",
  restore: "Restore request (software)",
  physical_command: "Physical command",
  command_refusal: "Command refusal",
  restoration: "Restoration",
  acquisition: "Acquisition hold",
  recovery: "Recovery",
  observed_state: "Observed inverter state",
  fault: "Observed fault",
  warning: "Warning",
  other: "Other audit event",
};
const FALLBACK_RESULT_LABELS = {
  verified: "Verified",
  failed: "Failed",
  rejected: "Rejected / refused",
  unverified: "Unverified / uncertain",
  warning: "Warning",
  info: "Informational",
};

const state = {
  initialized: false,
  deviceId: null,
  page: 1,
  payload: null,
  loading: false,
  sequence: 0,
  controller: null,
  expanded: new Set(),
  timer: null,
  devicesLoaded: false,
  deviceNames: new Map(),
};

const el = id => document.getElementById(id);
const drawer = () => document.querySelector('[data-drawer="activity"]');

function localTimezone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "local timezone";
}
function pad2(value) { return String(value).padStart(2, "0"); }
function localTimeText(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return String(value);
  return `${date.toLocaleString(undefined, {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  })} ${localTimezone()}`;
}
function utcText(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return String(value);
  return date.toISOString();
}
function parseLocalInput(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(String(value || ""));
  if (!match) return null;
  const [, year, month, day, hour, minute, second = "0"] = match;
  const date = new Date(Number(year), Number(month) - 1, Number(day),
    Number(hour), Number(minute), Number(second), 0);
  if (date.getFullYear() !== Number(year) ||
      date.getMonth() !== Number(month) - 1 ||
      date.getDate() !== Number(day) ||
      date.getHours() !== Number(hour) ||
      date.getMinutes() !== Number(minute) ||
      date.getSeconds() !== Number(second)) return null;
  return date;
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
function status(message, tone = "") {
  const node = el("activity-status");
  if (!node) return;
  node.textContent = message || "";
  node.dataset.tone = tone;
}

function populateDeviceOptions(devices) {
  const select = el("activity-device");
  if (!select) return;
  const previous = select.value || state.deviceId || "all";
  select.replaceChildren();
  const all = document.createElement("option");
  all.value = "all";
  all.textContent = "All devices (combined)";
  select.append(all);
  const list = devices || [];
  for (const device of list) {
    if (!device?.id) continue;
    state.deviceNames.set(device.id, device.name || device.id);
    const option = document.createElement("option");
    option.value = device.id;
    option.textContent = device.name || device.id;
    select.append(option);
  }
  select.value = list.some(item => item?.id === previous) ? previous : "all";
}

async function ensureDeviceOptions() {
  if (state.devicesLoaded) return;
  const select = el("activity-device");
  if (select && select.options.length > 1) {
    for (const option of select.options) {
      if (option.value !== "all") state.deviceNames.set(option.value, option.textContent);
    }
    state.devicesLoaded = true;
    return;
  }
  try {
    const result = await registry();
    populateDeviceOptions(result.devices || []);
    state.devicesLoaded = true;
  } catch (error) {
    // The Activity Log API response also publishes its device list; leave the
    // combined option usable if the registry request is unavailable.
  }
}

function populateSelect(selectId, entries, placeholder) {
  const select = el(selectId);
  if (!select) return;
  const selected = select.value;
  select.replaceChildren();
  const first = document.createElement("option");
  first.value = "";
  first.textContent = placeholder;
  select.append(first);
  for (const [value, label] of entries) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.append(option);
  }
  if (entries.some(([value]) => value === selected)) select.value = selected;
}

function formatSessionLabel(session) {
  const device = session.device_name || session.device_id || "";
  const started = localTimeText(session.started_at);
  const experiment = session.experiment_id ? ` · ${session.experiment_id}` : "";
  const finished = session.finished_at ? "" : " · active/unfinished";
  return `${device} · ${started} · ${session.status || "unknown"}${finished}${experiment}`;
}

function updateFacets(payload) {
  const facets = payload.facets || {};
  populateDeviceOptions(payload.devices || []);
  const selectDevice = el("activity-device");
  if (selectDevice) {
    if (state.deviceId && (state.deviceId === "all" ||
        (payload.devices || []).some(item => item.id === state.deviceId))) {
      selectDevice.value = state.deviceId;
    } else if (selectDevice.options.length) {
      state.deviceId = selectDevice.value;
    }
  }
  const categoryLabels = facets.category_labels || FALLBACK_CATEGORY_LABELS;
  const categoryEntries = Object.entries(facets.categories || {}).map(
    ([key, count]) => [key, `${categoryLabels[key] || key.replaceAll("_", " ")} (${count})`]);
  const knownCategories = new Set(categoryEntries.map(([key]) => key));
  for (const [key, label] of Object.entries(categoryLabels)) {
    if (!knownCategories.has(key) && (facets.categories || {})[key] === undefined) {
      // Do not add zero-count categories: options reflect the scoped history.
    }
  }
  populateSelect("activity-category", categoryEntries, "All categories");
  const resultLabels = facets.result_labels || FALLBACK_RESULT_LABELS;
  const resultEntries = Object.entries(facets.results || {}).map(
    ([key, count]) => [key, `${resultLabels[key] || key} (${count})`]);
  populateSelect("activity-result", resultEntries, "All results");
  const sessionEntries = (facets.sessions || []).map(session =>
    [session.session_id, formatSessionLabel(session)]);
  populateSelect("activity-session", sessionEntries, "All sessions");
}

function buildParams(options = {}) {
  const params = {page: String(state.page), page_size: String(PAGE_SIZE), order: "desc"};
  const device = el("activity-device")?.value || state.deviceId || "all";
  if (device && device !== "all") params.device = device;
  const category = el("activity-category")?.value;
  if (category) params.category = category;
  const session = el("activity-session")?.value;
  if (session) params.session_id = session;
  const result = el("activity-result")?.value;
  if (result) params.result = result;
  const startValue = el("activity-start")?.value;
  const endValue = el("activity-end")?.value;
  if (startValue) {
    const start = parseLocalInput(startValue);
    if (!start) throw new Error("From time is not a valid local date/time");
    params.start = start.toISOString();
  }
  if (endValue) {
    const end = parseLocalInput(endValue);
    if (!end) throw new Error("To time is not a valid local date/time");
    params.end = end.toISOString();
  }
  if (params.start && params.end && Date.parse(params.start) > Date.parse(params.end))
    throw new Error("From time must not be later than To time");
  if (options.format) params.format = options.format;
  return params;
}

function detailRow(dl, label, value) {
  if (value === undefined || value === null || value === "") return;
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  if (value instanceof Node) dd.append(value);
  else if (typeof value === "object") dd.textContent = formatJson(value);
  else dd.textContent = String(value);
  dl.append(dt, dd);
}
function preBlock(value, className = "activity-pre") {
  const pre = document.createElement("pre");
  pre.className = className;
  pre.textContent = typeof value === "string" ? value : formatJson(value);
  return pre;
}
function detailsSection(title, content) {
  const details = document.createElement("details");
  details.className = "activity-nested-details";
  const summary = document.createElement("summary");
  summary.textContent = title;
  details.append(summary);
  if (content instanceof Node) details.append(content);
  else details.append(preBlock(content));
  return details;
}
function badge(text, className) {
  const span = document.createElement("span");
  span.className = `activity-badge ${className || ""}`.trim();
  span.textContent = text;
  return span;
}
function changeSummary(event) {
  const changes = Array.isArray(event.changes) ? event.changes : [];
  if (changes.length) {
    return changes.map(item => {
      const field = String(item.field || "value").replaceAll("_", " ");
      const oldValue = item.old === null || item.old === undefined ? "—" : compact(item.old);
      const newValue = item.new === null || item.new === undefined ? "—" : compact(item.new);
      return `${field}: ${oldValue} → ${newValue}`;
    }).join(" · ");
  }
  if (event.old_values != null || event.new_values != null) {
    return `${compact(event.old_values)} → ${compact(event.new_values)}`;
  }
  return "";
}

function renderEventDetails(event) {
  const details = document.createElement("details");
  details.className = "activity-event-details";
  details.dataset.activityDetails = event.activity_id;
  details.open = state.expanded.has(event.activity_id);
  details.addEventListener("toggle", () => {
    if (details.open) state.expanded.add(event.activity_id);
    else state.expanded.delete(event.activity_id);
  });
  const summary = document.createElement("summary");
  summary.textContent = "Technical details, raw words and audit evidence";
  details.append(summary);
  const content = document.createElement("div");
  content.className = "activity-details-content";
  const dl = document.createElement("dl");
  dl.className = "activity-detail-list";
  detailRow(dl, "Timestamp (local browser time)", localTimeText(event.created_at));
  detailRow(dl, "Timestamp (UTC, exact)", utcText(event.created_at));
  detailRow(dl, "Local timezone", localTimezone());
  detailRow(dl, "Activity ID", event.activity_id);
  detailRow(dl, "View / layer", `${event.event_class_label || event.event_class} · ${event.layer_label || event.layer}`);
  detailRow(dl, "Category / result", `${event.category_label || event.category} · ${event.result_label || event.result}`);
  detailRow(dl, "Event type", event.event_type);
  detailRow(dl, "Label", event.label);
  detailRow(dl, "Device", `${event.device_name || event.device_id} (${event.device_id})`);
  detailRow(dl, "Session", event.session_id);
  detailRow(dl, "Session status", event.session_status);
  detailRow(dl, "Session started (local)", localTimeText(event.session_started_at));
  detailRow(dl, "Session started (UTC)", event.session_started_at);
  detailRow(dl, "Session finished (local)", localTimeText(event.session_finished_at));
  detailRow(dl, "Session finished (UTC)", event.session_finished_at);
  detailRow(dl, "Operator", event.operator);
  detailRow(dl, "Firmware", event.firmware);
  detailRow(dl, "Experiment", event.experiment_id);
  detailRow(dl, "Physical transmission", event.physical_transmission ? "true" : "false");
  detailRow(dl, "Command type", event.command_type);
  detailRow(dl, "Register", event.register_hex ? `${event.register_hex} · address ${event.register_address ?? "—"} · width ${event.register_width ?? "—"} · FC ${event.function_code ?? "—"}` : null);
  detailRow(dl, "Old values", event.old_values);
  detailRow(dl, "New values", event.new_values);
  detailRow(dl, "Changes", changeSummary(event));
  detailRow(dl, "Raw encoded words", event.raw_encoded_words?.length ? event.raw_encoded_words : null);
  detailRow(dl, "Raw readback words", event.raw_words?.length ? event.raw_words : null);
  detailRow(dl, "Readback match", event.readback_match === null || event.readback_match === undefined ? null : String(event.readback_match));
  detailRow(dl, "Modbus acknowledged", event.modbus_acknowledged === null || event.modbus_acknowledged === undefined ? null : String(event.modbus_acknowledged));
  detailRow(dl, "Modbus exception code", event.modbus_exception_code === null || event.modbus_exception_code === undefined ? null : `0x${Number(event.modbus_exception_code).toString(16).toUpperCase().padStart(2, "0")} (${event.modbus_exception_code})`);
  detailRow(dl, "Warnings", event.warnings?.length ? event.warnings : null);
  detailRow(dl, "Blockers / refusal codes", event.blockers?.length ? event.blockers : null);
  detailRow(dl, "Summary", event.summary);
  detailRow(dl, "Source audit identity", `${event.source_table} · id ${event.source_id} · sequence ${event.sequence ?? "—"} · chain ${event.audit_chain}`);
  detailRow(dl, "Entry hash (original)", event.entry_hash || "— (physical command row; see related audit event hashes)");
  detailRow(dl, "Previous hash (original)", event.previous_hash || "—");
  if (event.audit_event_hashes?.length) {
    detailRow(dl, "Related audit hashes", event.audit_event_hashes);
  }
  content.append(dl);

  const eventDetails = event.details || {};
  if (eventDetails.execution_timing) {
    content.append(detailsSection("Backend execution timing", eventDetails.execution_timing));
  }
  const transmission = eventDetails.transmission || eventDetails.modbus_acknowledgement;
  if (transmission && typeof transmission === "object") {
    const box = document.createElement("div");
    box.className = "activity-detail-grid";
    const tdl = document.createElement("dl");
    tdl.className = "activity-detail-list";
    const tx = eventDetails.transmission || {};
    detailRow(tdl, "Modbus outcome", tx.outcome || tx.request_status);
    detailRow(tdl, "Modbus acknowledgement", tx.write_acknowledged);
    detailRow(tdl, "Gateway/communication outcome", tx.communication_outcome || tx.request_status);
    detailRow(tdl, "Request status", tx.request_status);
    detailRow(tdl, "Exception code", tx.modbus_exception_code);
    detailRow(tdl, "Exception category", tx.error_category);
    detailRow(tdl, "Exception message", tx.error_message);
    detailRow(tdl, "Raw request hex", tx.raw_request_hex);
    detailRow(tdl, "Raw response hex", tx.raw_response_hex);
    detailRow(tdl, "Outcome unknown", tx.outcome_unknown);
    detailRow(tdl, "No automatic retry", tx.no_automatic_retry);
    detailRow(tdl, "Readback match (transmission)", tx.readback_match);
    detailRow(tdl, "Readback raw words (transmission)", tx.readback_raw_words);
    detailRow(tdl, "Serial", tx.serial_parameters);
    detailRow(tdl, "Timing", tx.timing || eventDetails.timing);
    if (tdl.children.length) {
      box.append(tdl);
      content.append(box);
    }
  }
  const readback = eventDetails.readback;
  if (readback && typeof readback === "object" && Object.keys(readback).length) {
    content.append(detailsSection("Immediate readback / verification evidence", readback));
  }
  if (eventDetails.verification_record) {
    content.append(detailsSection("Verification record", eventDetails.verification_record));
  }
  if (eventDetails.electrical_before || eventDetails.electrical_after) {
    const electrical = {
      before: eventDetails.electrical_before,
      after: eventDetails.electrical_after,
    };
    content.append(detailsSection("Electrical snapshots around command", electrical));
  }
  if (eventDetails.restoration_action || eventDetails.restoration_plan ||
      eventDetails.restoration_steps || eventDetails.restoration_verified !== undefined) {
    content.append(detailsSection("Restoration evidence", {
      restoration_action: eventDetails.restoration_action,
      restoration_plan: eventDetails.restoration_plan,
      restoration_steps: eventDetails.restoration_steps,
      completed_steps: eventDetails.completed_steps,
      restoration_verified: eventDetails.restoration_verified,
      original_values: eventDetails.original_values,
      restored_or_current_values: eventDetails.restored_or_current_values,
    }));
  }
  if (eventDetails.pre_write_readback) {
    content.append(detailsSection("Pre-write readback", eventDetails.pre_write_readback));
  }
  if (eventDetails.related_audit_events?.length) {
    const relatedWrap = document.createElement("div");
    relatedWrap.className = "activity-related-list";
    for (const related of eventDetails.related_audit_events) {
      const relDetails = document.createElement("details");
      relDetails.className = "activity-related-event";
      const relSummary = document.createElement("summary");
      relSummary.textContent = `${related.event_type} · ${localTimeText(related.created_at)} · seq ${related.sequence}`;
      relDetails.append(relSummary);
      const relDl = document.createElement("dl");
      relDl.className = "activity-detail-list";
      detailRow(relDl, "Original event ID", related.event_id);
      detailRow(relDl, "Timestamp UTC", related.created_at);
      detailRow(relDl, "Label", related.display_label || related.summary);
      detailRow(relDl, "Summary", related.summary);
      detailRow(relDl, "Physical transmission", String(related.physical_transmission));
      detailRow(relDl, "Previous hash", related.previous_hash);
      detailRow(relDl, "Entry hash", related.entry_hash);
      relDetails.append(relDl, preBlock(related.payload, "activity-pre activity-raw-payload"));
      relatedWrap.append(relDetails);
    }
    content.append(detailsSection(
      `Related physical audit events folded into this command (${eventDetails.related_audit_events.length})`,
      relatedWrap));
  }
  if (event.payload && Object.keys(event.payload).length) {
    content.append(detailsSection("Original raw audit payload JSON", event.payload));
  }
  details.append(content);
  return details;
}

function renderEvent(event) {
  const article = document.createElement("article");
  article.className = "activity-event";
  article.dataset.activityId = event.activity_id;
  article.dataset.eventClass = event.event_class || "";
  article.dataset.category = event.category || "";
  article.dataset.result = event.result || "";
  article.dataset.eventType = event.event_type || "";
  article.dataset.sessionId = event.session_id || "";
  article.dataset.deviceId = event.device_id || "";
  article.dataset.physicalTransmission = String(Boolean(event.physical_transmission));
  if (event.register_hex) article.dataset.registerHex = event.register_hex;

  const head = document.createElement("div");
  head.className = "activity-event-head";
  const time = document.createElement("time");
  time.className = "activity-event-time";
  time.dateTime = utcText(event.created_at);
  time.textContent = localTimeText(event.created_at);
  time.title = `UTC ${utcText(event.created_at)}`;
  head.append(time);
  head.append(badge(event.event_class_label || event.event_class,
    `activity-kind-${event.event_class || "other"}`));
  head.append(badge(event.category_label || event.category, "activity-category-badge"));
  head.append(badge(event.result_label || event.result,
    `activity-result-${event.result || "info"}`));
  if (event.physical_transmission) {
    head.append(badge("Physical transmission", "activity-transmission-badge"));
  }
  article.append(head);

  const title = document.createElement("div");
  title.className = "activity-event-title";
  const strong = document.createElement("strong");
  strong.textContent = event.label || event.event_type || "Activity event";
  title.append(strong);
  const device = document.createElement("span");
  device.className = "activity-event-device";
  device.textContent = event.device_name || event.device_id || "";
  title.append(device);
  article.append(title);

  const summary = document.createElement("p");
  summary.className = "activity-event-summary";
  summary.textContent = event.summary || "";
  article.append(summary);

  const facts = [];
  if (event.register_hex) {
    facts.push(`${event.register_hex}${event.register_width != null ? `/${event.register_width}` : ""}` +
      (event.function_code != null ? ` · FC${event.function_code}` : ""));
  }
  const change = changeSummary(event);
  if (change) facts.push(change);
  if (event.raw_words?.length) facts.push(`readback raw words [${event.raw_words.join(", ")}]`);
  if (event.readback_match === true) facts.push("readback match true");
  if (event.readback_match === false) facts.push("readback mismatch");
  if (event.result === "failed") facts.push("transmission failed");
  if (event.result === "unverified" && event.physical_transmission) facts.push("outcome/readback unverified");
  if (event.session_status) facts.push(`session ${event.session_status}`);
  if (event.session_id) facts.push(`session ${String(event.session_id).slice(0, 8)}`);
  if (facts.length) {
    const meta = document.createElement("div");
    meta.className = "activity-event-facts";
    meta.textContent = facts.join(" · ");
    article.append(meta);
  }

  article.append(renderEventDetails(event));

  const actions = document.createElement("div");
  actions.className = "activity-event-actions";
  const historyButton = document.createElement("button");
  historyButton.type = "button";
  historyButton.className = "activity-history-link";
  historyButton.textContent = "Open measurement history at this time";
  const measurement = event.measurement_history || {};
  historyButton.disabled = !measurement.available;
  historyButton.title = measurement.available
    ? `Open persisted measurement history around ${utcText(event.created_at)} (${measurement.window_seconds || 300} s window); read-only`
    : "No stored measurement window is available near this event timestamp";
  if (measurement.available) {
    historyButton.addEventListener("click", () => {
      const closeButton = drawer()?.querySelector("header [data-close]");
      closeButton?.click();
      window.dispatchEvent(new CustomEvent("ari:open-history", {
        detail: {
          deviceId: event.device_id,
          timestamp: event.created_at,
          windowSeconds: measurement.window_seconds || 300,
          activityId: event.activity_id,
        },
      }));
    });
  }
  actions.append(historyButton);
  article.append(actions);
  return article;
}

function renderSessionSummary(payload) {
  const sessionId = el("activity-session")?.value;
  if (!sessionId) return null;
  const facet = (payload.facets?.sessions || []).find(item => item.session_id === sessionId);
  if (!facet) return null;
  const node = document.createElement("div");
  node.className = "activity-session-summary";
  node.dataset.sessionStatus = facet.status || "";
  const title = document.createElement("strong");
  title.textContent = `Session ${facet.session_id}`;
  const text = document.createElement("span");
  text.textContent = `${facet.device_name || facet.device_id} · status ${facet.status || "unknown"} · ` +
    `started ${localTimeText(facet.started_at)} · finished ${localTimeText(facet.finished_at)} · ` +
    `${facet.physical_command_count} physical command(s), ` +
    `${facet.verified_physical_command_count} verified · ` +
    `${facet.rejected_event_count} rejected event(s)` +
    (facet.experiment_id ? ` · ${facet.experiment_id}` : "");
  node.append(title, text);
  return node;
}

function renderPayload(payload) {
  const body = el("activity-body");
  if (!body) return;
  const events = payload.events || [];
  body.replaceChildren();
  const sessionSummary = renderSessionSummary(payload);
  if (sessionSummary) body.append(sessionSummary);
  const notice = document.createElement("p");
  notice.className = "activity-readonly-note";
  notice.textContent = "Read-only persisted history. Original audit identities and hash chains are preserved; " +
    "physical commands, software events and independently observed states are separated. " +
    "Opening, filtering and exporting never transmit to or write to a device.";
  body.append(notice);
  if (!events.length) {
    const empty = document.createElement("p");
    empty.className = "activity-empty";
    empty.textContent = "No persisted activity matches the current filters.";
    body.append(empty);
  } else {
    const list = document.createElement("div");
    list.className = "activity-list";
    for (const event of events) list.append(renderEvent(event));
    body.append(list);
  }
  const total = payload.pagination?.total ?? payload.total ?? 0;
  const page = payload.pagination?.page ?? payload.page ?? 1;
  const pages = payload.pagination?.total_pages ?? payload.total_pages ?? 0;
  const pageInfo = el("activity-page-info");
  if (pageInfo) pageInfo.textContent =
    `${total} event${total === 1 ? "" : "s"} · page ${page} of ${pages || 1}`;
  const prev = el("activity-prev");
  const next = el("activity-next");
  if (prev) prev.disabled = !(payload.pagination?.has_previous ?? payload.has_previous);
  if (next) next.disabled = !(payload.pagination?.has_more ?? payload.has_more);
  const summary = el("activity-summary");
  if (summary) summary.textContent = `${total} events · read-only`;
}

async function loadActivity(options = {}) {
  if (state.loading && options.auto) return;
  let params;
  try {
    params = buildParams();
  } catch (error) {
    status(error.message, "error");
    return;
  }
  const sequence = ++state.sequence;
  if (state.controller) state.controller.abort();
  const controller = new AbortController();
  state.controller = controller;
  state.loading = true;
  if (!options.auto) status("Loading persisted read-only activity…");
  try {
    const payload = await activityLog(params, controller.signal);
    if (sequence !== state.sequence) return;
    state.payload = payload;
    state.deviceId = el("activity-device")?.value || state.deviceId || "all";
    updateFacets(payload);
    renderPayload(payload);
    const refreshed = localTimeText(new Date().toISOString());
    const auto = el("activity-auto-refresh")?.checked ? " · auto-refresh 5 s" : " · auto-refresh off";
    status(`${payload.pagination?.total ?? payload.total ?? 0} persisted events · refreshed ${refreshed} · read-only${auto}`,
      "ok");
  } catch (error) {
    if (error?.name === "AbortError") return;
    if (sequence !== state.sequence) return;
    status(`Activity request failed · ${error.message}`, "error");
    const body = el("activity-body");
    if (body && !state.payload) {
      body.replaceChildren();
      const node = document.createElement("p");
      node.className = "activity-empty";
      node.textContent = "Activity history could not be loaded.";
      body.append(node);
    }
  } finally {
    if (sequence === state.sequence) {
      state.loading = false;
      if (state.controller === controller) state.controller = null;
    }
  }
}

function downloadExport(formatName) {
  let params;
  try {
    params = buildParams({format: formatName});
  } catch (error) {
    status(error.message, "error");
    return;
  }
  delete params.page;
  delete params.page_size;
  delete params.order;
  status(`Preparing ${formatName.toUpperCase()} export from persisted records…`);
  activityExport(params).then(({blob, filename}) => {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    status(`${formatName.toUpperCase()} export started · ${filename} · read-only`, "ok");
  }).catch(error => status(`Export failed · ${error.message}`, "error"));
}

function startAutoRefresh() {
  if (state.timer !== null) return;
  state.timer = setInterval(() => {
    const host = drawer();
    if (!host || host.hidden || document.visibilityState === "hidden") return;
    if (!el("activity-auto-refresh")?.checked || state.loading) return;
    loadActivity({auto: true});
  }, AUTO_REFRESH_MS);
}

function setupActivity() {
  if (state.initialized) return;
  state.initialized = true;
  const drawerNode = drawer();
  if (!drawerNode) return;
  el("activity-device")?.addEventListener("change", () => {
    state.deviceId = el("activity-device")?.value || "all";
    state.page = 1;
    loadActivity();
  });
  el("activity-category")?.addEventListener("change", () => { state.page = 1; loadActivity(); });
  el("activity-session")?.addEventListener("change", () => { state.page = 1; loadActivity(); });
  el("activity-result")?.addEventListener("change", () => { state.page = 1; loadActivity(); });
  el("activity-start")?.addEventListener("change", () => { state.page = 1; loadActivity(); });
  el("activity-end")?.addEventListener("change", () => { state.page = 1; loadActivity(); });
  el("activity-refresh")?.addEventListener("click", () => loadActivity());
  el("activity-clear")?.addEventListener("click", () => {
    const select = el("activity-device");
    if (select) select.value = "all";
    for (const id of ["activity-category", "activity-session", "activity-result",
                      "activity-start", "activity-end"]) {
      const node = el(id);
      if (node) node.value = "";
    }
    const auto = el("activity-auto-refresh");
    if (auto) auto.checked = true;
    state.deviceId = "all";
    state.page = 1;
    loadActivity();
  });
  el("activity-auto-refresh")?.addEventListener("change", event => {
    const enabled = Boolean(event.target.checked);
    const node = el("activity-status");
    if (node) {
      const base = node.textContent.replace(/ · auto-refresh (?:5 s|off)$/, "");
      node.textContent = `${base} · auto-refresh ${enabled ? "5 s" : "off"}`;
    }
  });
  el("activity-export-csv")?.addEventListener("click", () => downloadExport("csv"));
  el("activity-export-jsonl")?.addEventListener("click", () => downloadExport("jsonl"));
  el("activity-prev")?.addEventListener("click", () => {
    if (state.page <= 1) return;
    state.page -= 1;
    loadActivity();
  });
  el("activity-next")?.addEventListener("click", () => {
    const pagination = state.payload?.pagination || {};
    if (!pagination.has_more && !state.payload?.has_more) return;
    state.page += 1;
    loadActivity();
  });
  window.addEventListener("ari:selected-device", event => {
    const host = drawer();
    if (!host || host.hidden) return;
    const select = el("activity-device");
    const next = event.detail?.deviceId;
    if (select && next && select.value !== "all" && select.value !== next &&
        [...select.options].some(option => option.value === next)) {
      select.value = next;
      state.deviceId = next;
      state.page = 1;
      loadActivity();
    }
  });
  document.addEventListener("visibilitychange", () => {
    const host = drawer();
    if (!host || host.hidden || document.visibilityState === "hidden") return;
    if (el("activity-auto-refresh")?.checked) loadActivity({auto: true});
  });
  startAutoRefresh();
}

export async function loadActivityDrawer(deviceId, isCurrent = null) {
  setupActivity();
  await ensureDeviceOptions();
  if (isCurrent && !isCurrent()) return;
  const select = el("activity-device");
  if (select) {
    const preferred = deviceId && [...select.options].some(option => option.value === deviceId)
      ? deviceId : "all";
    select.value = preferred;
    state.deviceId = preferred;
  }
  state.page = 1;
  await loadActivity();
}
