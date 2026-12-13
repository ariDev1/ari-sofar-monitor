import {series as querySeries, sample as querySample, cycle as queryCycle,
  energy as queryEnergy} from "./api.js";
import {formatValue} from "./formatting.js";
import {COLORS, FIELDS, PHASES, channelFor, seriesFor} from "./history-config.js";

const SVG = "http://www.w3.org/2000/svg";
const node = (tag, properties = {}) => {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(properties)) el.setAttribute(k, String(v));
  return el;
};
const label = (svg, x, y, value, anchor = "start", style = "chart-label") => {
  const el = node("text", {x, y, "text-anchor": anchor, class: style});
  el.textContent = value;
  svg.append(el);
};
const identity = item => `${item.device_id}/${item.cycle_id}/${item.block_id}/${item.series_id || item.name}/${item.measurement_id}`;
const ordered = (a, b) => a.response_received_at.localeCompare(b.response_received_at) ||
  a.measurement_id - b.measurement_id || String(a.series_id || a.name).localeCompare(String(b.series_id || b.name));
const element = id => document.getElementById(id);
const utcLabel = value => value ? new Date(value).toLocaleString("en-GB", {
  timeZone: "UTC", day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}) + " UTC" : "—";
export function energyDisplayUnit(results) {
  const maximum = Math.max(0, ...results.flatMap(({energy}) =>
    energy?.status === "calculated" ?
      [energy.positive_kwh, energy.negative_kwh, energy.net_kwh].map(Math.abs) : []));
  if (maximum > 0 && maximum < .000001) return {unit: "mWh", factor: 1e6};
  if (maximum < 1) return {unit: "Wh", factor: 1000};
  if (maximum < 1000) return {unit: "kWh", factor: 1};
  return {unit: "MWh", factor: .001};
}
function renderEnergy(results) {
  const target = element("energy-summary");
  target.replaceChildren();
  if (!results.length) { target.textContent = "No visible power series"; return; }
  const {unit, factor} = energyDisplayUnit(results);
  const table = document.createElement("table");
  table.className = "energy-table";
  const header = document.createElement("tr");
  for (const [label, tooltip] of [
    ["Series", "Each row uses its own stored measurement channel; Total is independently reported, not a phase sum"],
    [`E+ (${unit})`, "Positive signed-energy contribution; no import/export direction is inferred"],
    [`E− (${unit})`, "Negative signed-energy contribution; no import/export direction is inferred"],
    [`Net (${unit})`, "Algebraic sum of positive and negative signed-energy contributions"],
    ["Coverage", "Fraction of selected range covered by successful adjacent samples; leading/trailing gaps and failed intervals excluded, never extrapolated"],
  ]) {
    const th = document.createElement("th");
    th.scope = "col"; th.textContent = label; th.title = tooltip;
    header.append(th);
  }
  table.append(header);
  for (const {phase, energy, error} of results) {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.className = "energy-phase";
    name.style.color = COLORS[phase];
    name.textContent = state.group === "pv" ? {l1: "PV1", l2: "PV2", total: "Total"}[phase] :
      state.group === "battery" ? "Battery" :
      state.group === "internal" ? "Internal" :
      phase === "total" ? "Total" : phase.toUpperCase();
    name.title = `${energy?.channel || "Unavailable"} · values integrated from that channel's own stored samples`;
    tr.append(name);
    for (const key of ["positive_kwh", "negative_kwh", "net_kwh"]) {
      const td = document.createElement("td");
      td.textContent = energy?.status === "calculated" && energy[key] != null ?
        Number((energy[key] * factor).toPrecision(4)).toString() : "—";
      tr.append(td);
    }
    const coverage = document.createElement("td");
    coverage.textContent = energy?.coverage_fraction != null ?
      `${(energy.coverage_fraction * 100).toFixed(1)}%` : "—";
    coverage.title = error || energy?.reason || energy?.status || "Unavailable";
    tr.append(coverage);
    table.append(tr);
  }
  target.append(table);
}
export const state = {
  deviceId: null, group: "ac", location: "inverter", field: "P",
  available: new Set(), series: [], samples: [], pages: new Map(), failures: new Map(),
  visible: new Set(PHASES), paused: false, follow: true, end: null,
  generation: 0, controller: null, selected: null, pinned: false, selectedEvidence: null,
  energyAt: 0, pollInterval: 1, partial: false, lastRefreshAt: 0,
  trend: false,
};
function mode() {
  const value = state.pinned ? `Selected sample${state.paused ? " · Paused" : ""}` :
    state.paused ? "Paused" : state.follow ? "Live" : "Historical";
  element("history-mode").textContent = value;
  const displayMode = element("history-display-mode");
  if (displayMode) displayMode.textContent = state.trend ?
    "Trend lines + samples" : "Discrete samples";
  element("inspector-state").textContent = state.pinned &&
    !state.samples.some(s => identity(s) === identity(state.selected)) ?
    "Selected · outside time range" : value;
  element("history-pause").textContent = state.paused ? "Resume live" : "Pause";
}
function invalidate() {
  state.generation++;
  state.controller?.abort();
  state.controller = null;
}
export function showInternalHistory(field = "BUS") {
  if (!state.deviceId) return;
  const selectedField = field === "STATE" ? "STATE" : "BUS";
  state.group = "internal";
  state.location = "inverter";
  state.field = selectedField;
  element("history-group").value = "internal";
  changeContext(() => {
    state.group = "internal";
    state.location = "inverter";
    state.field = selectedField;
  });
}

export function resetHistory(deviceId, definitions = []) {
  invalidate();
  state.deviceId = deviceId;
  state.available = new Set(definitions.map(d => d.id));
  state.pages = new Map();
  state.failures = new Map();
  state.samples = [];
  state.selected = state.selectedEvidence = null; state.pinned = false;
  state.group = "ac"; state.location = "inverter"; state.field = "P";
  state.end = null; state.follow = true; state.paused = false;
  state.energyAt = 0; state.partial = false;
  state.lastRefreshAt = 0;
  element("history-group").value = state.group;
  element("history-location").value = state.location;
  element("sample-summary").textContent = "Select a stored point";
  element("sample-details").replaceChildren();
  element("energy-summary").textContent = "Select P(t)";
  updateControls();
  renderPlot();
}
function updateControls() {
  const location = element("history-location");
  location.hidden = state.group !== "ac";
  location.disabled = state.group !== "ac";
  const fields = element("history-fields");
  fields.replaceChildren();
  for (const field of FIELDS[state.group]) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `${field}(t)`;
    button.dataset.field = field;
    button.disabled = !seriesFor(state.group, state.location, field, state.available).length;
    button.classList.toggle("is-active", field === state.field);
    button.setAttribute("aria-pressed", field === state.field ? "true" : "false");
    button.addEventListener("click", () => changeContext(() => { state.field = field; }));
    fields.append(button);
  }
  const controls = element("history-phases");
  controls.replaceChildren();
  const available = seriesFor(state.group, state.location, state.field, state.available);
  for (const phase of PHASES) {
    if ((state.group === "battery" || state.group === "internal") &&
        phase !== "total") continue;
    const check = document.createElement("input");
    check.type = "checkbox"; check.checked = state.visible.has(phase);
    check.disabled = !available.some(s => s.phase === phase);
    check.addEventListener("change", () => {
      if (check.checked) state.visible.add(phase);
      else state.visible.delete(phase);
      renderPlot();
      refreshEnergy(true).catch(console.error);
    });
    const l = document.createElement("label");
    l.dataset.series = phase;
    l.append(check, document.createTextNode(
       state.group === "pv" ? {l1: "PV1", l2: "PV2", l3: "—", total: "Total*"}[phase] :
       state.group === "battery" ? (phase === "total" ? "Battery" : "—") :
         phase === "total" ? "Total" : phase.toUpperCase()));
    controls.append(l);
  }
  state.series = available;
  element("energy-meta").hidden = state.group === "internal";
  mode();
}
function changeContext(change) {
  invalidate();
  change();
  if (!FIELDS[state.group].includes(state.field) ||
      !seriesFor(state.group, state.location, state.field, state.available).length)
    state.field = FIELDS[state.group].find(field =>
      seriesFor(state.group, state.location, field, state.available).length) || FIELDS[state.group][0];
  state.pages = new Map(); state.samples = [];
  state.failures = new Map();
  state.selected = state.selectedEvidence = null; state.pinned = false;
  state.energyAt = 0; state.partial = false;
  state.lastRefreshAt = 0;
  element("sample-summary").textContent = "Select a stored point";
  element("sample-details").replaceChildren();
  element("energy-summary").textContent = state.field === "P" ? "Loading stored samples…" : "Select P(t)";
  updateControls();
  refreshHistory(true).catch(console.error);
}
async function loadChannel(series, start, end, incremental, signal) {
  const previous = state.pages.get(series.channel) || [];
  if (incremental && previous.length) {
    const cursor = Math.max(...previous.map(s => s.calculated ? s.block_id : s.measurement_id));
    const next = await querySeries(state.deviceId, series.channel, start, end, 5000,
      {after: cursor}, signal);
    if (next.has_more) return {samples: previous, partial: true, failures: next.failures};
    const unique = new Map([...previous, ...next.samples].map(s => [identity(s), s]));
    return {samples: [...unique.values()].filter(s =>
      s.response_received_at >= start && s.response_received_at <= end).sort(ordered),
      partial: false, failures: next.failures};
  }
  let page = await querySeries(state.deviceId, series.channel, start, end, 1200, {}, signal);
  const all = [...page.samples];
  let pages = 1;
  while (page.has_more && page.oldest_id && pages < 12) {
    page = await querySeries(state.deviceId, series.channel, start, end, 1200,
      {before: page.oldest_id}, signal);
    all.push(...page.samples);
    pages++;
  }
  return {samples: all.sort(ordered), partial: page.has_more, failures: page.failures};
}
export async function refreshHistory(force = false) {
  if (!state.deviceId || (state.paused && !force) || !state.series.length) return;
  if (!force && (state.controller || Date.now() - state.lastRefreshAt < 4000)) return;
  invalidate();
  const generation = state.generation, deviceId = state.deviceId, controller = new AbortController();
  state.controller = controller;
  state.lastRefreshAt = Date.now();
  const end = state.follow ? new Date() : new Date(state.end);
  const start = new Date(end.getTime() - Number(element("history-window").value) * 1000);
  const startISO = start.toISOString(), endISO = end.toISOString();
  const incremental = !force && state.follow && state.pages.size > 0;
  try {
    const result = await Promise.all(state.series.map(async series => ({
      channel: series.channel, ...(await loadChannel(series, startISO, endISO,
        incremental, controller.signal))})));
    if (generation !== state.generation || deviceId !== state.deviceId) return;
    state.pages = new Map(result.map(r => [r.channel, r.samples]));
    state.failures = new Map(result.map(r => [r.channel, r.failures]));
    state.samples = state.series.flatMap(s => (state.pages.get(s.channel) || [])
      .map(item => ({...item, phase: s.phase, series_id: s.channel}))).sort(ordered);
    state.partial = result.some(r => r.partial || r.failures?.truncated);
    state.end = endISO;
    const visible = state.samples.filter(s => state.visible.has(s.phase));
    element("history-count").textContent = `${visible.length}${state.partial ? "+" : ""}`;
    element("history-count").title = `${visible.length} individual stored points across visible series${state.partial ?
      "; additional stored points outside this page" : ""}; not acquisition cycles`;
    element("history-last").textContent = utcLabel(state.samples.at(-1)?.response_received_at);
    element("history-last").title = state.samples.at(-1)?.response_received_at || "—";
    if (!state.pinned && state.follow && !state.paused && visible.length &&
        (!state.selected || identity(visible.at(-1)) !== identity(state.selected) ||
         !state.selectedEvidence))
      select(visible.at(-1), false).catch(console.error);
    renderPlot();
    if (state.field === "P" && (!state.energyAt || Date.now() - state.energyAt > 20000))
      refreshEnergy().catch(console.error);
  } catch (error) {
    if (error.name !== "AbortError") throw error;
  } finally {
    if (state.controller === controller) state.controller = null;
  }
}
async function refreshEnergy(force = false) {
  if (state.field !== "P" || !state.deviceId || !state.end) {
    element("energy-summary").textContent = "Select P(t)";
    return;
  }
  const generation = state.generation;
  const end = state.end, start = new Date(Date.parse(end) -
    Number(element("history-window").value) * 1000).toISOString();
  const requested = state.series.filter(s => state.visible.has(s.phase) &&
    !s.channel.includes("combined") &&
    !(s.channel.startsWith("inverter_active_power_") &&
      (state.pages.get(s.channel) || []).some(p =>
        p.capability_status === "unsupported")));
  if (!requested.length) {
    element("energy-summary").textContent =
      "Diagnostic phase active power is excluded from production energy integration";
    state.energyAt = Date.now();
    return;
  }
  const results = await Promise.all(requested.map(async s => {
    try { return {phase: s.phase, energy: await queryEnergy(state.deviceId, s.channel, start, end)}; }
    catch (error) { return {phase: s.phase, error: error.message}; }
  }));
  if (generation !== state.generation) return;
  state.energyAt = Date.now();
  renderEnergy(results);
}
export function renderPlot() {
  const svg = element("history-plot");
  svg.replaceChildren();
  mode();
  const visible = state.samples.filter(s => state.visible.has(s.phase));
  const unit = visible[0]?.unit || "—";
  const signed = state.field === "P" || state.field === "Q" || state.field === "PF" ||
    (state.group === "battery" && state.field === "I");
  const values = visible.map(s => s.value);
  let minimum = signed ? -Math.max(1, ...values.map(Math.abs)) : Math.min(...values, 0);
  let maximum = signed ? -minimum : Math.max(...values, 1);
  if (!signed && values.length) {
    minimum = Math.min(...values);
    maximum = Math.max(...values);
    const padding = Math.max(0.01, (maximum - minimum) * .1, Math.abs(minimum) * .005);
    minimum -= padding; maximum += padding;
  }
  const manualMin = element("history-min").value, manualMax = element("history-max").value;
  if (manualMin !== "") minimum = Number(manualMin);
  if (manualMax !== "") maximum = Number(manualMax);
  if (!Number.isFinite(minimum) || !Number.isFinite(maximum) || minimum >= maximum) {
    label(svg, 90, 130, "Invalid Y-axis range · minimum must be less than maximum");
    return;
  }
  const end = state.end ? Date.parse(state.end) : Date.now();
  const start = end - Number(element("history-window").value) * 1000;
  const x = t => 62 + Math.max(0, Math.min(1, (t - start) / Math.max(1, end - start))) * 680;
  const y = v => 224 - (v - minimum) / (maximum - minimum) * 175;
  for (const fraction of [0, .25, .5, .75, 1]) {
    const gx = 62 + fraction * 680;
    svg.append(node("line", {x1: gx, x2: gx, y1: 47, y2: 224, class: "chart-grid"}));
  }
  for (const v of [minimum, 0, maximum]) {
    if (v < minimum || v > maximum) continue;
    svg.append(node("line", {x1: 62, x2: 742, y1: y(v), y2: y(v),
      class: v === 0 ? "chart-zero" : "chart-grid"}));
    label(svg, 55, y(v) - 3, formatValue(v, state.series[0]?.channel, unit), "end");
  }
  if (minimum > 0 || maximum < 0) label(svg, 66, 39, "Zero outside visible range");
  label(svg, 62, 250, new Date(start).toISOString().slice(11, 19) + " UTC");
  label(svg, 742, 250, new Date(end).toISOString().slice(11, 19) + " UTC", "end");
  element("chart-title").textContent = `${state.field}(t) · ${
    state.group === "ac" ? state.location === "pcc" ? "Grid (PCC)" : "Inverter AC" :
      state.group === "pv" ? "DC input" :
      state.group === "internal" ? "Internal" : "Battery"}`;
  const diagnostic = state.group === "ac" && state.field === "P" &&
    state.samples.some(s => s.capability_status === "unsupported");
  element("chart-scale").textContent = `${unit} · ${signed ? "Signed" : "Observed"} · ` +
    `${state.trend ? "Trend lines + discrete samples" : "Discrete samples"}` +
    (state.partial ? " · More samples available" : "") +
    (diagnostic ? " · DIAGNOSTIC mask-unsupported phase P" : "") +
    (state.field === "PF" && values.some(v => Math.abs(v) > 1) ?
      " · |PF| > 1 unexpected, unchanged" : "");
  const legend = element("history-legend"); legend.replaceChildren();
  let outside = 0;
  for (const s of state.series.filter(s => state.visible.has(s.phase))) {
    const segment = document.createElement("span");
    segment.style.color = COLORS[s.phase];
    segment.textContent = `${state.group === "pv" ? {l1: "PV1", l2: "PV2", total: "Total"}[s.phase] :
      state.group === "battery" ? "Battery" :
      state.group === "internal" ? "Internal" : s.phase.toUpperCase()}${s.channel.includes("calculated") ||
      s.channel.includes("combined") || s.channel === `inverter_apparent_power_${s.phase}` ||
      s.channel.includes("non_active_power") ? " *" : ""}`;
    const unsupported = (state.pages.get(s.channel) || []).some(p =>
      p.capability_status === "unsupported");
    segment.title = `${s.channel} · ${s.channel.includes("candidate") ? "provisional definition" :
      "exact stored channel"}${unsupported ?
        " · DIAGNOSTIC: mask-unsupported phase active power; not physically validated; excluded from energy integration" : ""}`;
    legend.append(segment);
    for (const failure of state.failures.get(s.channel)?.markers || []) {
      const fx = x(Date.parse(failure.at));
      const mark = node("line", {x1: fx, x2: fx, y1: 46, y2: 223, class: "history-gap"});
      mark.setAttribute("aria-label", `${s.phase} failed request ${failure.at} ${failure.reason}`);
      svg.append(mark);
    }
    const points = (state.pages.get(s.channel) || []).sort(ordered);
    const failureTimes = (state.failures.get(s.channel)?.markers || [])
      .map(failure => Date.parse(failure.at));
    let previous = null;
    for (const point of points) {
      const time = Date.parse(point.response_received_at);
      const px = x(time), actualY = y(point.value), py = Math.max(49, Math.min(222, actualY));
      const previousTime = previous ? Date.parse(previous.response_received_at) : null;
      const timeGap = previous && time - previousTime > state.pollInterval * 2000;
      const failureBetween = previous && failureTimes.some(at =>
        at > previousTime && at <= time);
      if (state.trend && previous && !timeGap && !failureBetween) {
        const diagnosticLine = point.capability_status === "unsupported" ||
          previous.capability_status === "unsupported";
        const trendLine = node("line", {
          x1: x(previousTime), y1: Math.max(49, Math.min(222, y(previous.value))),
          x2: px, y2: py, class: "history-trend-line",
          stroke: COLORS[s.phase], "data-series": s.channel,
          "data-diagnostic": diagnosticLine ? "true" : "false"});
        if (diagnosticLine) trendLine.setAttribute("stroke-dasharray", "3 3");
        trendLine.setAttribute("aria-label",
          `${s.phase} trend segment ${previous.response_received_at} to ${point.response_received_at}`);
        svg.append(trendLine);
      }
      if (timeGap) {
        const gap = node("line", {x1: x(previousTime), x2: px,
          y1: 229, y2: 229, class: "history-gap"});
        gap.setAttribute("aria-label", `${s.phase} missing interval ` +
          `${previous.response_received_at} to ${point.response_received_at}`);
        svg.append(gap);
      }
      if (point.value < minimum || point.value > maximum) outside++;
      const selected = state.selected && identity({...point, series_id: s.channel}) ===
        identity(state.selected);
      // Small solid points; slight radius differences expose coincident L3
      // and TOTAL samples without changing timestamps or evidence values.
      const circle = node("circle", {cx: px, cy: py,
        r: selected ? 5 : {l1: 2.7, l2: 3, l3: 3.5, total: 2.5}[s.phase],
        fill: COLORS[s.phase],
        opacity: point.capability_status === "unsupported" ? .35 : 1,
        stroke: selected ? "#edf3f8" : "none", "stroke-width": 1.4,
        "data-measurement-id": point.measurement_id, "data-series": s.channel,
        "data-outside-range": actualY !== py,
        "data-capability": point.capability_status || "unknown"});
      circle.setAttribute("aria-label", `${s.phase} ${point.response_received_at} ` +
        `${point.value} ${point.unit} · capability ${point.capability_status || "unknown"}${actualY !== py ? " outside vertical range" : ""}`);
      circle.addEventListener("click", () => select({...point, phase: s.phase, series_id: s.channel}));
      svg.append(circle);
      previous = point;
    }
  }
  if (outside) label(svg, 738, 36, `${outside} outside Y-axis range · select edge points`, "end", "history-outside");
  if (!visible.length) label(svg, 90, 130, "No stored samples in selected time range");
}
export async function select(item, pin = true) {
  if (!item) return;
  const pinned = {...item};
  state.selected = pinned;
  state.pinned = pin;
  mode();
  renderPlot();
  const generation = state.generation, selectedId = identity(pinned);
  const [exact, related] = await Promise.all([
    querySample(pinned.device_id, pinned.measurement_id),
    queryCycle(pinned.device_id, pinned.cycle_id)]);
  if (generation !== state.generation || selectedId !== identity(state.selected)) return;
  const sameBlock = related.measurements.filter(m => m.block_id === pinned.block_id);
  const byName = new Map(sameBlock.map(m => [m.name, m]));
  const summary = element("sample-summary"); summary.replaceChildren();
  const add = (title, value, color) => {
    const span = document.createElement("span");
    span.textContent = `${title}: ${value}`;
    if (color) { span.style.color = color; span.classList.add("sample-marker"); }
    summary.append(span);
  };
  const domainName = state.group === "battery" ? "Battery" :
    state.group === "pv" ? "DC input" :
    state.group === "internal" ? "Internal" : "AC";
  const phaseName = phase => state.group === "battery" ? "Battery" :
    state.group === "pv" ? {l1: "PV1", l2: "PV2", l3: "—", total: "Total"}[phase] :
    state.group === "internal" ? "Internal" : phase.toUpperCase();
  add("Timestamp (UTC)", pinned.response_received_at);
  const phasePrefix = state.group === "battery" || state.group === "internal" ?
    "" : `${phaseName(pinned.phase)} `;
  add("Measurement", `${domainName} · ${phasePrefix}${state.field}(t) · ${formatValue(pinned.value, pinned.series_id, pinned.unit)} ${pinned.unit}`);
  if (state.group !== "battery" && state.group !== "internal") {
    for (const phase of PHASES) {
      if (phaseName(phase) === "—") continue;
      const channel = channelFor(state.group, state.location, state.field, phase);
      const row = byName.get(channel);
      const value = channel === pinned.series_id && pinned.calculated ? pinned : row;
      add(phaseName(phase), value ? `${formatValue(value.value, channel, value.unit)} ${value.unit}` : "—",
        COLORS[phase]);
    }
  }
  add("Measurement point", state.group === "battery" ? "Battery (inverter-reported)" :
    state.group === "pv" ? "DC input (inverter-reported)" :
    state.group === "internal" ? "Internal (documented candidate)" :
    pinned.location || "Historical definition unavailable");
  add("Data acquisition", exact.communication_outcome);
  const details = element("sample-details"); details.replaceChildren();
  const values = {
    "Measurement ID": exact.measurement_id, Device: exact.device_id, Cycle: exact.cycle_id,
    Capability: exact.capability_status || "unknown",
    "Same-cycle calculations": JSON.stringify(related.derived || {}),
    "Raw block": exact.block_id, Channel: pinned.series_id, "Series ID": identity(pinned),
    Register: `0x${exact.raw_address.toString(16).toUpperCase()}`,
    "Original words": JSON.stringify(exact.raw_words),
    "Original stored value": `${exact.value} ${exact.unit}`,
    "Selected value": `${pinned.value} ${pinned.unit}`,
    Derivation: pinned.calculated ? JSON.stringify(pinned.derivation) : "Reported decoded measurement",
    "Source measurements": JSON.stringify(pinned.sources || [exact.measurement_id]),
    "Request (UTC)": exact.request_started_at, "Timestamp (UTC)": exact.response_received_at,
    "Acquisition time (ms)": exact.communication_latency_ms,
    Catalogue: `${exact.catalogue_id}@${exact.catalogue_version}`,
    "Historical definition": pinned.definition_status,
    "Catalogue compatibility": exact.catalogue_compatibility_status,
    Decoder: exact.decoder_version, Communication: exact.communication_outcome,
    Decoding: exact.decode_outcome, Storage: exact.storage_outcome,
    Semantics: exact.semantic_status, Validation: exact.validation_status,
    "Sign status": exact.sign_status,
  };
  for (const [title, value] of Object.entries(values)) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = title;
    const printed = String(value ?? "—");
    if (printed.length > 160) {
      const disclosure = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Show full stored context";
      const full = document.createElement("code");
      full.textContent = printed;
      disclosure.append(summary, full);
      dd.append(disclosure);
    } else dd.textContent = printed;
    details.append(dt, dd);
  }
  state.selectedEvidence = {selected: pinned, exact, same_block: sameBlock,
    derived: related.derived, original_block: related.blocks.find(b => b.block_id === pinned.block_id)};
}
export function setupHistory() {
  element("history-group").addEventListener("change", event =>
    changeContext(() => { state.group = event.target.value; }));
  element("history-location").addEventListener("change", event =>
    changeContext(() => { state.location = event.target.value; }));
  element("history-plot").addEventListener("keydown", event => {
    if (!["ArrowRight", "ArrowLeft"].includes(event.key)) return;
    event.preventDefault();
    const points = state.samples.filter(s => state.visible.has(s.phase));
    const index = points.findIndex(s => state.selected && identity(s) === identity(state.selected));
    const next = index < 0 ? (event.key === "ArrowRight" ? 0 : points.length - 1) :
      Math.max(0, Math.min(points.length - 1, index + (event.key === "ArrowRight" ? 1 : -1)));
    select(points[next]).catch(console.error);
  });
  element("history-pause").addEventListener("click", () => {
    state.paused = !state.paused;
    if (state.paused) { invalidate(); state.follow = false; }
    else { state.follow = true; state.end = null; refreshHistory(true).catch(console.error); }
    mode();
  });
  element("history-live").addEventListener("click", () => {
    invalidate();
    state.selected = state.selectedEvidence = null;
    state.pinned = false;
    state.paused = false; state.follow = true; state.end = null;
    state.pages = new Map(); state.energyAt = 0;
    refreshHistory(true).catch(console.error);
    mode();
  });
  element("history-older").addEventListener("click", () => {
    if (!state.end) return;
    state.follow = false;
    state.end = new Date(Date.parse(state.end) -
      Number(element("history-window").value) * 1000).toISOString();
    state.pages = new Map(); state.energyAt = 0;
    refreshHistory(true).catch(console.error);
    mode();
  });
  element("history-window").addEventListener("change", () => {
    state.pages = new Map(); state.energyAt = 0;
    refreshHistory(true).catch(console.error);
  });
  element("history-trend").addEventListener("change", event => {
    state.trend = Boolean(event.target.checked);
    renderPlot();
  });
  for (const name of ["history-min", "history-max"])
    element(name).addEventListener("change", renderPlot);
  element("copy-sample").addEventListener("click", async () => {
    if (state.selectedEvidence)
      await navigator.clipboard.writeText(JSON.stringify(state.selectedEvidence, null, 2));
  });
}
