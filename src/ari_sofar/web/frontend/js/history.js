import {history as queryHistory, sample as querySample, energy as queryEnergy} from "./api.js";
import {signed} from "./measurements.js";
const SVG = "http://www.w3.org/2000/svg";
const svgNode = (tag, properties = {}) => {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(properties)) node.setAttribute(k, String(v));
  return node;
};
const text = (svg, x, y, value, anchor = "start") => {
  const node = svgNode("text", {x, y, class: "chart-label", "text-anchor": anchor});
  node.textContent = value;
  svg.append(node);
};
export const state = {deviceId: null, channel: null, samples: [], index: -1,
  paused: false, follow: true, end: null, generation: 0, selected: null};
export function resetHistory(deviceId) {
  state.generation++;
  state.deviceId = deviceId;
  state.samples = [];
  state.index = -1;
  state.end = null;
  state.selected = null;
  state.follow = true;
  state.paused = false;
  document.getElementById("sample-details").replaceChildren();
  renderPlot();
}
export async function refreshHistory() {
  if (!state.deviceId || !state.channel || state.paused) return;
  const generation = ++state.generation, deviceId = state.deviceId, channel = state.channel;
  const end = state.follow ? new Date() : new Date(state.end);
  const start = new Date(end.getTime() - Number(document.getElementById("history-window").value) * 1000);
  const page = await queryHistory(deviceId, channel, start.toISOString(), end.toISOString(), 1000, 0);
  if (generation !== state.generation || deviceId !== state.deviceId || channel !== state.channel) return;
  state.samples = page.samples;
  state.end = end.toISOString();
  state.pageLimited = Boolean(page.next_cursor);
  const firstSelection = state.index < 0 && state.samples.length > 0;
  state.index = Math.min(state.index, state.samples.length - 1);
  const energyMeta = document.getElementById("energy-meta");
  if (channel.includes("active_power")) {
    try {
      const energy = await queryEnergy(deviceId, channel, start.toISOString(), end.toISOString());
      if (generation !== state.generation || deviceId !== state.deviceId) return;
      energyMeta.textContent = energy.status === "calculated"
        ? `CALCULATED · +${energy.positive_kwh.toPrecision(5)} / ${energy.negative_kwh.toPrecision(5)} / NET ${energy.net_kwh.toPrecision(5)} kWh · COVERAGE ${(energy.coverage_fraction * 100).toFixed(1)}% · ${energy.excluded_intervals.length} EXCLUDED INTERVALS · LINEAR MODEL`
        : `ENERGY UNAVAILABLE · ${energy.status.replaceAll("_", " ").toUpperCase()}`;
    } catch (error) { energyMeta.textContent = `ENERGY QUERY ERROR · ${error.message}`; }
  } else energyMeta.textContent = "ENERGY · SELECT A REPORTED ACTIVE-POWER CHANNEL";
  document.getElementById("history-count").textContent =
    `${state.samples.length} / ${page.next_cursor ? "MORE AVAILABLE" : state.samples.length}`;
  document.getElementById("history-last").textContent =
    state.samples.at(-1)?.response_received_at || "—";
  document.getElementById("window-label").textContent =
    document.getElementById("history-window").selectedOptions[0].textContent;
  document.getElementById("history-mode").textContent =
    state.follow ? "LIVE FOLLOW" : "HISTORICAL VIEWPORT";
  renderPlot();
  if (firstSelection) select(state.samples.length - 1).catch(console.error);
}
export function renderPlot() {
  const svg = document.getElementById("history-plot");
  svg.replaceChildren();
  const samples = state.samples;
  const earliest = samples[0] ? Date.parse(samples[0].response_received_at) : NaN;
  const last = samples.at(-1) ? Date.parse(samples.at(-1).response_received_at) : NaN;
  const end = state.end ? Date.parse(state.end) : last;
  const start = end - Number(document.getElementById("history-window").value) * 1000;
  const values = samples.map(s => s.value);
  const signedChannel = /(_power_|_current|_candidate)/.test(state.channel || "");
  const extent = Math.max(1, ...values.map(Math.abs));
  let minimum = signedChannel ? -extent : Math.min(...values, 0);
  let maximum = signedChannel ? extent : Math.max(...values, 1);
  if (minimum === maximum) maximum = minimum + 1;
  const x = t => 62 + Math.max(0, Math.min(1, (t - start) / Math.max(1, end - start))) * 680;
  const y = v => 224 - (v - minimum) / (maximum - minimum) * 175;
  for (const f of [0, .25, .5, .75, 1]) {
    const gx = 62 + f * 680;
    svg.append(svgNode("line", {x1: gx, x2: gx, y1: 47, y2: 224, class: "chart-grid"}));
  }
  for (const v of [minimum, 0, maximum]) {
    if (v < minimum || v > maximum) continue;
    svg.append(svgNode("line", {x1: 62, x2: 742, y1: y(v), y2: y(v),
      class: v === 0 ? "chart-zero" : "chart-grid"}));
    text(svg, 55, y(v) - 3, signed(v), "end");
  }
  if (Number.isFinite(start)) {
    text(svg, 62, 250, new Date(start).toISOString().slice(11, 19) + " UTC");
    text(svg, 742, 250, new Date(end).toISOString().slice(11, 19) + " UTC", "end");
  }
  document.getElementById("chart-title").textContent = state.channel || "WAITING FOR CHANNEL";
  document.getElementById("chart-scale").textContent =
    `${samples[0]?.unit || "—"} · ${signedChannel ? "ZERO AXIS" : "OBSERVED RANGE"} · DISCRETE EVIDENCE` +
    (state.pageLimited ? " · PAGE LIMITED TO 1000" : "");
  samples.forEach((point, index) => {
    const px = x(Date.parse(point.response_received_at)), py = y(point.value);
    const node = svgNode("circle", {cx: px, cy: py, r: index === state.index ? 4.3 : 2.4,
      fill: index === state.index ? "#edf3f8" : "#70d7ff", "data-measurement-id": point.measurement_id});
    node.setAttribute("aria-label", `${point.response_received_at} ${signed(point.value)} ${point.unit}`);
    node.addEventListener("click", () => select(index));
    svg.append(node);
  });
  if (!samples.length) text(svg, 90, 130, "NO STORED SAMPLES IN SELECTED WINDOW");
}
export async function select(index) {
  if (index < 0 || index >= state.samples.length) return;
  state.index = index;
  renderPlot();
  const deviceId = state.deviceId, generation = state.generation;
  const item = await querySample(deviceId, state.samples[index].measurement_id);
  if (deviceId !== state.deviceId || generation !== state.generation ||
      state.samples[state.index]?.measurement_id !== item.measurement_id) return;
  state.selected = item;
  const details = document.getElementById("sample-details");
  details.replaceChildren();
  for (const [label, value] of Object.entries({
    DEVICE: item.device_id, CYCLE: item.cycle_id, "RAW BLOCK": item.block_id,
    CHANNEL: item.name, LOCATION: document.getElementById("history-channel").selectedOptions[0]?.dataset.location,
    REGISTER: `0x${item.raw_address.toString(16).toUpperCase()}`,
    WORDS: JSON.stringify(item.raw_words), VALUE: String(item.value), UNIT: item.unit,
    "REQUEST UTC": item.request_started_at, "RESPONSE UTC": item.response_received_at,
    "LATENCY MS": item.communication_latency_ms, CATALOGUE: `${item.catalogue_id}@${item.catalogue_version}`,
    "CATALOGUE COMPATIBILITY": item.catalogue_compatibility_status,
    DECODER: item.decoder_version, COMMUNICATION: item.communication_outcome,
    DECODING: item.decode_outcome, STORAGE: item.storage_outcome,
    SEMANTICS: item.semantic_status, VALIDATION: item.validation_status,
    "SIGN STATUS": item.sign_status,
  })) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = value ?? "—";
    details.append(dt, dd);
  }
}
export function setupHistory() {
  document.getElementById("history-plot").addEventListener("keydown", event => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      select(Math.max(0, Math.min(state.samples.length - 1,
        state.index + (event.key === "ArrowRight" ? 1 : -1))));
    }
  });
  document.getElementById("history-pause").addEventListener("click", event => {
    state.paused = !state.paused;
    event.target.textContent = state.paused ? "RESUME VIEW" : "PAUSE VIEW";
    if (!state.paused) refreshHistory();
  });
  document.getElementById("history-live").addEventListener("click", () => {
    state.follow = true; state.end = null; refreshHistory();
  });
  document.getElementById("history-older").addEventListener("click", () => {
    const first = state.samples[0]?.response_received_at;
    if (!first) return;
    state.follow = false;
    state.end = new Date(Date.parse(first) - 1).toISOString();
    refreshHistory();
  });
  document.getElementById("copy-sample").addEventListener("click", async () => {
    if (state.selected) await navigator.clipboard.writeText(JSON.stringify(state.selected, null, 2));
  });
}
