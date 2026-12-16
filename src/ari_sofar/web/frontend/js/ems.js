// Read-only Energy Management research workspace (shadow mode only).
// Presentation only: no physical control buttons, sliders or write endpoints.
import {emsStatus, emsLatest, emsHistory, emsComparison, registry} from "./api.js";
import {formatValue} from "./formatting.js";

let latestStatus = null;
let selectedDeviceId = null;
let historyRangeSeconds = 900;
let historyMetric = "pcc";
let historyStrategy = "zero_pcc";
let latestPayload = null;
let historyPayload = null;
let comparisonPayload = null;
let devicesCache = null;
let loading = false;

const SVG_NS = "http://www.w3.org/2000/svg";

function el(tag, attrs = {}, text = null) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.className = value;
    else if (key === "title") node.title = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value);
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.setAttribute("class", value);
    else node.setAttribute(key, String(value));
  }
  return node;
}

function display(value, name = "", unit = "", signed = true) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `${formatValue(value, name, unit, signed)}${unit ? ` ${unit}` : ""}`;
}

function metricList(items) {
  const dl = el("dl", {className: "ems-grid"});
  for (const [label, value, unavailable] of items) {
    const row = el("div", {className: "ems-metric"});
    row.append(el("dt", {}, label));
    const dd = el("dd", {className: unavailable ? "unavailable" : ""}, value);
    row.append(dd);
    dl.append(row);
  }
  return dl;
}

function badge(value) {
  return el("span", {className: "ems-badge", dataset: {kind: value || "unknown"}},
    value || "unknown");
}

function targetText(target) {
  if (!target) return "—";
  const fields = [target.gdes_w, target.blo_w, target.bup_w];
  if (fields.every(value => value === null || value === undefined)) return "—";
  return `${fields[0] ?? "—"} / ${fields[1] ?? "—"} / ${fields[2] ?? "—"}`;
}

function targetCell(decision, key) {
  const proposed = decision.proposed?.[key];
  const adjusted = decision.adjusted?.[key];
  if (adjusted !== null && adjusted !== undefined && adjusted !== proposed &&
      decision.constraint_status !== "rejected") {
    return `${proposed ?? "—"} → ${adjusted}`;
  }
  if (decision.constraint_status === "rejected") {
    return proposed ?? "—";
  }
  return proposed ?? adjusted ?? "—";
}

async function getDevices() {
  if (devicesCache) return devicesCache;
  try {
    const result = await registry();
    devicesCache = result.devices || [];
  } catch (error) {
    devicesCache = [];
  }
  return devicesCache;
}

export function updateEmsVisibility(status) {
  latestStatus = status;
  const button = document.getElementById("ems-open");
  const summary = document.getElementById("ems-summary");
  if (!button) return;
  const enabled = Boolean(status?.enabled);
  button.hidden = !enabled;
  if (summary) summary.textContent = enabled
    ? (status.shadow_only ? "Shadow" : status.mode || "Research")
    : "Disabled";
  if (!enabled) {
    const drawer = document.querySelector('[data-drawer="ems"]');
    if (drawer) drawer.hidden = true;
  }
}

export async function setupEms() {
  try {
    const status = await emsStatus();
    updateEmsVisibility(status);
    if (status.enabled) {
      const button = document.getElementById("ems-open");
      if (button) button.title = "Energy management research workspace: shadow mode — no physical control";
    }
  } catch (error) {
    updateEmsVisibility({enabled: false});
  }
}

function renderStatus(payload) {
  const frame = payload.frame || {};
  const validation = frame.validation || {};
  const decisions = payload.decisions || [];
  const lastDecision = decisions.reduce((latest, item) =>
    !latest || String(item.decision_timestamp || "") > String(latest) ?
      item.decision_timestamp : latest, null);
  const frameRecord = payload.frame_record || {};
  const state = payload.metrics?.inverter_operating_state;
  const stateText = state === null || state === undefined ? "—" :
    `${state} (${state === 2 ? "On-grid" : state === 3 ? "EPS/off-grid" :
      "operating state code"})`;
  const storageMode = payload.metrics?.energy_management_mode;
  const modeText = storageMode === null || storageMode === undefined ? "—" :
    (storageMode === 0 ? "0 · self-use" : storageMode === 3 ? "3 · Passive" :
      `${storageMode}`);
  const section = el("section", {className: "ems-section"});
  section.append(el("h3", {}, "Research status"));
  section.append(metricList([
    ["Selected inverter", payload.device_name || payload.device_id, false],
    ["Current SOFAR operating mode", stateText, state === null || state === undefined],
    ["Energy storage mode", modeText, storageMode === null || storageMode === undefined],
    ["EMS execution mode", payload.enabled ? `${payload.mode} (no physical control)` : "disabled", !payload.enabled],
    ["Measurement validity", frameRecord.validation_status ||
      validation.status || "—", !(frameRecord.validation_status || validation.status)],
    ["Active strategies", (payload.active_strategies || []).join(", ") || "—",
      !(payload.active_strategies || []).length],
    ["Decision interval", payload.decision_interval_s == null ? "—" :
      `${payload.decision_interval_s} s`, payload.decision_interval_s == null],
    ["Last decision timestamp", lastDecision || frameRecord.reference_time || "—",
      !(lastDecision || frameRecord.reference_time)],
  ]));
  if (!payload.database_available) {
    section.append(el("p", {className: "ems-note"},
      "EMS research database is not available yet; no shadow decisions have been recorded."));
  } else if (!payload.frame) {
    section.append(el("p", {className: "ems-note"},
      "No stored EMS research frame for this device yet. Decision targets are hypothetical only."));
  }
  return section;
}

function renderConditions(payload) {
  const metrics = payload.metrics || {};
  const section = el("section", {className: "ems-section"});
  section.append(el("h3", {}, "Electrical operating conditions · actual measurements"));
  const items = [
    ["PCC L1", display(metrics.pcc_l1_active_power_w, "pcc", "W")],
    ["PCC L2", display(metrics.pcc_l2_active_power_w, "pcc", "W")],
    ["PCC L3", display(metrics.pcc_l3_active_power_w, "pcc", "W")],
    ["Aggregate PCC", display(metrics.pcc_total_w, "pcc", "W")],
    ["Positive phase power", display(metrics.pcc_positive_phase_power_w, "pcc", "W", false)],
    ["Negative phase power", display(metrics.pcc_negative_phase_power_w, "pcc", "W")],
    ["Opposing power", display(metrics.pcc_opposing_power_w, "pcc", "W", false)],
    ["Phase spread", display(metrics.pcc_phase_spread_w, "pcc", "W", false)],
    ["Phase cancellation", display(metrics.phase_cancellation, "phase_cancellation", "", false)],
    ["Battery power", display(metrics.battery_power_w, "battery_power", "W")],
    ["PV power", display(metrics.pv_power_w, "pv_power", "W", false)],
    ["DC bus voltage", display(metrics.dc_bus_voltage_v, "voltage", "V", false)],
  ].map(([label, value]) => [label, value, value === "—"]);
  section.append(metricList(items));
  section.append(el("p", {className: "ems-note"},
    "Normalized signs: PCC + import / − export; battery + charge / − discharge. " +
    "PCC phase powers are not inverter terminal powers; cancellation is descriptive " +
    "and never proves efficiency or generation."));
  return section;
}

function renderStrategies(payload) {
  const section = el("section", {className: "ems-section"});
  section.append(el("h3", {}, "Strategy comparison · hypothetical shadow targets"));
  const table = el("table", {className: "ems-table"});
  table.id = "ems-strategy-table";
  const head = el("tr");
  for (const title of ["Strategy", "Version", "Gdes (W)", "Blo (W)", "Bup (W)",
                       "Validity", "Constraint", "Reason", "Simulation"]) {
    head.append(el("th", {}, title));
  }
  table.append(head);
  const decisions = payload.decisions || [];
  if (!decisions.length) {
    const row = el("tr");
    const cell = el("td", {colspan: 9, className: "ems-empty"},
      "No strategy decisions stored for this device.");
    row.append(cell);
    table.append(row);
  }
  for (const decision of decisions) {
    const row = el("tr");
    row.dataset.strategy = decision.strategy_id;
    row.append(el("td", {}, decision.strategy_id));
    row.append(el("td", {}, decision.strategy_version || "—"));
    row.append(el("td", {className: "numeric"}, targetCell(decision, "gdes_w")));
    row.append(el("td", {className: "numeric"}, targetCell(decision, "blo_w")));
    row.append(el("td", {className: "numeric"}, targetCell(decision, "bup_w")));
    row.append(el("td", {}, null));
    row.lastChild.append(badge(decision.validity_status));
    row.append(el("td", {}, null));
    row.lastChild.append(badge(decision.constraint_status));
    row.append(el("td", {}, decision.reason || "—"));
    row.append(el("td", {}, decision.simulation?.status || "—"));
    table.append(row);
  }
  section.append(table);
  section.append(el("p", {className: "ems-note"},
    "Values shown are requested → constraint-adjusted targets in normalized watts; " +
    "they are not transmitted to the inverter. Observe/analysis-only strategies " +
    "intentionally propose no command. Equal battery bounds are an unverified research hypothesis."));
  return section;
}

function seriesValue(point, series) {
  if (series.metric) return point.metrics?.[series.metric] ?? null;
  if (series.decisionField) {
    const decision = (point.decisions || []).find(item =>
      item.strategy_id === historyStrategy) ||
      (point.decisions || []).find(item => item.proposed || item.adjusted);
    if (!decision) return null;
    const target = decision.adjusted || decision.proposed;
    if (!target) return null;
    return target[series.decisionField] ?? null;
  }
  return null;
}

function seriesForMetric() {
  if (historyMetric === "pcc") {
    return [
      {key: "l1", label: "PCC L1", metric: "pcc_l1_active_power_w", cls: "ems-series-l1", legend: "l1", unit: "W"},
      {key: "l2", label: "PCC L2", metric: "pcc_l2_active_power_w", cls: "ems-series-l2", legend: "l2", unit: "W"},
      {key: "l3", label: "PCC L3", metric: "pcc_l3_active_power_w", cls: "ems-series-l3", legend: "l3", unit: "W"},
      {key: "total", label: "Aggregate PCC", metric: "pcc_total_w", cls: "ems-series-total", legend: "total", unit: "W"},
    ];
  }
  if (historyMetric === "battery") {
    return [
      {key: "actual", label: "Actual battery", metric: "battery_power_w", cls: "ems-series-battery", legend: "battery", unit: "W"},
      {key: "blo", label: "Proposed Blo", decisionField: "blo_w", cls: "ems-series-blo", legend: "blo", unit: "W"},
      {key: "bup", label: "Proposed Bup", decisionField: "bup_w", cls: "ems-series-bup", legend: "bup", unit: "W"},
      {key: "gdes", label: "Proposed Gdes", decisionField: "gdes_w", cls: "ems-series-gdes", legend: "gdes", unit: "W"},
    ];
  }
  if (historyMetric === "gdes") {
    return [{key: "gdes", label: "Proposed Gdes", decisionField: "gdes_w", cls: "ems-series-gdes", legend: "gdes", unit: "W"}];
  }
  if (historyMetric === "cancellation") {
    return [{key: "cancel", label: "Phase cancellation", metric: "phase_cancellation", cls: "ems-series-cancel", legend: "cancel", unit: ""}];
  }
  return [{key: "dcbus", label: "DC bus voltage", metric: "dc_bus_voltage_v", cls: "ems-series-dcbus", legend: "dcbus", unit: "V"}];
}

function renderChart(container) {
  container.replaceChildren();
  const points = historyPayload?.points || [];
  const series = seriesForMetric();
  const controls = el("div", {className: "ems-controls"});
  const metricLabel = el("label", {}, "Trend view ");
  const metricSelect = el("select", {id: "ems-history-metric"});
  for (const [value, label] of [
    ["pcc", "PCC phases + aggregate"],
    ["battery", "Battery actual + proposed bounds/Gdes"],
    ["gdes", "Proposed Gdes"],
    ["cancellation", "Phase cancellation"],
    ["dcbus", "DC bus voltage"],
  ]) {
    const option = el("option", {value}, label);
    if (value === historyMetric) option.selected = true;
    metricSelect.append(option);
  }
  metricLabel.append(metricSelect);
  const rangeLabel = el("label", {}, "Range ");
  const rangeSelect = el("select", {id: "ems-history-range"});
  for (const [value, label] of [["300", "5 min"], ["900", "15 min"],
                                ["3600", "60 min"], ["21600", "6 h"]]) {
    const option = el("option", {value}, label);
    if (Number(value) === historyRangeSeconds) option.selected = true;
    rangeSelect.append(option);
  }
  rangeLabel.append(rangeSelect);
  const strategyLabel = el("label", {}, "Hypothetical strategy ");
  const strategySelect = el("select", {id: "ems-history-strategy"});
  for (const value of ["zero_pcc", "charge_only", "fixed_battery_power",
                       "phase_aware_research", "observe_autonomous"]) {
    const option = el("option", {value}, value);
    if (value === historyStrategy) option.selected = true;
    strategySelect.append(option);
  }
  strategyLabel.append(strategySelect);
  controls.append(metricLabel, rangeLabel, strategyLabel);
  container.append(controls);
  const chartWrap = el("div", {className: "ems-chart-wrap"});
  const svg = svgEl("svg", {className: "ems-chart", viewBox: "0 0 900 230",
    role: "img", "aria-label": "EMS research history chart"});
  svg.id = "ems-history-plot";
  chartWrap.append(svg);
  const legend = el("div", {className: "ems-legend", id: "ems-history-legend"});
  for (const item of series) {
    legend.append(el("span", {}, null));
    const last = legend.lastChild;
    const swatch = el("i", {className: item.legend});
    last.append(swatch, document.createTextNode(item.label));
  }
  chartWrap.append(legend);
  container.append(chartWrap);
  const timestamps = points.map(point => Date.parse(point.timestamp))
    .filter(Number.isFinite);
  if (!points.length || !timestamps.length) {
    container.append(el("p", {className: "ems-empty"},
      "No stored EMS research frames in the selected historical range. " +
      "Offline replay or shadow mode is required to populate this view."));
  } else {
    const width = 900, height = 230, padL = 52, padR = 12, padT = 10, padB = 22;
    const tMin = Math.min(...timestamps), tMax = Math.max(...timestamps);
    const allValues = [];
    const seriesPoints = series.map(item => {
      const values = points.map(point => ({time: Date.parse(point.timestamp),
        value: seriesValue(point, item), point})).filter(item2 =>
        Number.isFinite(item2.time) && item2.value !== null &&
        item2.value !== undefined && Number.isFinite(Number(item2.value)));
      for (const item2 of values) allValues.push(Number(item2.value));
      return {series: item, points: values};
    });
    if (!allValues.length) {
      container.append(el("p", {className: "ems-empty"},
        "The selected chart series has no available stored values in this range. " +
        "Missing values are preserved as gaps, never zero."));
    } else {
      let yMin = Math.min(...allValues, 0), yMax = Math.max(...allValues, 0);
      if (yMin === yMax) { yMin -= 1; yMax += 1; }
      const span = yMax - yMin;
      yMin -= span * 0.05; yMax += span * 0.05;
      const xScale = time => tMax === tMin ? padL + (width - padL - padR) / 2 :
        padL + ((time - tMin) / (tMax - tMin)) * (width - padL - padR);
      const yScale = value => padT + ((yMax - value) / (yMax - yMin)) * (height - padT - padB);
      const grid = svgEl("g");
      for (const fraction of [0, 0.25, 0.5, 0.75, 1]) {
        const value = yMin + fraction * (yMax - yMin);
        const y = yScale(value);
        grid.append(svgEl("line", {className: "ems-grid-line",
          x1: padL, x2: width - padR, y1: y, y2: y}));
        const label = svgEl("text", {x: 4, y: y + 3, fill: "var(--muted)",
          "font-size": "10", "font-family": "monospace"});
        label.textContent = value.toFixed(Math.abs(value) < 10 ? 2 : 0);
        grid.append(label);
      }
      svg.append(grid);
      if (yMin <= 0 && yMax >= 0) {
        svg.append(svgEl("line", {className: "ems-zero", x1: padL,
          x2: width - padR, y1: yScale(0), y2: yScale(0)}));
      }
      svg.append(svgEl("line", {className: "ems-axis", x1: padL,
        x2: padL, y1: padT, y2: height - padB}));
      svg.append(svgEl("line", {className: "ems-axis", x1: padL,
        x2: width - padR, y1: height - padB, y2: height - padB}));
      const startLabel = svgEl("text", {x: padL, y: height - 6,
        fill: "var(--muted)", "font-size": "9", "font-family": "monospace"});
      startLabel.textContent = new Date(tMin).toISOString().slice(11, 19) + "Z";
      const endLabel = svgEl("text", {x: width - padR, y: height - 6,
        fill: "var(--muted)", "font-size": "9", "font-family": "monospace",
        "text-anchor": "end"});
      endLabel.textContent = new Date(tMax).toISOString().slice(11, 19) + "Z";
      svg.append(startLabel, endLabel);
      const intervals = [];
      for (let index = 1; index < timestamps.length; index++)
        intervals.push(timestamps[index] - timestamps[index - 1]);
      const sorted = intervals.filter(value => value > 0).sort((a, b) => a - b);
      const median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 1000;
      const gapThreshold = Math.max(5000, median * 3);
      for (const item of seriesPoints) {
        let path = "";
        let previousTime = null;
        for (const point of item.points) {
          if (previousTime !== null && point.time - previousTime > gapThreshold) {
            path += " M ";
          } else if (previousTime !== null) {
            path += " L ";
          } else {
            path += "M ";
          }
          path += `${xScale(point.time).toFixed(2)} ${yScale(point.value).toFixed(2)} `;
          previousTime = point.time;
          svg.append(svgEl("circle", {className: `ems-point ${item.series.cls}`,
            cx: xScale(point.time).toFixed(2), cy: yScale(point.value).toFixed(2),
            r: 2.2, stroke: "none", fill: "currentColor"}));
        }
        if (path) {
          svg.append(svgEl("path", {className: `ems-series ${item.series.cls}`,
            d: path.trim(), "data-series": item.series.key}));
        }
      }
    }
  }
  metricSelect.addEventListener("change", () => {
    historyMetric = metricSelect.value;
    renderChart(container);
  });
  rangeSelect.addEventListener("change", () => {
    historyRangeSeconds = Number(rangeSelect.value);
    refreshHistory().then(() => renderChart(container)).catch(() => {});
  });
  strategySelect.addEventListener("change", () => {
    historyStrategy = strategySelect.value;
    renderChart(container);
  });
}

function renderHistory(payload) {
  const section = el("section", {className: "ems-section"});
  section.append(el("h3", {}, "Historical analysis · stored research frames"));
  section.append(el("p", {className: "ems-note"},
    "Exact stored timestamps with gaps preserved; no resampling. Proposed values are hypothetical."));
  const chartHost = el("div", {id: "ems-history-host"});
  section.append(chartHost);
  renderChart(chartHost);
  return section;
}

function renderComparison(payload) {
  const section = el("section", {className: "ems-section"});
  section.append(el("h3", {}, "ARI versus Labor · descriptive comparison"));
  if (!payload || !payload.enabled) {
    section.append(el("p", {className: "ems-empty"},
      "EMS research comparison is disabled (disabled by default)."));
    return section;
  }
  const overlap = payload.overlap || {};
  const summary = el("div", {className: "ems-controls"});
  summary.append(el("span", {}, `Device A: ${payload.device_a || "—"}`));
  summary.append(el("span", {}, `Device B: ${payload.device_b || "—"}`));
  summary.append(el("span", {}, overlap.overlapping
    ? `Overlap: ${overlap.start || "—"} → ${overlap.end || "—"}`
    : "No overlapping measurement windows"));
  section.append(summary);
  const table = el("table", {className: "ems-table"});
  table.id = "ems-comparison-table";
  const head = el("tr");
  for (const title of ["Metric", "Device A mean", "Device B mean",
                       "Difference A − B", "Comparison status"]) {
    head.append(el("th", {}, title));
  }
  table.append(head);
  const metrics = payload.metrics || {};
  const keys = Object.keys(metrics);
  if (!keys.length) {
    const row = el("tr");
    row.append(el("td", {colspan: 5, className: "ems-empty"},
      (payload.limitations || []).join(", ") || "No comparison data available."));
    table.append(row);
  }
  for (const key of keys) {
    const item = metrics[key];
    const row = el("tr");
    row.dataset.metric = key;
    row.append(el("td", {}, key));
    row.append(el("td", {className: "numeric"},
      display(item.device_a?.mean, key, key.includes("voltage") ? "V" :
        key.includes("pct") ? "%" : "W", true)));
    row.append(el("td", {className: "numeric"},
      display(item.device_b?.mean, key, key.includes("voltage") ? "V" :
        key.includes("pct") ? "%" : "W", true)));
    row.append(el("td", {className: "numeric"},
      display(item.difference_a_minus_b, key, "", true)));
    row.append(el("td", {}, item.comparison_status || "—"));
    table.append(row);
  }
  section.append(table);
  if ((payload.limitations || []).length) {
    section.append(el("p", {className: "ems-note"},
      `Limitations: ${payload.limitations.join(", ")}. ` +
      "Comparisons are descriptive only; no causation is inferred."));
  }
  section.append(el("p", {className: "ems-note"},
    "Consistent normalized signs and units: PCC + import / − export; battery + charge / − discharge; " +
    "phase cancellation is descriptive, not efficiency or generation."));
  return section;
}

async function refreshHistory() {
  if (!selectedDeviceId) return;
  const end = new Date();
  const start = new Date(end.getTime() - historyRangeSeconds * 1000);
  historyPayload = await emsHistory(selectedDeviceId, start.toISOString(),
    end.toISOString(), 600);
}

export async function loadEmsWorkspace(deviceId) {
  const host = document.getElementById("ems-body");
  if (!host) return;
  selectedDeviceId = deviceId;
  if (loading) return;
  loading = true;
  try {
    host.replaceChildren(el("p", {className: "ems-empty"},
      "Loading read-only EMS research evidence; no device request is made."));
    const status = await emsStatus();
    updateEmsVisibility(status);
    host.replaceChildren();
    const authority = el("div", {className: "ems-authority"});
    authority.append(el("span", {}, "Shadow mode — no physical control"));
    authority.append(el("span", {},
      status.enabled ? "Read-only research workspace · hypothetical targets only" :
        "EMS research disabled by default"));
    host.append(authority);
    if (!status.enabled) {
      host.append(el("p", {className: "ems-empty"},
        "Enable a separate EMS research configuration in shadow mode to populate " +
        "this workspace. No physical control mode exists in this software."));
      return;
    }
    latestPayload = await emsLatest(deviceId);
    await refreshHistory();
    const devices = await getDevices();
    const other = devices.find(device => device.id !== deviceId) || devices.find(device => device.id === deviceId);
    if (other) {
      const end = new Date();
      const start = new Date(end.getTime() - Math.max(historyRangeSeconds, 900) * 1000);
      try {
        comparisonPayload = await emsComparison(deviceId, other.id,
          start.toISOString(), end.toISOString());
      } catch (error) {
        comparisonPayload = {enabled: true, device_a: deviceId, device_b: other.id,
          metrics: {}, limitations: [error?.message || "comparison unavailable"]};
      }
    } else {
      comparisonPayload = {enabled: true, device_a: deviceId, device_b: null,
        metrics: {}, limitations: ["second_device_not_configured"]};
    }
    host.append(
      renderStatus(latestPayload),
      renderConditions(latestPayload),
      renderStrategies(latestPayload),
      renderHistory(historyPayload),
      renderComparison(comparisonPayload),
    );
  } catch (error) {
    host.replaceChildren(el("p", {className: "ems-empty"},
      `EMS research workspace data failed: ${error?.message || "unknown error"}`));
  } finally {
    loading = false;
  }
}
