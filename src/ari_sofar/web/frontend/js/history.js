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
export const state = {
  deviceId: null, group: "ac", location: "inverter", field: "P",
  available: new Set(), series: [], samples: [], pages: new Map(), failures: new Map(),
  visible: new Set(PHASES), paused: false, follow: true, end: null,
  generation: 0, controller: null, selected: null, pinned: false, selectedEvidence: null,
  energyAt: 0, pollInterval: 1, partial: false, lastRefreshAt: 0,
};
function mode() {
  const value = state.pinned ? `PINNED SAMPLE${state.paused ? " · PAUSED VIEW" : ""}` :
    state.paused ? "PAUSED VIEW" : state.follow ? "LIVE FOLLOW" : "HISTORICAL VIEWPORT";
  element("history-mode").textContent = value;
  element("inspector-state").textContent = state.pinned &&
    !state.samples.some(s => identity(s) === identity(state.selected)) ?
    "PINNED · OUTSIDE VIEWPORT" : value;
  element("history-pause").textContent = state.paused ? "RESUME VIEW" : "PAUSE VIEW";
}
function invalidate() {
  state.generation++;
  state.controller?.abort();
  state.controller = null;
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
  element("energy-meta").textContent = "ENERGY · SELECT P(t)";
  updateControls();
  renderPlot();
}
function updateControls() {
  element("history-location").disabled = state.group !== "ac";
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
      state.group === "pv" ? {l1: "PV1", l2: "PV2", l3: "—", total: "ΣIF"}[phase] :
      state.group === "battery" ? (phase === "total" ? "BAT1" : "—") : phase.toUpperCase()));
    controls.append(l);
  }
  state.series = available;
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
    element("history-count").textContent =
      `${visible.length} / ${state.partial ? "MORE AVAILABLE" : visible.length}`;
    element("history-last").textContent = state.samples.at(-1)?.response_received_at || "—";
    element("window-label").textContent = element("history-window").selectedOptions[0].textContent;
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
    element("energy-meta").textContent = "ENERGY · SELECT P(t)";
    return;
  }
  const generation = state.generation;
  const end = state.end, start = new Date(Date.parse(end) -
    Number(element("history-window").value) * 1000).toISOString();
  const requested = state.series.filter(s => state.visible.has(s.phase) &&
    !s.channel.includes("combined"));
  const results = await Promise.all(requested.map(async s => {
    try { return {phase: s.phase, energy: await queryEnergy(state.deviceId, s.channel, start, end)}; }
    catch (error) { return {phase: s.phase, error: error.message}; }
  }));
  if (generation !== state.generation) return;
  state.energyAt = Date.now();
  element("energy-meta").textContent = results.map(({phase, energy, error}) =>
    `${phase.toUpperCase()} ${error ? `ERROR ${error}` : energy?.status === "calculated" ?
      `E+ ${energy.positive_kwh.toPrecision(4)} E− ${energy.negative_kwh.toPrecision(4)} NET ${energy.net_kwh.toPrecision(4)} kWh · ${(energy.coverage_fraction * 100).toFixed(1)}%` :
      `NO COVERAGE · ${energy?.status || "UNAVAILABLE"}`}`).join(" | ") || "NO VISIBLE POWER SERIES";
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
    label(svg, 90, 130, "INVALID Y RANGE · MIN MUST BE LESS THAN MAX");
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
  if (minimum > 0 || maximum < 0) label(svg, 66, 39, "ZERO OUTSIDE VISIBLE RANGE");
  label(svg, 62, 250, new Date(start).toISOString().slice(11, 19) + " UTC");
  label(svg, 742, 250, new Date(end).toISOString().slice(11, 19) + " UTC", "end");
  element("chart-title").textContent = `${state.field}(t) · ${state.group.toUpperCase()} · ${
    state.group === "ac" ? state.location.toUpperCase() : "INTERFACE"}`;
  element("chart-scale").textContent = `${unit} · ${signed ? "SIGNED" : "OBSERVED"} · DISCRETE ONLY` +
    (state.partial ? " · INCOMPLETE PAGE" : "") +
    (state.field === "PF" && values.some(v => Math.abs(v) > 1) ?
      " · |PF| > 1 UNEXPECTED, PRESERVED" : "");
  const legend = element("history-legend"); legend.replaceChildren();
  let outside = 0;
  for (const s of state.series.filter(s => state.visible.has(s.phase))) {
    const segment = document.createElement("span");
    segment.style.color = COLORS[s.phase];
    segment.textContent = `${s.phase.toUpperCase()} · ${s.channel}${s.channel.includes("calculated") ||
      s.channel.includes("combined") || s.channel === `inverter_apparent_power_${s.phase}` ||
      s.channel.includes("non_active_power") ? " * CALC" :
      s.channel.includes("candidate") ? " ? PROVISIONAL" : ""}`;
    legend.append(segment);
    for (const failure of state.failures.get(s.channel)?.markers || []) {
      const fx = x(Date.parse(failure.at));
      const mark = node("line", {x1: fx, x2: fx, y1: 46, y2: 223, class: "history-gap"});
      mark.setAttribute("aria-label", `${s.phase} failed request ${failure.at} ${failure.reason}`);
      svg.append(mark);
    }
    const points = (state.pages.get(s.channel) || []).sort(ordered);
    let previous = null;
    for (const point of points) {
      const time = Date.parse(point.response_received_at);
      const px = x(time), actualY = y(point.value), py = Math.max(49, Math.min(222, actualY));
      if (previous && time - Date.parse(previous.response_received_at) >
          state.pollInterval * 2000) {
        const gap = node("line", {x1: x(Date.parse(previous.response_received_at)), x2: px,
          y1: 229, y2: 229, class: "history-gap"});
        gap.setAttribute("aria-label", `${s.phase} missing interval ` +
          `${previous.response_received_at} to ${point.response_received_at}`);
        svg.append(gap);
      }
      if (point.value < minimum || point.value > maximum) outside++;
      const selected = state.selected && identity({...point, series_id: s.channel}) ===
        identity(state.selected);
      // Concentric outlines keep coincident phase samples (notably L3 and
      // TOTAL at zero) identifiable without shifting timestamps or values.
      const circle = node("circle", {cx: px, cy: py,
        r: selected ? 6 : {l1: 3, l2: 4, l3: 5, total: 2.3}[s.phase],
        fill: s.phase === "total" ? COLORS[s.phase] : "none",
        opacity: point.capability_status === "unsupported" ? .35 : 1,
        stroke: selected ? "#edf3f8" : COLORS[s.phase], "stroke-width": 1.5,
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
  if (outside) label(svg, 738, 36, `${outside} OUTSIDE Y RANGE · CLICK EDGE MARKERS`, "end", "history-outside");
  if (!visible.length) label(svg, 90, 130, "NO STORED SAMPLES IN SELECTED WINDOW");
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
  add("DEVICE", pinned.device_id);
  add("RESPONSE UTC", pinned.response_received_at);
  add("QUANTITY", `${state.field}(t) · ${pinned.series_id}`);
  add("LOCATION", pinned.location || "Historical definition unavailable");
  for (const phase of PHASES) {
    const channel = channelFor(state.group, state.location, state.field, phase);
    const row = byName.get(channel);
    const value = channel === pinned.series_id && pinned.calculated ? pinned : row;
    add(phase.toUpperCase(), value ? `${formatValue(value.value, channel, value.unit)} ${value.unit}` : "—",
      COLORS[phase]);
  }
  const prefix = `${state.location}_${state.field === "P" ? "active" : "reactive"}`;
  if (state.group === "ac" && ["P", "Q"].includes(state.field)) {
    for (const [suffix, title] of [["phase_sum", "Σ PHASES *"], ["difference", "Δ REPORT *"]]) {
      const value = related.derived?.[`${prefix}_${suffix}`];
      add(title, value ? `${formatValue(value.value, `${prefix}_${suffix}`, value.unit)} ${value.unit}` : "—");
    }
  }
  add("QUALITY", `${exact.communication_outcome} · ${exact.semantic_status} · ${exact.sign_status} · capability ${exact.capability_status || "unknown"}`);
  const details = element("sample-details"); details.replaceChildren();
  const values = {
    "MEASUREMENT ID": exact.measurement_id, DEVICE: exact.device_id, CYCLE: exact.cycle_id,
    "RAW BLOCK": exact.block_id, CHANNEL: pinned.series_id, "SERIES ID": identity(pinned),
    "REGISTER": `0x${exact.raw_address.toString(16).toUpperCase()}`,
    "ORIGINAL WORDS": JSON.stringify(exact.raw_words),
    "ORIGINAL STORED VALUE": `${exact.value} ${exact.unit}`,
    "SELECTED VALUE": `${pinned.value} ${pinned.unit}`,
    DERIVATION: pinned.calculated ? JSON.stringify(pinned.derivation) : "Reported decoded measurement",
    "SOURCE MEASUREMENTS": JSON.stringify(pinned.sources || [exact.measurement_id]),
    "REQUEST UTC": exact.request_started_at, "RESPONSE UTC": exact.response_received_at,
    "LATENCY MS": exact.communication_latency_ms,
    CATALOGUE: `${exact.catalogue_id}@${exact.catalogue_version}`,
    "HISTORICAL DEFINITION": pinned.definition_status,
    "CATALOGUE COMPATIBILITY": exact.catalogue_compatibility_status,
    DECODER: exact.decoder_version, COMMUNICATION: exact.communication_outcome,
    DECODING: exact.decode_outcome, STORAGE: exact.storage_outcome,
    SEMANTICS: exact.semantic_status, VALIDATION: exact.validation_status,
    "SIGN STATUS": exact.sign_status,
  };
  for (const [title, value] of Object.entries(values)) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = title; dd.textContent = value ?? "—";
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
  for (const name of ["history-min", "history-max"])
    element(name).addEventListener("change", renderPlot);
  element("copy-sample").addEventListener("click", async () => {
    if (state.selectedEvidence)
      await navigator.clipboard.writeText(JSON.stringify(state.selectedEvidence, null, 2));
  });
}
