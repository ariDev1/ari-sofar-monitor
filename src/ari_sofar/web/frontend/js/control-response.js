// Compact electrical-response chart embedded in the Inverter Control column.
// Reuses the shared time-series renderer, history APIs, channel mappings,
// trend geometry, qualification indicators and control audit events.
import {
  catalogue as queryCatalogue, calculatedSample as queryCalculatedSample,
  controlEvents as queryControlEvents, emonioHistory as queryEmonioHistory,
  sample as querySample, series as querySeries,
} from "./api.js";
import {renderTimeSeriesChart} from "./chart.js";
import {formatValue} from "./formatting.js";
import {state as historyState} from "./history.js";
import {
  FIELDS, PHASES, fieldLabel, isCalculatedHistoryChannel,
  isEstimatedHistoryChannel, seriesColor, seriesFor,
} from "./history-config.js";
import {channelMarker, electricalPresentation, applyElectricalValue,
  activePowerDirection} from "./color-semantics.js";
import {
  applyMeasurementIndicator, measurementIndicator,
  qualificationDescription,
} from "./measurement-presentation.js";
import {onThemeChange} from "./theme.js";

const STORAGE_PREFIX = "ari-sofar.control-response.v1:";
const DEFAULT_RANGE_S = 120;
const RANGES = [30, 60, 120, 300, 600];
const REFRESH_MIN_MS = 4000;
const POLL_MS = 5000;
const RESPONSE_SOURCES = Object.freeze([
  {id: "inverter_ac", short: "Inverter AC", group: "ac", location: "inverter"},
  {id: "grid_pcc", short: "Grid PCC", group: "ac", location: "pcc"},
  {id: "load", short: "AC LOAD / EPS", group: "load", location: "inverter"},
  {id: "battery", short: "Battery", group: "battery", location: "inverter"},
  {id: "pv", short: "DC input", group: "pv", location: "inverter"},
  {id: "internal", short: "Internal", group: "internal", location: "inverter"},
  {id: "emonio", short: "Emonio P3 (independent)", group: "emonio",
    location: "emonio", independent: true},
]);
const EMONIO_FIELDS = Object.freeze(["P", "Q", "U", "I", "S", "PF"]);
const EMONIO_CHANNEL_SUFFIX = Object.freeze({
  P: "active_power_w", Q: "reactive_power_var", U: "voltage_v",
  I: "current_a", S: "apparent_power_va", PF: "power_factor",
});
const DEFAULT_CHANNELS = Object.freeze([
  {source: "battery", field: "P", phase: "total"},
  {source: "grid_pcc", field: "P", phase: "total"},
  {source: "pv", field: "P", phase: "total"},
]);
const UNIT_BY_FIELD = Object.freeze({
  P: "W", Q: "var", Q_EST: "var", U: "V", I: "A", S: "VA", N: "var",
  PF: "p.u.", f: "Hz", SOC: "%", SOH: "%", TEMP: "°C",
  BUS: "V", STATE: "code",
});
const FIELD_NAMES = Object.freeze({
  P: "power", Q: "reactive power", Q_EST: "|Q| estimate", U: "voltage",
  I: "current", S: "apparent power", N: "non-active power",
  PF: "power factor", f: "frequency", SOC: "state of charge",
  SOH: "state of health", TEMP: "temperature",
  BUS: "DC bus voltage", STATE: "operating state",
});
const CHANGE_LABELS = Object.freeze({
  energy_storage_mode: ["Mode", ""],
  gdes_w: ["Gdes", " W"], blo_w: ["Blo", " W"], bup_w: ["Bup", " W"],
  allowed_feed_in_w: ["Allowed feed-in", " W"],
  allowed_grid_import_w: ["Allowed grid import", " W"],
  power_control_flags: ["flags", " raw"],
  active_export_limit_raw: ["Export limit", " raw"],
  active_import_limit_raw: ["Import limit", " raw"],
  reactive_power_setpoint_raw: ["Reactive Q", " raw"],
  power_factor_setpoint_raw: ["Power factor", " raw"],
  unbalanced_support: ["Unbalanced support", ""],
  remote_on_off: ["Remote on/off", ""],
  feed_in_limitation_mode: ["Feed-in mode", ""],
  feed_in_power_limit_w: ["Feed-in power", " W"],
});
const definitionsCache = new Map();
let globalListenersInstalled = false;

const node = (tag, attrs = {}, text = null) => {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") element.className = value;
    else if (key === "text") element.textContent = value;
    else if (key === "dataset") Object.assign(element.dataset, value);
    else element.setAttribute(key, String(value));
  }
  if (text !== null && text !== undefined) element.textContent = String(text);
  return element;
};

const text = (nodeValue, value) => {
  const next = value === null || value === undefined ? "" : String(value);
  if (nodeValue && nodeValue.textContent !== next) nodeValue.textContent = next;
};

const sourceById = id => RESPONSE_SOURCES.find(item => item.id === id) || null;
const descriptorKey = item => `${item.source}|${item.field}|${item.phase}`;
const isEmonioSource = source => Boolean(source && source.id === "emonio");
function emonioChannel(field, phase) {
  const suffix = EMONIO_CHANNEL_SUFFIX[field];
  return suffix ? `emonio_${phase}_${suffix}` : null;
}
function seriesForSource(source, field, available) {
  if (isEmonioSource(source)) {
    if (!EMONIO_FIELDS.includes(field)) return [];
    return PHASES.map(phase => ({
      phase, field, channel: emonioChannel(field, phase), independent: true,
    })).filter(item => item.channel);
  }
  return seriesFor(source.group, source.location, field, available);
}
function allowedFieldsForSource(source) {
  return isEmonioSource(source) ? EMONIO_FIELDS : (FIELDS[source.group] || []);
}

function unitFor(field) {
  return UNIT_BY_FIELD[field] || "";
}

function phaseText(source, phase) {
  if (source.id === "pv") return phase === "total" ? "Total" :
    phase === "l1" ? "PV1" : phase === "l2" ? "PV2" : "—";
  if (source.group === "battery" || source.group === "internal") return "";
  return phase === "total" ? "Total" : phase.toUpperCase();
}

function descriptorLabel(descriptor) {
  const source = sourceById(descriptor.source);
  if (!source) return descriptor.field;
  const base = `${source.short} · ${FIELD_NAMES[descriptor.field] || fieldLabel(descriptor.field)}`;
  const phase = phaseText(source, descriptor.phase);
  return phase ? `${base} · ${phase}` : base;
}

function responseColorKey(name) {
  return getComputedStyle(document.documentElement)
    .getPropertyValue(name).trim();
}

function colorPalette() {
  // Non-conflicting channel-identity palette only: cyan/violet/magenta/neutral.
  // Directional red/green, reactive amber and operational status tokens are
  // never used as permanent chart channel identities.
  const values = ["--phase-a", "--phase-b", "--phase-c", "--phase-t"]
    .map(responseColorKey).filter(Boolean);
  return values.length ? values : ["currentColor"];
}

function colourEntries(entries) {
  const used = new Set();
  const palette = colorPalette();
  entries.forEach((entry, index) => {
    const source = entry.source;
    const base = seriesColor(isEmonioSource(source) ? "ac" : source.group,
      entry.descriptor.field, entry.descriptor.phase, entry.channel || "");
    let color = base || palette[0];
    if (used.has(color)) {
      color = palette.find(value => !used.has(value)) ||
        palette[index % palette.length];
    }
    used.add(color);
    entry.color = color;
    entry.marker = channelMarker(entry.descriptor.phase,
      isEmonioSource(source) ? "ac" : source.group);
    entry.colorClass = `response-${index}`;
  });
}

function styleChannelDot(dot, entry) {
  dot.dataset.marker = entry.marker;
  if (entry.marker === "ring") {
    dot.style.background = "transparent";
    dot.style.borderColor = entry.color;
    dot.style.borderWidth = "2px";
  } else {
    dot.style.background = entry.color;
    dot.style.borderColor = entry.color;
  }
  if (entry.marker === "square" || entry.marker === "diamond") {
    dot.style.borderRadius = "0";
  }
  if (entry.marker === "diamond") dot.style.transform = "rotate(45deg)";
}

export const responseState = {
  mounted: false, active: false, deviceId: null, elements: null,
  definitions: new Set(), definitionsLoaded: false, loadGeneration: 0,
  channels: [], range: DEFAULT_RANGE_S, follow: true, paused: false,
  end: null, layerSamples: true, layerTrace: true, layerTrend: false,
  trendWindow: 15, trendMethod: "mean", yBounds: {}, selected: null,
  selectedKey: null, selectedDetails: null, selectionGeneration: 0,
  pages: new Map(), failures: new Map(), eventsByKey: new Map(),
  eventsLoaded: false, eventsWindowKey: null, recentEvents: [],
  controller: null, fetchGeneration: 0, lastRefreshAt: 0, pollTimer: null,
  renderFrame: null, renderSignature: "", status: "",
  emonioStatus: null, emonioWarning: "",
  plotUnits: [], plotNodes: new Map(), configInitialized: false,
  resizeObserver: null, partial: false, lastError: null,
};

function storageKey(deviceId) {
  return `${STORAGE_PREFIX}${deviceId}`;
}

function normalizeChannel(item) {
  if (!item || typeof item !== "object") return null;
  const source = sourceById(item.source);
  if (!source || !allowedFieldsForSource(source).includes(item.field) ||
      !PHASES.includes(item.phase)) return null;
  return {source: source.id, field: item.field, phase: item.phase};
}

function readPreferences(deviceId) {
  try {
    const raw = localStorage.getItem(storageKey(deviceId));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const channels = Array.isArray(parsed.channels) ?
      [...new Map(parsed.channels.map(normalizeChannel)
        .filter(Boolean).map(item => [descriptorKey(item), item])).values()] : null;
    const range = RANGES.includes(Number(parsed.range)) ?
      Number(parsed.range) : DEFAULT_RANGE_S;
    const yBounds = {};
    if (parsed.yBounds && typeof parsed.yBounds === "object") {
      for (const [unit, value] of Object.entries(parsed.yBounds)) {
        if (!value || typeof value !== "object") continue;
        const min = value.min === "" || value.min == null ? null : Number(value.min);
        const max = value.max === "" || value.max == null ? null : Number(value.max);
        if ((min === null || Number.isFinite(min)) &&
            (max === null || Number.isFinite(max)) &&
            (min === null || max === null || min < max)) {
          yBounds[unit] = {min, max};
        }
      }
    }
    return {
      channels,
      range,
      layerSamples: parsed.layerSamples !== false,
      layerTrace: parsed.layerTrace !== false,
      layerTrend: parsed.layerTrend === true,
      trendWindow: [5, 15, 30, 60].includes(Number(parsed.trendWindow)) ?
        Number(parsed.trendWindow) : 15,
      trendMethod: ["mean", "median"].includes(parsed.trendMethod) ?
        parsed.trendMethod : "mean",
      cardOpen: parsed.cardOpen !== false,
      configOpen: parsed.configOpen === true,
      yBounds,
    };
  } catch (error) {
    return null;
  }
}

function savePreferences() {
  if (!responseState.deviceId) return;
  try {
    localStorage.setItem(storageKey(responseState.deviceId), JSON.stringify({
      version: 1,
      channels: responseState.channels,
      range: responseState.range,
      layerSamples: responseState.layerSamples,
      layerTrace: responseState.layerTrace,
      layerTrend: responseState.layerTrend,
      trendWindow: responseState.trendWindow,
      trendMethod: responseState.trendMethod,
      yBounds: responseState.yBounds,
      cardOpen: responseState.elements?.card?.open !== false,
      configOpen: responseState.elements?.config?.open === true,
    }));
  } catch (error) {
    // Preferences are a browser convenience; chart operation never depends on storage.
  }
}

function resolvedChannels() {
  const entries = [];
  for (const descriptor of responseState.channels) {
    const source = sourceById(descriptor.source);
    if (!source) continue;
    const matches = seriesForSource(source, descriptor.field,
      responseState.definitions);
    const found = matches.find(item => item.phase === descriptor.phase) || null;
    const channel = found?.channel || null;
    const entry = {
      descriptor,
      key: descriptorKey(descriptor),
      source,
      channel,
      available: Boolean(channel),
      label: descriptorLabel(descriptor),
      unit: unitFor(descriptor.field),
      marker: channelMarker(descriptor.phase, source.group),
    };
    entries.push(entry);
  }
  colourEntries(entries);
  return entries;
}

function defaultChannelsForDevice() {
  const available = responseState.definitions;
  const preferred = DEFAULT_CHANNELS.filter(item => {
    const source = sourceById(item.source);
    return source && seriesForSource(source, item.field, available)
      .some(series => series.phase === item.phase);
  });
  if (preferred.length) return preferred.map(item => ({...item}));
  const fallback = [];
  for (const source of RESPONSE_SOURCES) {
    if (isEmonioSource(source)) continue;
    for (const field of FIELDS[source.group]) {
      if (field !== "P") continue;
      const series = seriesForSource(source, field, available);
      const total = series.find(item => item.phase === "total") || series[0];
      if (total) {
        fallback.push({source: source.id, field, phase: total.phase});
        break;
      }
    }
    if (fallback.length >= 3) break;
  }
  return fallback.length ? fallback : [{...DEFAULT_CHANNELS[0]}];
}

function loadDefinitions(deviceId) {
  if (!definitionsCache.has(deviceId)) {
    definitionsCache.set(deviceId, queryCatalogue(deviceId)
      .then(payload => new Set((payload.definitions || [])
        .map(item => item?.id).filter(Boolean)))
      .catch(error => {
        definitionsCache.delete(deviceId);
        throw error;
      }));
  }
  return definitionsCache.get(deviceId);
}

function mergeEvents(incoming) {
  if (!Array.isArray(incoming)) return false;
  let changed = false;
  for (const event of incoming) {
    if (!event) continue;
    const key = `${event.event_chain || ""}:${event.event_id ?? ""}`;
    if (!key || key === ":") continue;
    const existing = responseState.eventsByKey.get(key);
    if (!existing || existing !== event) {
      responseState.eventsByKey.set(key, event);
      changed = true;
    }
  }
  if (responseState.eventsByKey.size > 600) {
    const sorted = [...responseState.eventsByKey.entries()]
      .sort((a, b) => Date.parse(a[1].created_at || "") -
        Date.parse(b[1].created_at || ""));
    responseState.eventsByKey = new Map(sorted.slice(-600));
  }
  return changed;
}

function changeLabel(changes) {
  const parts = [];
  for (const [field, value] of Object.entries(changes || {})) {
    const [label, suffix] = CHANGE_LABELS[field] ||
      [field.replaceAll("_", " "), ""];
    const from = value?.from ?? value?.original ?? value?.old;
    const to = value?.to ?? value?.proposed ?? value?.new;
    parts.push(`${label} ${from ?? "—"} → ${to ?? "—"}${suffix}`);
  }
  return parts.join(", ");
}

function classifyResponseEvent(event) {
  if (!event || !event.created_at) return null;
  const at = Date.parse(event.created_at);
  if (!Number.isFinite(at)) return null;
  const type = event.event_type || "";
  const payload = event.payload || {};
  const base = {
    at, eventId: `${event.event_chain || ""}:${event.event_id ?? ""}`,
    eventType: type, action: payload.action || "",
    parameterChange: false,
  };
  if (type === "physical_command_completed") {
    const readback = payload.readback || {};
    const changes = payload.parameter_changes || {};
    const transmitted = event.physical_transmission === true ||
      payload.physical_transmission === true;
    const status = String(payload.status || "");
    if (transmitted && payload.write_acknowledged === true &&
        readback.match === true && Object.keys(changes).length) {
      const change = changeLabel(changes);
      return {
        ...base,
        state: "verified", parameterChange: true,
        label: `${payload.action === "restore" ? "Restore · " : ""}${change}`,
        summary: payload.summary || change,
      };
    }
    if (payload.outcome_unknown === true ||
        /OUTCOME_UNKNOWN|UNCERTAIN/.test(status)) {
      return {
        ...base, state: "uncertain",
        label: "Uncertain · verification required",
        summary: payload.summary || payload.error_message || status,
      };
    }
    if (readback.match === false || /MISMATCH|FAIL|ERROR/.test(status) ||
        payload.error_category) {
      return {
        ...base, state: "failed",
        label: `Failed${payload.register_hex ? ` · ${payload.register_hex}` : ""}`,
        summary: payload.summary || payload.error_message || status,
      };
    }
    if (transmitted) {
      return {
        ...base, state: "unverified",
        label: `Unverified${payload.register_hex ? ` · ${payload.register_hex}` : ""}`,
        summary: payload.summary || status || "Readback not verified",
      };
    }
    return null;
  }
  if (type === "physical_command_refused") {
    return {
      ...base, state: "refused", label: "Command refused",
      summary: payload.summary || payload.error_category || "No write transmitted",
    };
  }
  if (type === "interactive_control_apply_requested" ||
      type === "interactive_control_restore_requested") {
    const status = String(payload.status || "");
    const isRestore = type.includes("restore");
    if (/REFUSED|rejected/i.test(`${status} ${payload.result_classification || ""}`)) {
      return {
        ...base, state: "refused",
        label: isRestore ? "Restoration refused" : "Command refused",
        summary: payload.error_category || payload.summary || status || "No write transmitted",
      };
    }
    if (payload.executed === true ||
        /PHYSICAL_WRITE|PHYSICAL_RESTORATION|ALREADY_ORIGINAL/i.test(status)) {
      const change = changeLabel(payload.changes || {});
      return {
        ...base, state: "requested", parameterChange: false,
        label: isRestore ? "Restore requested"
          : `Requested${change ? ` · ${change}` : ""}`,
        summary: payload.summary || status ||
          (isRestore ? "Restore requested" : "Apply requested"),
      };
    }
  }
  return null;
}

function eventsInWindow(start, end) {
  const events = [];
  for (const event of responseState.eventsByKey.values()) {
    const classified = classifyResponseEvent(event);
    if (classified && classified.at >= start && classified.at <= end) {
      events.push(classified);
    }
  }
  return events.sort((a, b) => a.at - b.at || a.eventId.localeCompare(b.eventId));
}

function sampleIdentity(channel, sample) {
  return `${channel}|${sample.measurement_id ?? ""}|${sample.block_id ?? ""}|` +
    `${sample.cycles ?? sample.cycle_id ?? ""}|${sample.response_received_at ?? ""}|` +
    `${sample.value ?? ""}`;
}

function seriesMeta(entry, samples) {
  const sample = samples.at(-1) || null;
  if (sample) return sample;
  if (!entry.available) return {unavailable: true};
  const channel = entry.channel || "";
  return {
    source: "historical",
    calculated: isCalculatedHistoryChannel(channel) &&
      !channel.startsWith("pcc_voltage_estimated_"),
    calculation_origin: channel.startsWith("pcc_voltage_estimated_") ?
      "estimated" : "calculated",
    estimated: isEstimatedHistoryChannel(channel),
  };
}

function indicatorFor(entry, samples) {
  return measurementIndicator(seriesMeta(entry, samples));
}

function renderSummary(entries, events) {
  const el = responseState.elements;
  if (!el) return;
  const channelCount = entries.length;
  const units = [...new Set(entries.filter(item => item.available)
    .map(item => item.unit))];
  const mode = responseState.paused ? "Paused" :
    responseState.follow ? "Live" : "Historical";
  const rangeLabel = responseState.range >= 60 ?
    `${responseState.range / 60} min` : `${responseState.range} s`;
  text(el.summaryStatus,
    `${mode} · ${rangeLabel} · ${channelCount} channel${channelCount === 1 ? "" : "s"}` +
    (units.length ? ` · ${units.join(" + ")}` : ""));
  text(el.configSummary, `Channels & axes · ${channelCount}`);
  const verified = events.filter(item => item.state === "verified").length;
  const other = events.length - verified;
  const baseStatus = responseState.lastError || responseState.status ||
    (responseState.paused ? `Display paused · ${verified} verified change${verified === 1 ? "" : "s"}` +
      (other ? ` · ${other} other outcome${other === 1 ? "" : "s"}` : "") : "");
  const emonioWarning = entries.some(item => isEmonioSource(item.source)) ?
    responseState.emonioWarning : "";
  const status = [baseStatus, emonioWarning].filter(Boolean).join(" · ");
  text(el.cardStatus, status);
  el.cardStatus.hidden = !status;
  el.cardStatus.dataset.tone = (responseState.lastError || emonioWarning) ? "warning" : "";
}

function syncControls() {
  const el = responseState.elements;
  if (!el) return;
  el.window.value = String(responseState.range);
  el.samples.checked = responseState.layerSamples;
  el.trace.checked = responseState.layerTrace;
  el.trend.checked = responseState.layerTrend;
  el.trendWindow.value = String(responseState.trendWindow);
  el.trendMethod.value = responseState.trendMethod;
  el.trendControls.hidden = !responseState.layerTrend;
  el.trendWindow.disabled = !responseState.layerTrend;
  el.trendMethod.disabled = !responseState.layerTrend;
  el.trend.disabled = responseState.range > 3600;
  text(el.pause, responseState.paused ? "Resume display" : "Pause display");
  el.pause.setAttribute("aria-pressed", String(responseState.paused));
  el.live.disabled = !responseState.paused && responseState.follow &&
    !responseState.selectedKey;
}

function renderChannels(entries) {
  const el = responseState.elements;
  if (!el) return;
  el.channels.replaceChildren();
  if (!entries.length) {
    el.channels.append(node("p", {className: "control-note"}, "No channels selected."));
    return;
  }
  for (const entry of entries) {
    const samples = entry.channel ?
      (responseState.pages.get(entry.channel) || []) : [];
    const info = indicatorFor(entry, samples);
    const chip = node("span", {
      className: "response-channel-chip",
      dataset: {channel: entry.channel || "", unavailable: String(!entry.available)},
    });
    const dot = node("span", {className: "response-dot"});
    styleChannelDot(dot, entry);
    chip.append(dot, node("span", {className: "response-channel-name"},
      `${entry.label}${entry.unit ? ` (${entry.unit})` : ""}`));
    if (!entry.available) {
      const missing = node("sup", {className: "measurement-indicator"},
        "—");
      missing.title = "Unavailable channel for this device/definition";
      chip.append(missing);
    } else if (info.symbols) {
      const sup = node("sup", {className: "measurement-indicator"});
      chip.append(sup);
      applyMeasurementIndicator(chip, seriesMeta(entry, samples), {
        indicator: sup, info,
        prefix: entry.label,
      });
    }
    const remove = node("button", {
      type: "button", className: "response-remove-channel",
      "aria-label": `Remove ${entry.label} from electrical response chart`,
      title: "Remove channel",
    }, "×");
    remove.addEventListener("click", () => {
      responseState.channels = responseState.channels.filter(item =>
        descriptorKey(item) !== entry.key);
      if (entry.channel) {
        responseState.pages.delete(entry.channel);
        responseState.failures.delete(entry.channel);
      }
      if (responseState.selected?.channel === entry.channel) clearSample();
      savePreferences();
      renderPhaseChoices();
      queueRender();
    });
    chip.append(remove);
    el.channels.append(chip);
  }
}

function populateSourceSelect() {
  const el = responseState.elements;
  if (!el) return;
  const current = el.source.value;
  el.source.replaceChildren();
  for (const source of RESPONSE_SOURCES) {
    el.source.append(node("option", {value: source.id}, source.short));
  }
  if (RESPONSE_SOURCES.some(item => item.id === current)) el.source.value = current;
  populateFieldSelect();
}

function populateFieldSelect() {
  const el = responseState.elements;
  if (!el) return;
  const source = sourceById(el.source.value) || RESPONSE_SOURCES[0];
  const current = el.field.value;
  el.field.replaceChildren();
  const fields = allowedFieldsForSource(source);
  for (const field of fields) {
    el.field.append(node("option", {value: field},
      FIELD_NAMES[field] || fieldLabel(field)));
  }
  if (fields.includes(current)) el.field.value = current;
  renderPhaseChoices();
}

function renderPhaseChoices() {
  const el = responseState.elements;
  if (!el) return;
  const source = sourceById(el.source.value) || RESPONSE_SOURCES[0];
  const field = el.field.value;
  const matches = seriesForSource(source, field, responseState.definitions);
  el.phases.replaceChildren();
  if (!matches.length) {
    el.phases.append(node("span", {className: "control-note"},
      "No available stored channel for this selection."));
    el.add.disabled = true;
    return;
  }
  const selected = new Set(responseState.channels.map(descriptorKey));
  const checked = [];
  matches.forEach((series, index) => {
    const key = descriptorKey({source: source.id, field, phase: series.phase});
    const already = selected.has(key);
    const input = node("input", {
      type: "checkbox", id: `control-response-phase-${series.phase}`,
      "data-phase": series.phase, checked: already ? "checked" : null,
      disabled: already ? "disabled" : null,
    });
    input.checked = !already && (series.phase === "total" ||
      (!matches.some(item => item.phase === "total") && index === 0));
    const label = node("label", {
      className: "response-phase-choice",
      dataset: {series: series.phase},
    });
    label.append(input, document.createTextNode(
      source.id === "pv" ?
        (series.phase === "total" ? "Total" : series.phase === "l1" ? "PV1" : "PV2") :
        source.group === "battery" || source.group === "internal" ? "Value" :
        series.phase === "total" ? "Total" : series.phase.toUpperCase()));
    if (already) label.dataset.selected = "true";
    if (input.checked) checked.push(input);
    input.addEventListener("change", () => {
      el.add.disabled = ![...el.phases.querySelectorAll(
        "input[type=checkbox]:not(:disabled)")].some(item => item.checked);
    });
    el.phases.append(label);
  });
  el.add.disabled = !checked.length;
}

function addSelectedChannels() {
  const el = responseState.elements;
  if (!el) return;
  const source = sourceById(el.source.value);
  if (!source) return;
  const field = el.field.value;
  const matches = seriesForSource(source, field, responseState.definitions);
  const existing = new Set(responseState.channels.map(descriptorKey));
  let added = 0;
  for (const input of el.phases.querySelectorAll(
      "input[type=checkbox]:checked:not(:disabled)")) {
    const phase = input.dataset.phase;
    const series = matches.find(item => item.phase === phase);
    if (!series) continue;
    const descriptor = {source: source.id, field, phase};
    if (existing.has(descriptorKey(descriptor))) continue;
    responseState.channels.push(descriptor);
    existing.add(descriptorKey(descriptor));
    added += 1;
  }
  if (!added) return;
  savePreferences();
  renderPhaseChoices();
  queueRender();
  scheduleRefresh(true, {fetchEvents: false});
}

function applyDefaults() {
  responseState.channels = defaultChannelsForDevice();
  responseState.pages = new Map();
  responseState.failures = new Map();
  responseState.selected = null;
  responseState.selectedKey = null;
  responseState.axesKey = "";
  savePreferences();
  renderPhaseChoices();
  queueRender();
  scheduleRefresh(true, {fetchEvents: false});
}

function updateAxisControls(entries) {
  const el = responseState.elements;
  if (!el) return;
  const units = [...new Set(entries.filter(item => item.available)
    .map(item => item.unit))];
  const signature = units.join("|");
  if (el.axes.dataset.signature === signature) {
    for (const input of el.axes.querySelectorAll("input[data-axis]")) {
      const bound = responseState.yBounds[input.dataset.unit] || {};
      const value = bound[input.dataset.axis];
      if (document.activeElement !== input) {
        input.value = value == null ? "" : String(value);
      }
      input.placeholder = "Auto";
    }
    return;
  }
  el.axes.dataset.signature = signature;
  el.axes.replaceChildren();
  if (!units.length) return;
  el.axes.append(node("span", {className: "response-axis-title"}, "Y-axis zoom"));
  for (const unit of units) {
    const row = node("div", {className: "response-axis-row",
      dataset: {unit}});
    row.append(node("strong", {}, unit || "unit"));
    for (const axis of ["min", "max"]) {
      const label = node("label", {},
        axis === "min" ? "Min" : "Max");
      const bound = responseState.yBounds[unit] || {};
      const input = node("input", {
        type: "number", step: "any", placeholder: "Auto",
        "aria-label": `${unit || "channel"} Y-axis ${axis} bound`,
        "data-unit": unit, "data-axis": axis,
      });
      input.value = bound[axis] == null ? "" : String(bound[axis]);
      input.addEventListener("change", () => {
        const current = {...(responseState.yBounds[unit] || {})};
        current[axis] = input.value === "" ? null : Number(input.value);
        if (current[axis] !== null && !Number.isFinite(current[axis])) {
          input.value = ""; current[axis] = null;
        }
        if (current.min != null && current.max != null &&
            current.min >= current.max) {
          input.setAttribute("aria-invalid", "true");
          responseState.lastError = "Y-axis minimum must be less than maximum";
          renderSummary(resolvedChannels(), eventsInWindowBounds());
          return;
        }
        input.removeAttribute("aria-invalid");
        if (current.min == null && current.max == null) {
          delete responseState.yBounds[unit];
        } else {
          responseState.yBounds[unit] = current;
        }
        responseState.lastError = null;
        savePreferences();
        queueRender();
      });
      label.append(input);
      row.append(label);
    }
    el.axes.append(row);
  }
}

function syncPlots(groups) {
  const el = responseState.elements;
  const units = groups.map(group => group.unit);
  responseState.plotNodes ??= new Map();
  const same = responseState.plotUnits.join("|") === units.join("|") &&
    el.plots.children.length === units.length;
  if (!same) {
    el.plots.replaceChildren();
    responseState.plotNodes = new Map();
    responseState.plotUnits = units;
    for (const unit of units) {
      const panel = node("div", {className: "response-plot",
        dataset: {unit: unit || ""}});
      const header = node("div", {className: "response-plot-head"});
      header.append(node("strong", {className: "response-plot-unit"}, unit || "unit"),
        node("span", {className: "response-plot-meta"}));
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "control-response-svg");
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", `Electrical response chart for ${unit || "selected"} channels`);
      svg.dataset.fallbackWidth = "420";
      svg.dataset.fallbackHeight = "185";
      panel.append(header, svg);
      el.plots.append(panel);
      responseState.plotNodes.set(unit, {panel, header, meta: header.lastChild, svg});
    }
  }
}

function renderLegend(entries, events) {
  const el = responseState.elements;
  if (!el) return;
  el.legend.replaceChildren();
  for (const entry of entries) {
    const samples = entry.channel ?
      (responseState.pages.get(entry.channel) || []) : [];
    const info = indicatorFor(entry, samples);
    const item = node("span", {className: "response-legend-item",
      dataset: {channel: entry.channel || "", unavailable: String(!entry.available)}});
    const dot = node("span", {className: "response-dot"});
    styleChannelDot(dot, entry);
    item.append(dot, document.createTextNode(
      `${entry.label}${entry.unit ? ` (${entry.unit})` : ""}`));
    if (!entry.available) {
      const missing = node("sup", {className: "measurement-indicator"}, "—");
      missing.title = "Unavailable measurement for this device";
      item.append(missing);
      item.title = `${entry.label} is unavailable for this device/definition`;
    } else if (info.symbols) {
      const sup = node("sup", {className: "measurement-indicator"});
      item.append(sup);
      applyMeasurementIndicator(item, seriesMeta(entry, samples), {
        indicator: sup, info, prefix: entry.label,
      });
    }
    if (samples.length) {
      item.title = item.title || `${entry.channel} · ${samples.length} stored samples`;
    }
    el.legend.append(item);
  }
  if (events.length) {
    const marker = node("span", {className: "response-event-legend"});
    const counts = new Map();
    for (const event of events) counts.set(event.state,
      (counts.get(event.state) || 0) + 1);
    marker.textContent = "┆ " + [...counts.entries()].map(([state, count]) =>
      `${state}${state === "verified" ? " change" : ""} (${count})`).join(" · ");
    marker.title = "Verified readback parameter changes are plotted as change markers. " +
      "Requested, refused, failed, uncertain or unverified commands use distinct marker classes " +
      "and never appear as verified parameter changes.";
    el.legend.append(marker);
  }
}

function eventsInWindowBounds() {
  const end = responseState.end ? Date.parse(responseState.end) : Date.now();
  return eventsInWindow(end - responseState.range * 1000, end);
}

function clearSample() {
  responseState.selectionGeneration++;
  responseState.selected = null;
  responseState.selectedKey = null;
  responseState.selectedDetails = null;
}

function renderSampleInspector(entries) {
  const el = responseState.elements;
  if (!el) return;
  const selected = responseState.selected;
  if (!selected) {
    el.sample.hidden = true;
    el.sample.replaceChildren();
    return;
  }
  el.sample.hidden = false;
  el.sample.replaceChildren();
  const head = node("div", {className: "response-sample-head"});
  const close = node("button", {type: "button", className: "response-sample-close",
    "aria-label": "Clear selected sample", title: "Clear selected sample"}, "×");
  close.addEventListener("click", () => {
    clearSample();
    queueRender();
  });
  const sample = selected.sample;
  const exact = responseState.selectedDetails?.exact || null;
  const display = exact ? {...sample, ...exact} : sample;
  const time = exact?.response_received_at || sample.response_received_at ||
    sample.observed_at || "";
  const sampleText = `${formatValue(sample.value, selected.channel, sample.unit || selected.unit)} ` +
    `${sample.unit || selected.unit || ""}`;
  const presentation = electricalPresentation(selected.channel, sample.value, display, {
    valueText: sampleText,
  });
  const info = measurementIndicator(display, {direction: presentation.direction});
  head.append(node("strong", {}, "Selected sample"),
    node("span", {className: "response-sample-time"},
      `${time ? new Date(time).toISOString().replace("T", " ").slice(0, 19) + " UTC" : "—"}` +
      ` · ${selected.label}`));
  el.sample.append(head, close);
  const valueLine = node("div", {className: "response-sample-value"});
  valueLine.append(document.createTextNode(sampleText));
  applyElectricalValue(valueLine, presentation);
  valueLine.dataset.quantity = presentation.quantity;
  if (presentation.boundary) valueLine.dataset.powerBoundary = presentation.boundary;
  if (presentation.direction) {
    valueLine.dataset.direction = presentation.direction.state;
    valueLine.dataset.directionUnvalidated = presentation.direction.unvalidated ? "true" : "false";
    valueLine.title = presentation.direction.accessibleLabel;
    valueLine.setAttribute("aria-label", `${sampleText}; ` +
      presentation.direction.accessibleLabel);
  }
  if (info.symbols) {
    const sup = node("sup", {className: "measurement-indicator"});
    valueLine.append(sup);
    applyMeasurementIndicator(valueLine, display, {
      indicator: sup, info,
      prefix: `${selected.label} · ${time}`,
    });
  } else if (info.unavailable) {
    valueLine.append(node("sup", {className: "measurement-indicator"}, "—"));
  }
  el.sample.append(valueLine);
  const details = node("details", {className: "response-sample-details"});
  details.append(node("summary", {}, "Provenance & raw sample evidence"));
  const dl = node("dl");
  const rows = [
    ["Measurement", `${selected.label}${selected.phase === "total" ? "" : ` · ${selected.phase}`}`],
    ["Channel", selected.channel],
    ["Origin", info.originLabel || "—"],
    ["Qualification", info.qualified ?
      (info.qualificationText || qualificationDescription(display) || info.qualified) : "—"],
    ["Calculation", info.formula || "—"],
    ["Assumptions", info.assumption || "—"],
    ["Measurement ID", display.measurement_id ?? sample.measurement_id ?? "—"],
    ["Cycle", display.cycle_id ?? sample.cycle_id ?? "—"],
    ["Block", display.block_id ?? sample.block_id ?? "—"],
    ["Capability", display.capability_status ?? sample.capability_status ?? "—"],
    ["Semantics / validation", `${display.semantic_status ?? sample.semantic_status ?? "—"} / ` +
      `${display.validation_status ?? sample.validation_status ?? "—"}`],
    ["Raw words", JSON.stringify(display.raw_words ?? sample.raw_words ?? null)],
    ["Catalogue", display.catalogue_id ?
      `${display.catalogue_id}@${display.catalogue_version ?? "—"}` : "—"],
    ["Observed (UTC)", time],
    ["Source identity", sampleIdentity(selected.channel, sample)],
  ];
  if (sample.independent_measurement_source) {
    rows.push(
      ["Source classification", "Independent Emonio measurement; not a SOFAR measurement"],
      ["Viewer source", sample.source_type || sample.source || "emonio_viewer_live_api"],
      ["Measurement location", sample.measurement_location || "—"],
      ["Boundary note", sample.boundary_note || "—"],
      ["Point provenance", JSON.stringify(sample.provenance || null)],
      ["Viewer request provenance", JSON.stringify(sample.viewer_provenance || null)],
      ["Viewer diagnostics / register map", JSON.stringify(sample.viewer_diagnostics || null)],
    );
  }
  for (const [key, value] of rows) {
    dl.append(node("dt", {}, key), node("dd", {}, String(value ?? "—")));
  }
  details.append(dl);
  el.sample.append(details);
}

async function selectSample(entry, chartItem, point) {
  const sample = point.sample;
  if (!sample) return;
  const generation = ++responseState.selectionGeneration;
  const key = `${chartItem.key}|${point.pointKey ?? `${point.time}:${point.value}`}`;
  responseState.selected = {
    sample,
    channel: entry.channel,
    label: entry.label,
    phase: entry.descriptor.phase,
    unit: entry.unit,
    entryKey: entry.key,
  };
  responseState.selectedKey = key;
  responseState.selectedDetails = null;
  queueRender();
  try {
    const exact = sample.measurement_id != null ?
      await querySample(responseState.deviceId, sample.measurement_id) :
      null;
    let calculated = null;
    if ((sample.calculated || sample.series_calculated) && sample.block_id != null) {
      calculated = await queryCalculatedSample(responseState.deviceId,
        sample.block_id, entry.channel).catch(() => null);
    }
    if (generation !== responseState.selectionGeneration ||
        responseState.selectedKey !== key) return;
    responseState.selectedDetails = {exact, calculated};
    if (calculated && responseState.selected?.sample) {
      Object.assign(responseState.selected.sample, calculated);
    }
    queueRender();
  } catch (error) {
    if (generation !== responseState.selectionGeneration) return;
    responseState.selectedDetails = {error: error?.message || String(error)};
    queueRender();
  }
}

function renderResponse() {
  const el = responseState.elements;
  if (!el || !responseState.active) return;
  responseState.renderFrame = null;
  if (!responseState.definitionsLoaded) {
    el.plots.replaceChildren(node("p", {className: "control-note"},
      "Loading available measurements…"));
    return;
  }
  const entries = resolvedChannels();
  const rangeMs = responseState.range * 1000;
  const end = responseState.end ? Date.parse(responseState.end) : Date.now();
  const start = end - rangeMs;
  const events = eventsInWindow(start, end);
  const available = entries.filter(entry => entry.available);
  const groups = [];
  for (const entry of available) {
    let group = groups.find(item => item.unit === entry.unit);
    if (!group) {
      group = {unit: entry.unit, entries: []};
      groups.push(group);
    }
    group.entries.push(entry);
  }
  syncPlots(groups);
  if (!entries.length) {
    el.plots.replaceChildren(node("p", {className: "control-note"},
      "Select one or more measurement channels to plot electrical response."));
  } else if (!available.length) {
    el.plots.replaceChildren(node("p", {className: "control-note"},
      "Selected channel(s) unavailable for this device; choose another measurement."));
  }
  if (el.plots.firstElementChild?.classList?.contains("response-plot")) {
    groups.forEach((group, index) => {
      const plot = responseState.plotNodes.get(group.unit);
      if (!plot) return;
      text(plot.meta, `${group.entries.length} channel${group.entries.length === 1 ? "" : "s"} · ` +
        `synchronized UTC window`);
      const bounds = responseState.yBounds[group.unit] || {};
      const yMin = bounds.min == null ? null : Number(bounds.min);
      const yMax = bounds.max == null ? null : Number(bounds.max);
      const series = group.entries.map(entry => {
        const samples = entry.channel ?
          (responseState.pages.get(entry.channel) || []) : [];
        const independent = isEmonioSource(entry.source);
        return {
          key: entry.key,
          label: entry.label,
          cls: entry.colorClass,
          color: entry.color,
          marker: entry.marker,
          strokeWidth: 1.8,
          estimated: !independent && (isEstimatedHistoryChannel(entry.channel || "") ||
            samples.some(item => item.estimated === true)),
          points: samples.map(sample => ({
            time: Date.parse(sample.response_received_at || sample.observed_at),
            value: sample.value,
            key: sampleIdentity(entry.channel, sample),
            sample,
            indicator: measurementIndicator(sample, {
              direction: !independent && entry.descriptor.field === "P" ?
                activePowerDirection(entry.channel, sample.value) : undefined,
            }),
          })),
        };
      });
      renderTimeSeriesChart(plot.svg, {
        series,
        events,
        unit: group.unit,
        gapSeconds: Math.max(2, 2 * (historyState.pollInterval || 1)),
        startTime: start,
        endTime: end,
        signed: group.unit === "W" || group.unit === "var",
        yMin, yMax,
        interactive: true,
        showSamples: responseState.layerSamples,
        showTrace: responseState.layerTrace,
        selectedPointKey: responseState.selectedKey,
        onPointClick: (chartItem, point) => {
          const entry = group.entries.find(item => item.key === chartItem.key);
          if (entry) selectSample(entry, chartItem, point).catch(console.error);
        },
        trend: {
          enabled: responseState.layerTrend,
          windowSeconds: responseState.trendWindow,
          method: responseState.trendMethod,
        },
        eventLabels: index === 0,
        emptyMessage: responseState.partial ?
          "No stored samples in selected range (more points available)" :
          "No stored samples in selected time range",
      });
    });
  }
  renderSummary(entries, events);
  renderChannels(entries);
  updateAxisControls(entries);
  renderLegend(entries, events);
  renderSampleInspector(entries);
  syncControls();
  el.live.disabled = !responseState.paused && responseState.follow &&
    !responseState.selectedKey;
}

function queueRender() {
  if (!responseState.active || responseState.renderFrame !== null) return;
  responseState.renderFrame = requestAnimationFrame(() => renderResponse());
}

async function loadChannel(entry, startISO, endISO, incremental, signal,
                          emonioCache = null) {
  const channel = entry.channel;
  const previous = responseState.pages.get(channel) || [];
  if (isEmonioSource(entry.source)) {
    if (!emonioCache) {
      return {channel, samples: previous, partial: false, failures: null,
              error: "Emonio history cache unavailable"};
    }
    if (emonioCache.error) {
      return {
        channel, samples: previous, partial: false, failures: null,
        error: `Emonio live history unavailable · ${emonioCache.error?.message || emonioCache.error}`,
        emonioStatus: responseState.emonioStatus,
      };
    }
    const payload = await emonioCache.promise;
    const series = payload?.series?.[channel] || null;
    const status = payload ? {
      status: payload.status, fresh: payload.fresh,
      metadata: payload.metadata || {error: null},
      sample_count: payload.sample_count,
      available_sample_count: payload.available_sample_count,
    } : null;
    const samples = (series?.points || []).map(point => ({
      ...point,
      response_received_at: point.timestamp,
      observed_at: point.observed_at || point.timestamp,
      unit: point.unit || series?.unit || entry.unit,
      measurement_id: null,
      independent_measurement_source: true,
      semantic_status: "independent_measured",
      validation_status: point.quality,
      source_type: payload?.metadata?.source_type || "viewer_api",
      measurement_location: payload?.metadata?.measurement_location || null,
      boundary_note: payload?.metadata?.boundary_note || null,
      provenance: point.provenance || null,
      viewer_provenance: payload?.metadata?.provenance || null,
      viewer_diagnostics: payload?.metadata?.diagnostics || null,
    })).filter(sample => sample.timestamp >= startISO &&
      sample.timestamp <= endISO)
      .sort((a, b) => a.timestamp.localeCompare(b.timestamp));
    return {
      channel, samples, partial: false, failures: null,
      emonioStatus: status,
    };
  }
  const calculated = isCalculatedHistoryChannel(channel);
  const cursorOptions = calculated ? {compact: 1} : {};
  try {
    if (incremental && previous.length) {
      const cursor = Math.max(...previous.map(sample =>
        (sample.calculated || sample.series_calculated) ?
          sample.block_id : sample.measurement_id));
      const next = await querySeries(responseState.deviceId, channel,
        startISO, endISO, 5000, {after: cursor, ...cursorOptions}, signal);
      const merged = new Map([...previous, ...next.samples]
        .map(sample => [sampleIdentity(channel, sample), sample]));
      return {
        channel, failures: next.failures || null,
        partial: next.has_more === true,
        samples: [...merged.values()]
          .filter(sample => sample.response_received_at >= startISO &&
            sample.response_received_at <= endISO)
          .sort((a, b) => a.response_received_at.localeCompare(
            b.response_received_at) ||
            (a.measurement_id || 0) - (b.measurement_id || 0)),
      };
    }
    let page = await querySeries(responseState.deviceId, channel,
      startISO, endISO, 1200, cursorOptions, signal);
    const all = [...page.samples];
    let pages = 1;
    while (page.has_more && page.oldest_id && pages < 4) {
      page = await querySeries(responseState.deviceId, channel,
        startISO, endISO, 1200, {before: page.oldest_id, ...cursorOptions}, signal);
      all.push(...page.samples);
      pages += 1;
    }
    return {
      channel, failures: page.failures || null,
      partial: page.has_more === true,
      samples: all.sort((a, b) =>
        a.response_received_at.localeCompare(b.response_received_at) ||
        (a.measurement_id || 0) - (b.measurement_id || 0)),
    };
  } catch (error) {
    if (error?.name === "AbortError") throw error;
    return {
      channel, samples: previous, partial: false, error: error?.message || String(error),
      failures: responseState.failures.get(channel) || null,
    };
  }
}

async function refreshResponse(force = false, {fetchEvents = false} = {}) {
  if (!responseState.active || !responseState.deviceId ||
      !responseState.elements?.card?.open ||
      document.visibilityState === "hidden") return;
  if (!responseState.definitionsLoaded) return;
  if (!force && (responseState.controller ||
      Date.now() - responseState.lastRefreshAt < REFRESH_MIN_MS)) return;
  if (!force && responseState.paused) return;
  const entries = resolvedChannels().filter(entry => entry.available);
  if (!entries.length) {
    queueRender();
    return;
  }
  responseState.controller?.abort();
  const controller = new AbortController();
  const generation = ++responseState.fetchGeneration;
  const deviceId = responseState.deviceId;
  responseState.controller = controller;
  responseState.lastRefreshAt = Date.now();
  const end = responseState.paused && responseState.end ?
    new Date(responseState.end) : new Date();
  const start = new Date(end.getTime() - responseState.range * 1000);
  const startISO = start.toISOString(), endISO = end.toISOString();
  const incremental = !force && !responseState.paused && responseState.follow &&
    responseState.pages.size > 0;
  const eventKey = `${responseState.range}|${responseState.paused ?
    responseState.end : "live"}`;
  const needEvents = fetchEvents || !responseState.eventsLoaded ||
    responseState.eventsWindowKey !== eventKey;
  try {
    const eventsPromise = needEvents ?
      queryControlEvents(deviceId, startISO, endISO, controller.signal)
        .catch(() => null) : Promise.resolve(null);
    const emonioEntries = entries.filter(entry => isEmonioSource(entry.source));
    const emonioCache = {entries: emonioEntries, payload: null, error: null,
      promise: null};
    if (emonioEntries.length) {
      emonioCache.promise = queryEmonioHistory({
        start: startISO, end: endISO,
        channels: emonioEntries.map(entry => entry.channel).join(","),
      }, controller.signal).then(payload => {
        emonioCache.payload = payload;
        return payload;
      }).catch(error => {
        if (error?.name === "AbortError") throw error;
        emonioCache.error = error;
        return null;
      });
    }
    const result = await Promise.all(entries.map(entry =>
      loadChannel(entry, startISO, endISO, incremental, controller.signal,
                  emonioCache)));
    const eventsPayload = await eventsPromise;
    if (generation !== responseState.fetchGeneration ||
        deviceId !== responseState.deviceId) return;
    if (eventsPayload && Array.isArray(eventsPayload.events)) {
      mergeEvents(eventsPayload.events);
      responseState.eventsLoaded = true;
      responseState.eventsWindowKey = eventKey;
    }
    const pages = new Map(responseState.pages);
    const failures = new Map(responseState.failures);
    let partial = false;
    let errors = [];
    let emonioStatus = responseState.emonioStatus;
    for (const item of result) {
      if (item.error) {
        errors.push(`${item.channel}: ${item.error}`);
        if (!pages.has(item.channel)) pages.set(item.channel, []);
        continue;
      }
      pages.set(item.channel, item.samples);
      failures.set(item.channel, item.failures);
      partial = partial || item.partial;
      if (item.emonioStatus) emonioStatus = item.emonioStatus;
    }
    responseState.pages = pages;
    responseState.failures = failures;
    responseState.partial = partial;
    responseState.end = responseState.paused ? responseState.end : endISO;
    responseState.lastError = errors.length ?
      `History unavailable for ${errors.join("; ")}` : null;
    responseState.status = partial ? "Showing bounded sample window" : "";
    responseState.emonioStatus = emonioStatus;
    let emonioWarning = "";
    if (emonioEntries.length && emonioStatus) {
      const state = String(emonioStatus.status || "unknown");
      if (state === "disabled") {
        emonioWarning = "Emonio live source disabled in configuration";
      } else if (state === "stale" || emonioStatus.fresh === false &&
                 state === "available") {
        emonioWarning = "Emonio live source stale";
      } else if (state !== "available") {
        const detail = emonioStatus.metadata?.error ?
          `: ${emonioStatus.metadata.error}` : "";
        emonioWarning = `Emonio live source ${state.replaceAll("_", " ")}${detail}`;
      }
    } else if (emonioEntries.length && emonioCache.error) {
      emonioWarning = `Emonio live history unavailable: ${emonioCache.error?.message || emonioCache.error}`;
    }
    if (emonioEntries.length && emonioStatus?.fresh === false &&
        String(emonioStatus.status) === "available") {
      emonioWarning = "Emonio live sample not fresh";
    }
    responseState.emonioWarning = emonioWarning;
    queueRender();
  } catch (error) {
    if (error?.name === "AbortError" || controller.signal.aborted) return;
    if (generation !== responseState.fetchGeneration) return;
    responseState.lastError = `Electrical response refresh failed · ${error?.message || error}`;
    queueRender();
  } finally {
    if (responseState.controller === controller) responseState.controller = null;
  }
}

function scheduleRefresh(force = false, options = {}) {
  if (!responseState.active || !responseState.deviceId) return;
  if (!force) {
    refreshResponse(false).catch(console.error);
    return;
  }
  responseState.lastRefreshAt = 0;
  refreshResponse(true, options).catch(console.error);
}

function startPolling() {
  if (responseState.pollTimer !== null) return;
  responseState.pollTimer = setInterval(() => {
    if (!responseState.active || responseState.paused ||
        document.visibilityState === "hidden" ||
        !responseState.elements?.card?.open) return;
    scheduleRefresh(false);
  }, POLL_MS);
}

function stopPolling() {
  if (responseState.pollTimer !== null) {
    clearInterval(responseState.pollTimer);
    responseState.pollTimer = null;
  }
}

function applyPreferences(prefs) {
  const el = responseState.elements;
  responseState.range = prefs?.range ?? DEFAULT_RANGE_S;
  responseState.layerSamples = prefs?.layerSamples ?? true;
  responseState.layerTrace = prefs?.layerTrace ?? true;
  responseState.layerTrend = prefs?.layerTrend ?? false;
  responseState.trendWindow = prefs?.trendWindow ?? 15;
  responseState.trendMethod = prefs?.trendMethod ?? "mean";
  responseState.yBounds = prefs?.yBounds ? {...prefs.yBounds} : {};
  responseState.cardOpen = prefs?.cardOpen ?? true;
  if (el) {
    el.card.open = responseState.cardOpen;
    el.config.open = prefs?.configOpen === true;
    syncControls();
    populateSourceSelect();
  }
}

function resetDeviceRuntime() {
  responseState.controller?.abort();
  responseState.controller = null;
  responseState.fetchGeneration++;
  responseState.selectionGeneration++;
  responseState.pages = new Map();
  responseState.failures = new Map();
  responseState.eventsByKey = new Map();
  responseState.eventsLoaded = false;
  responseState.eventsWindowKey = null;
  responseState.recentEvents = [];
  responseState.selected = null;
  responseState.selectedKey = null;
  responseState.selectedDetails = null;
  responseState.end = null;
  responseState.follow = true;
  responseState.paused = false;
  responseState.lastRefreshAt = 0;
  responseState.lastError = null;
  responseState.status = "";
  responseState.emonioStatus = null;
  responseState.emonioWarning = "";
  responseState.plotUnits = [];
  responseState.plotNodes = new Map();
  responseState.axesKey = "";
  if (responseState.elements) {
    responseState.elements.axes.dataset.signature = "unset";
    responseState.elements.plots.replaceChildren();
    responseState.elements.sample.replaceChildren();
  }
}

function installGlobalListeners() {
  if (globalListenersInstalled) return;
  globalListenersInstalled = true;
  window.addEventListener("ari:measurement-cycle", event => {
    if (!responseState.active || !responseState.deviceId) return;
    if (event?.detail?.device_id !== responseState.deviceId) return;
    if (responseState.paused || !responseState.elements?.card?.open) return;
    scheduleRefresh(false);
  });
  window.addEventListener("ari:control-state", event => {
    const detail = event?.detail || {};
    if (!responseState.active || detail.deviceId !== responseState.deviceId) return;
    const changed = mergeEvents(detail.recent_events || []);
    if (changed) queueRender();
  });
  window.addEventListener("ari:control-command-completed", event => {
    const detail = event?.detail || {};
    if (!responseState.active || detail.deviceId !== responseState.deviceId) return;
    scheduleRefresh(true, {fetchEvents: true});
  });
  onThemeChange(() => queueRender());
  document.addEventListener("visibilitychange", () => {
    if (!responseState.active) return;
    if (document.visibilityState === "hidden") {
      responseState.controller?.abort();
      responseState.controller = null;
    } else if (!responseState.paused && responseState.elements?.card?.open) {
      scheduleRefresh(false);
    }
  });
  window.addEventListener("resize", queueRender);
}

function buildElements(card) {
  const body = node("div", {className: "control-response-body"});
  const toolbar = node("div", {className: "response-toolbar"});
  const rangeLabel = node("label", {className: "response-control"}, "Range");
  const windowSelect = node("select", {id: "control-response-window",
    "aria-label": "Electrical response time range"});
  for (const value of RANGES) {
    windowSelect.append(node("option", {value: String(value)},
      value >= 60 ? `${value / 60} min` : `${value} s`));
  }
  rangeLabel.append(windowSelect);
  const layerChecks = node("div", {className: "response-layers"});
  const samples = node("input", {type: "checkbox", id: "control-response-samples"});
  const trace = node("input", {type: "checkbox", id: "control-response-trace"});
  const trend = node("input", {type: "checkbox", id: "control-response-trend"});
  for (const [input, label] of [
    [samples, "Samples"], [trace, "Step trace"], [trend, "Trend"],
  ]) {
    input.checked = input !== trend;
    const wrap = node("label", {className: "control-check response-layer-check"});
    wrap.append(input, document.createTextNode(label));
    layerChecks.append(wrap);
  }
  const trendWindow = node("select", {id: "control-response-trend-window",
    "aria-label": "Trend window seconds"});
  for (const value of [5, 15, 30, 60]) {
    trendWindow.append(node("option", {value: String(value)}, `${value} s`));
  }
  const trendMethod = node("select", {id: "control-response-trend-method",
    "aria-label": "Trend method"});
  for (const value of ["mean", "median"]) {
    trendMethod.append(node("option", {value}, value));
  }
  const trendControls = node("span", {className: "response-trend-controls"});
  trendControls.append("Trend", trendWindow, trendMethod);
  const actions = node("div", {className: "response-actions"});
  const pause = node("button", {type: "button", id: "control-response-pause",
    "aria-pressed": "false"}, "Pause display");
  const live = node("button", {type: "button", id: "control-response-live"}, "Return to live");
  actions.append(pause, live);
  toolbar.append(rangeLabel, layerChecks, trendControls, actions);

  const config = node("details", {className: "control-response-config",
    id: "control-response-config"});
  const configSummary = node("summary", {id: "control-response-config-summary"},
    "Channels & axes · 0");
  const configBody = node("div", {className: "response-config-body"});
  const addRow = node("div", {className: "response-add-row"});
  const source = node("select", {id: "control-response-source",
    "aria-label": "Electrical response measurement point"});
  const field = node("select", {id: "control-response-field",
    "aria-label": "Electrical response quantity"});
  const phases = node("div", {className: "response-phase-choices",
    id: "control-response-phases"});
  const add = node("button", {type: "button", id: "control-response-add"}, "Add");
  addRow.append(source, field, phases, add);
  const channels = node("div", {className: "response-channel-list",
    id: "control-response-channels"});
  const configActions = node("div", {className: "response-config-actions"});
  const defaults = node("button", {type: "button", id: "control-response-defaults"},
    "Default channels");
  const resetAxes = node("button", {type: "button", id: "control-response-reset-axes"},
    "Reset Y-axis zoom");
  configActions.append(defaults, resetAxes);
  const axes = node("div", {className: "response-axis-controls",
    id: "control-response-axes"});
  configBody.append(addRow, channels, configActions, axes);
  config.append(configSummary, configBody);

  const cardStatus = node("p", {className: "control-note control-response-message",
    id: "control-response-message", role: "status", "aria-live": "polite"}, "");
  const plots = node("div", {className: "response-plots", id: "control-response-plots"});
  const legend = node("div", {className: "response-legend", id: "control-response-legend"});
  const sample = node("div", {className: "response-sample-inspector",
    id: "control-response-sample"});
  card.title = "Stored history only · no extra device requests · markers distinguish " +
    "verified parameter changes from failed, uncertain, unverified or refused outcomes.";
  body.append(toolbar, config, cardStatus, plots, legend, sample);
  card.append(body);
  return {
    card, body, window: windowSelect, samples, trace, trend,
    trendWindow, trendMethod, trendControls, pause, live, config, configSummary,
    source, field, phases, add, channels, defaults, resetAxes, axes,
    cardStatus, plots, legend, sample,
    summaryStatus: card.querySelector(".response-summary-status"),
  };
}

export function mountResponseCard() {
  const card = node("details", {className: "control-card control-response",
    id: "control-response-card"});
  card.open = true;
  const summary = node("summary", {className: "control-response-summary"});
  summary.append(node("strong", {}, "Electrical response"),
    node("span", {className: "response-summary-status"}, "Live · 2 min"));
  card.append(summary);
  const elements = buildElements(card);
  responseState.elements = elements;
  responseState.mounted = true;
  installGlobalListeners();

  const updateConfigOpen = () => savePreferences();
  const updateCardOpen = () => {
    if (!card.open) {
      responseState.controller?.abort();
      responseState.controller = null;
    } else {
      scheduleRefresh(false);
    }
    savePreferences();
  };
  elements.config.addEventListener("toggle", updateConfigOpen);
  card.addEventListener("toggle", updateCardOpen);
  elements.window.addEventListener("change", () => {
    responseState.range = Number(elements.window.value);
    responseState.pages = new Map();
    responseState.eventsLoaded = false;
    responseState.eventsWindowKey = null;
    savePreferences();
    scheduleRefresh(true, {fetchEvents: true});
  });
  elements.samples.addEventListener("change", () => {
    responseState.layerSamples = elements.samples.checked;
    savePreferences();
    queueRender();
  });
  elements.trace.addEventListener("change", () => {
    responseState.layerTrace = elements.trace.checked;
    savePreferences();
    queueRender();
  });
  elements.trend.addEventListener("change", () => {
    responseState.layerTrend = elements.trend.checked;
    if (responseState.layerTrend && responseState.layerTrace) {
      responseState.layerTrace = false;
      elements.trace.checked = false;
    }
    savePreferences();
    syncControls();
    queueRender();
  });
  elements.trendWindow.addEventListener("change", () => {
    responseState.trendWindow = Number(elements.trendWindow.value);
    savePreferences();
    queueRender();
  });
  elements.trendMethod.addEventListener("change", () => {
    responseState.trendMethod = elements.trendMethod.value;
    savePreferences();
    queueRender();
  });
  elements.pause.addEventListener("click", () => {
    if (responseState.paused) {
      responseState.paused = false;
      responseState.follow = true;
      responseState.end = null;
      responseState.eventsLoaded = false;
      savePreferences();
      scheduleRefresh(true, {fetchEvents: true});
    } else {
      responseState.paused = true;
      responseState.follow = false;
      responseState.end = new Date().toISOString();
      responseState.controller?.abort();
      responseState.controller = null;
      queueRender();
      scheduleRefresh(true, {fetchEvents: false});
    }
  });
  elements.live.addEventListener("click", () => {
    if (!responseState.paused && responseState.follow && !responseState.selectedKey) return;
    clearSample();
    responseState.paused = false;
    responseState.follow = true;
    responseState.end = null;
    responseState.pages = new Map();
    responseState.eventsLoaded = false;
    savePreferences();
    scheduleRefresh(true, {fetchEvents: true});
  });
  elements.source.addEventListener("change", populateFieldSelect);
  elements.field.addEventListener("change", renderPhaseChoices);
  elements.add.addEventListener("click", addSelectedChannels);
  elements.defaults.addEventListener("click", applyDefaults);
  elements.resetAxes.addEventListener("click", () => {
    responseState.yBounds = {};
    savePreferences();
    elements.axes.dataset.signature = "unset";
    updateAxisControls(resolvedChannels());
    queueRender();
  });
  window.addEventListener("ari:selected-device", event => {
    const id = event?.detail?.deviceId;
    if (id && responseState.active && responseState.deviceId &&
        id !== responseState.deviceId) {
      savePreferences();
    }
  });
  return card;
}

export async function loadResponseWorkspace(deviceId) {
  if (!responseState.mounted || !deviceId) return;
  const changed = responseState.deviceId !== deviceId;
  if (!changed) {
    responseState.active = true;
    startPolling();
    if (responseState.elements.card.open) scheduleRefresh(false);
    return;
  }
  if (responseState.deviceId) savePreferences();
  stopPolling();
  const generation = ++responseState.loadGeneration;
  resetDeviceRuntime();
  responseState.deviceId = deviceId;
  responseState.active = true;
  responseState.definitions = new Set();
  responseState.definitionsLoaded = false;
  const prefs = readPreferences(deviceId);
  responseState.channels = prefs?.channels !== null && prefs?.channels !== undefined ?
    prefs.channels : [...DEFAULT_CHANNELS];
  applyPreferences(prefs || {
    channels: null, range: DEFAULT_RANGE_S, layerSamples: true,
    layerTrace: true, layerTrend: false, trendWindow: 15,
    trendMethod: "mean", cardOpen: true, configOpen: false, yBounds: {},
  });
  renderSummary([], []);
  try {
    const definitions = await loadDefinitions(deviceId);
    if (generation !== responseState.loadGeneration ||
        deviceId !== responseState.deviceId) return;
    responseState.definitions = definitions;
    responseState.definitionsLoaded = true;
    if (prefs?.channels === null || prefs?.channels === undefined) {
      responseState.channels = defaultChannelsForDevice();
    }
    populateSourceSelect();
    renderSummary(resolvedChannels(), []);
    queueRender();
    startPolling();
    if (responseState.elements.card.open) {
      scheduleRefresh(true, {fetchEvents: true});
    }
  } catch (error) {
    if (generation !== responseState.loadGeneration) return;
    responseState.definitionsLoaded = true;
    responseState.lastError = `Measurement channels unavailable · ${error?.message || error}`;
    queueRender();
  }
}

export function pauseResponseWorkspace() {
  if (!responseState.deviceId) return;
  responseState.active = false;
  stopPolling();
  responseState.controller?.abort();
  responseState.controller = null;
  if (responseState.renderFrame !== null) {
    cancelAnimationFrame(responseState.renderFrame);
    responseState.renderFrame = null;
  }
}

// A lightweight hook used by inverter-control after a verified command.
export function refreshResponseAfterCommand(deviceId) {
  if (!responseState.active || responseState.deviceId !== deviceId) return;
  scheduleRefresh(true, {fetchEvents: true});
}
