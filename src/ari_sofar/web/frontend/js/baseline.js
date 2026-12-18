// Timestamped baseline comparison for the main electrical instrument.
// Uses the existing persisted latest-cycle snapshots; never synthesizes values.
import {formatValue} from "./formatting.js";

const STORAGE_KEY = "ari-sofar.baseline.v1";
const WINDOW_MS = 10000;
const MAX_SAMPLES = 900;
const listeners = new Set();

export const BASELINE_FIELDS = Object.freeze([
  ["battery1_power", "Battery power (+ charge)", "W"],
  ["pv_interface_combined_power", "PV input", "W"],
  ["inverter_active_power_total", "Inverter P total", "W"],
  ["inverter_reactive_power_total", "Inverter Q total", "var"],
  ["inverter_active_power_l1", "Inverter P L1", "W"],
  ["inverter_active_power_l2", "Inverter P L2", "W"],
  ["inverter_active_power_l3", "Inverter P L3", "W"],
  ["pcc_active_power_total", "PCC P total", "W"],
  ["pcc_active_power_l1", "PCC P L1", "W"],
  ["pcc_active_power_l2", "PCC P L2", "W"],
  ["pcc_active_power_l3", "PCC P L3", "W"],
  ["pcc_reactive_power_total", "PCC Q total (reported)", "var"],
  ["load_active_power_total", "Signed LOAD total", "W"],
  ["dc_bus_voltage", "DC bus voltage", "V"],
]);

const state = {
  samples: [],
  baseline: null,
  latest: null,
  setup: false,
  elements: {},
};

function finite(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function measure(snapshot, name) {
  const direct = (snapshot?.measurements || []).find(m => m.name === name);
  if (direct) {
    if (direct.capability_status === "unsupported") return null;
    return finite(direct.value);
  }
  const derived = snapshot?.derived?.[name];
  if (derived && !derived.withheld && !derived.withheld_reason)
    return finite(derived.value);
  if (name === "pv_interface_combined_power") {
    const pv1 = finite((snapshot?.measurements || []).find(m => m.name === "pv1_power")?.value);
    const pv2 = finite((snapshot?.measurements || []).find(m => m.name === "pv2_power")?.value);
    if (pv1 !== null && pv2 !== null) return pv1 + pv2;
  }
  if (name === "dc_bus_voltage") {
    const bus = snapshot?.internal?.dc_bus?.measurement;
    if (bus) return finite(bus.value);
  }
  return null;
}

function extract(snapshot) {
  const values = {};
  for (const [key] of BASELINE_FIELDS) values[key] = measure(snapshot, key);
  return values;
}

function maybeRestore() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (parsed?.version !== 1 || !parsed.baseline ||
        typeof parsed.baseline.captured_at !== "string" ||
        typeof parsed.baseline.values !== "object") return;
    state.baseline = parsed.baseline;
  } catch (error) {
    state.baseline = null;
  }
}

function saveBaseline() {
  try {
    if (state.baseline)
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
        version: 1, baseline: state.baseline}));
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch (error) { /* private mode or unavailable storage */ }
}

function mean(values) {
  const numbers = values.filter(value => finite(value) !== null).map(Number);
  if (!numbers.length) return null;
  return numbers.reduce((sum, value) => sum + value, 0) / numbers.length;
}

function formatUtc(value) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  return date.toISOString().slice(11, 19) + " UTC";
}

function formatTime(value) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  return date.toISOString().replace("T", " ").slice(0, 19) + " UTC";
}

function baselineValue(key, comparison) {
  const value = comparison?.[key]?.baseline ?? null;
  return value === null ? null : Number(value);
}

export function recordSnapshot(snapshot, {render = true} = {}) {
  if (!snapshot) return;
  const cycle = snapshot.cycle || {};
  const at = cycle.completed_at || cycle.started_at;
  const t = Date.parse(at || "");
  if (!Number.isFinite(t)) return;
  if (state.samples.length && t <= state.samples[state.samples.length - 1].t) return;
  const values = extract(snapshot);
  state.samples.push({t, at, values});
  if (state.samples.length > MAX_SAMPLES)
    state.samples.splice(0, state.samples.length - MAX_SAMPLES);
  state.latest = {t, at, values};
  // Focus mode hides the measurement workspace; keep recording samples for
  // baseline integrity but do not mutate hidden DOM during focus.
  if (render) renderComparison();
}

export function renderBaseline() {
  renderComparison();
}

export function captureBaseline() {
  if (!state.samples.length) return false;
  const latestT = state.samples[state.samples.length - 1].t;
  let windowSamples = state.samples.filter(sample => latestT - sample.t <= WINDOW_MS);
  if (windowSamples.length < 2) windowSamples = state.samples.slice(-1);
  const values = {};
  for (const [key] of BASELINE_FIELDS)
    values[key] = mean(windowSamples.map(sample => sample.values[key]));
  const first = windowSamples[0], last = windowSamples[windowSamples.length - 1];
  state.baseline = {
    captured_at: new Date().toISOString(),
    latest_sample_at: last.at,
    window_started_at: first.at,
    window_ended_at: last.at,
    window_seconds: Math.max(0, (last.t - first.t) / 1000),
    sample_count: windowSamples.length,
    values,
  };
  saveBaseline();
  renderComparison();
  for (const listener of listeners) {
    try { listener(state.baseline); } catch (error) { console.error(error); }
  }
  window.dispatchEvent(new CustomEvent("ari:baseline-change", {detail: state.baseline}));
  return true;
}

export function clearBaseline() {
  state.baseline = null;
  saveBaseline();
  renderComparison();
  for (const listener of listeners) {
    try { listener(null); } catch (error) { console.error(error); }
  }
  window.dispatchEvent(new CustomEvent("ari:baseline-change", {detail: null}));
}

export function getBaselineState() {
  return state.baseline;
}

export function onBaselineChange(handler) {
  listeners.add(handler);
  return () => listeners.delete(handler);
}

function comparisonFor(key) {
  const baseline = finite(state.baseline?.values?.[key]);
  const current = finite(state.latest?.values?.[key]);
  const cutoff = Date.parse(state.baseline?.captured_at || "");
  const obs = state.baseline && Number.isFinite(cutoff)
    ? mean(state.samples.filter(sample => sample.t > cutoff).map(sample => sample.values[key]))
    : null;
  const difference = baseline !== null && (obs !== null || current !== null)
    ? (obs ?? current) - baseline : null;
  return {baseline, current, observation: obs, difference};
}

export function getBaselineComparison() {
  const result = {};
  for (const [key] of BASELINE_FIELDS) result[key] = comparisonFor(key);
  return result;
}

export function baselineForField(key) {
  return comparisonFor(key);
}

function formatNum(value, unit) {
  if (value === null || value === undefined) return "—";
  return formatValue(value, unit, unit) || `${Number(value).toFixed(2)} ${unit}`;
}

function renderComparison() {
  if (!state.setup) return;
  const e = state.elements;
  const baseline = state.baseline;
  const active = Boolean(baseline);
  if (e.root) {
    e.root.dataset.active = active ? "true" : "false";
    e.root.classList.toggle("is-active", active);
  }
  if (e.stateLabel) e.stateLabel.textContent = active
    ? `Active · ${formatUtc(baseline.window_ended_at || baseline.captured_at)}`
    : "Not captured";
  e.capture.textContent = active ? "Recapture" : "Capture";
  e.capture.title = active
    ? "Recapture the timestamped display-comparison baseline from the current instrument measurements; separate from the server-side experimental research baseline"
    : "Capture a timestamped display-comparison baseline from the current instrument measurements; separate from the server-side experimental research baseline";
  e.clear.textContent = "Clear";
  e.clear.disabled = !active;
  e.body.replaceChildren();
  e.body.hidden = !active;
  if (!active) {
    e.status.textContent = "No baseline captured.";
    return;
  }
  const cutoff = Date.parse(baseline.captured_at || "");
  const obsSamples = Number.isFinite(cutoff)
    ? state.samples.filter(sample => sample.t > cutoff) : [];
  const obsSeconds = obsSamples.length > 1
    ? (obsSamples[obsSamples.length - 1].t - obsSamples[0].t) / 1000 : 0;
  e.status.textContent = `Baseline ${formatTime(baseline.window_ended_at || baseline.captured_at)} · ` +
    `${formatNum(baseline.window_seconds, "s")} / ${baseline.sample_count} samples · ` +
    `observation ${formatNum(obsSeconds, "s")} / ${obsSamples.length} samples`;
  for (const [key, label, unit] of BASELINE_FIELDS) {
    const c = comparisonFor(key);
    const card = document.createElement("div");
    card.className = "baseline-card";
    card.dataset.baselineKey = key;
    const name = document.createElement("div");
    name.className = "baseline-label";
    name.textContent = `${label} · ${unit}`;
    const grid = document.createElement("div");
    grid.className = "baseline-values";
    const add = (tag, title, value) => {
      const wrap = document.createElement("span");
      wrap.title = `${title}: ${value}`;
      const small = document.createElement("small");
      small.textContent = tag;
      const strong = document.createElement("strong");
      strong.textContent = value;
      wrap.append(small, strong);
      return wrap;
    };
    grid.append(
      add("baseline", "Baseline mean", formatNum(c.baseline, unit)),
      add("now", "Current", formatNum(c.current, unit)),
      add("obs mean", "Observation mean since baseline", formatNum(c.observation, unit)));
    const diffWrap = add("Δ", "Observation mean minus baseline",
      c.difference === null ? "—" :
      `${c.difference > 0 ? "+" : ""}${formatNum(c.difference, unit)}`);
    if (c.difference !== null && Math.abs(c.difference) > 0)
      diffWrap.classList.add(c.difference > 0 ? "baseline-up" : "baseline-down");
    grid.append(diffWrap);
    card.append(name, grid);
    e.body.append(card);
  }
}

export function setupBaseline() {
  if (state.setup) return;
  state.setup = true;
  const root = document.getElementById("baseline-strip");
  const stateLabel = document.getElementById("baseline-state");
  const capture = document.getElementById("baseline-capture");
  const clear = document.getElementById("baseline-clear");
  const status = document.getElementById("baseline-status");
  const body = document.getElementById("baseline-comparison");
  if (!capture || !clear || !status || !body) return;
  state.elements = {root, stateLabel, capture, clear, status, body};
  maybeRestore();
  capture.addEventListener("click", () => captureBaseline());
  clear.addEventListener("click", () => clearBaseline());
  renderComparison();
}
