// SOFAR labels map to stable catalogue IDs, never to inferred flow directions.
import {formatValue, normalizeUnit} from "./formatting.js";
import {localHistory as queryLocalHistory,
  batteryEnergyBalance}
  from "./api.js";
import {quantityOf, electricalPresentation, applyElectricalValue,
  activePowerDirection} from "./color-semantics.js";
import {attachPanel, pcuStateLabel, isPanelContentHidden,
  onPanelExpanded} from "./workspace.js";
import {AcPersistence} from "./ac-persistence.js";
import {applyMeasurementIndicator, measurementIndicator}
  from "./measurement-presentation.js";
import {pageHidden} from "./refresh-scheduler.js";

const acPersistence = new AcPersistence();
let acAnimationFrame = null;
const GROUP_QUANTITY = {
  inverter_current: "current", pcc_current: "current",
  inverter_active_power: "active", pcc_active_power: "active",
  load_active_power: "active", load_active_power_total: "active",
  inverter_apparent_power: "apparent", inverter_calculated_pf: "pf",
  pv_voltage: "voltage", pv_current: "current", pv_power: "active",
  pv_total_power: "active", battery_voltage: "voltage",
  battery_current: "current", battery_power: "active",
};
const AC_METER_GROUPS = {
  inverter_current: {unit: "A", min: 0.25, signed: false},
  pcc_current: {unit: "A", min: 0.25, signed: false},
  inverter_active_power: {unit: "W", min: 50, signed: true},
  pcc_active_power: {unit: "W", min: 50, signed: true},
  load_active_power: {unit: "W", min: 50, signed: true},
  load_active_power_total: {unit: "W", min: 50, signed: true},
  inverter_apparent_power: {unit: "VA", min: 50, signed: false},
  inverter_calculated_pf: {unit: "", min: 1, signed: true, pf: true},
};
const LOAD_PROVENANCE_NOTES = {
  load_active_power_total:
    "Signed AC LOAD/EPS total 0x0504 (I16 x0.01 kW = 10 W/LSB); " +
    "documented consumption positive / feedback negative, sign unvalidated locally; " +
    "register-reported total independent of calculated L1-L3 phase sum; " +
    "distinct from unsigned system LOAD 0x04AF",
  load_active_power_l1:
    "Signed AC LOAD/EPS L1 0x050C (I16 x0.01 kW = 10 W/LSB); " +
    "documented consumption positive / feedback negative, sign unvalidated locally; " +
    "one of four sequential AC LOAD/EPS reads; not unsigned system LOAD 0x04AF",
  load_active_power_l2:
    "Signed AC LOAD/EPS L2 0x0514 (I16 x0.01 kW = 10 W/LSB); " +
    "documented consumption positive / feedback negative, sign unvalidated locally; " +
    "one of four sequential AC LOAD/EPS reads; not unsigned system LOAD 0x04AF",
  load_active_power_l3:
    "Signed AC LOAD/EPS L3 0x051C (I16 x0.01 kW = 10 W/LSB); " +
    "documented consumption positive / feedback negative, sign unvalidated locally; " +
    "one of four sequential AC LOAD/EPS reads; not unsigned system LOAD 0x04AF",
};
const DC_METER_GROUPS = Object.freeze({
  pv_voltage: {unit: "V", min: 50, signed: false},
  pv_current: {unit: "A", min: 0.1, signed: false},
  pv_power: {unit: "W", min: 50, signed: false},
  pv_total_power: {unit: "W", min: 50, signed: false},
  battery_voltage: {unit: "V", min: 50, signed: false},
  battery_current: {unit: "A", min: 1, signed: true},
  battery_power: {unit: "W", min: 50, signed: true},
});

const AC_PHASES = ["l1", "l2", "l3", "total"];
const AC_MATRICES = [
  {
    location: "inverter", title: "Inverter AC",
    rows: [
      {label: "Voltage", channel: p => p === "total" ? null : `ac_voltage_${p}`},
      {label: "Current", channel: p => p === "total" ? null : `inverter_current_${p}`, meter: "unsigned", group: "inverter_current"},
      {label: "Active power", channel: p => `inverter_active_power_${p}`, meter: "signed", group: "inverter_active_power"},
      {label: "Reactive power", channel: p => `inverter_reactive_power_${p}`},
      {label: "Power factor", channel: p => p === "total" ? "power_factor_total_reported" :
        `inverter_power_factor_${p}_candidate`},
      {label: "Reported S", channel: p => p === "total" ?
        "inverter_apparent_power_total_reported" : null},
      {label: "Apparent S", channel: p => p === "total" ? null :
        `inverter_apparent_power_${p}`, calc: true, meter: "unsigned", group: "inverter_apparent_power"},
      {label: "Nonactive N", channel: p => p === "total" ? null :
        `inverter_non_active_power_${p}`, diagnosticChannel: p => p === "total" ? null :
        `inverter_diagnostic_non_active_power_${p}`, calc: true,
       alternate: p => p === "total" ? null :
        `inverter_estimated_reactive_power_${p}`,
       alternateDiagnostic: p => p === "total" ? null :
        `inverter_diagnostic_estimated_reactive_power_${p}`,
       alternateLabel: "Estimated |Q|"},
      {label: "Calculated PF", channel: p => p === "total" ? null :
        `inverter_calculated_pf_${p}`, diagnosticChannel: p => p === "total" ? null :
        `inverter_diagnostic_pf_${p}`, calc: true, meter: "signed",
        group: "inverter_calculated_pf"},
    ],
  },
  {
    location: "pcc", title: "Grid (PCC)",
    rows: [
      {label: "Voltage (est.)", channel: p => p === "total" ? null :
        `pcc_voltage_estimated_${p}`, calc: true},
      {label: "Current", channel: p => p === "total" ? null : `pcc_current_${p}`,
       meter: "unsigned", group: "pcc_current"},
      {label: "Active power", channel: p => `pcc_active_power_${p}`, meter: "signed", group: "pcc_active_power"},
      {label: "Reactive power", channel: p => `pcc_reactive_power_${p}`},
      {label: "Power factor", channel: p => p === "total" ? null :
        `pcc_power_factor_${p}`},
      {label: "Calculated PF", channel: p => p === "total" ? null :
        `pcc_calculated_pf_${p}`, calc: true},
      {label: "Reported S", channel: p => p === "total" ?
        "pcc_apparent_power_total_reported" : null},
      {label: "Apparent S (est.)", channel: p => p === "total" ? null :
        `pcc_apparent_power_${p}`, calc: true},
      {label: "Nonactive N (est.)", channel: p => p === "total" ? null :
        `pcc_non_active_power_${p}`, calc: true,
       alternate: p => p === "total" ? null :
        `pcc_estimated_reactive_power_${p}`,
       alternateLabel: "Estimated |Q|"},
    ],
  },
  {
    location: "load", title: "AC LOAD / EPS",
    rows: [
      {label: "Active power", channel: p => `load_active_power_${p}`,
       meter: "signed", group: "load_active_power",
       totalMeter: true, totalGroup: "load_active_power_total",
       title: "Signed AC LOAD/EPS active power; 0x0504 total and 0x050C/0x0514/0x051C phases; " +
         "I16 x0.01 kW = 10 W/LSB; documented consumption positive / feedback negative, " +
         "sign unvalidated locally; total is register-reported independently of phase sum; " +
         "distinct from unsigned system LOAD 0x04AF"},
    ],
  },
];
const AC_KEYS = [
  ["inverter_active_power_total", "Inverter AC · active power"],
  ["pcc_active_power_total", "Grid (PCC) · active power"],
  ["ac_frequency", "Frequency"],
];
const batteryElectrical = [["Voltage", "battery1_voltage"], ["Current", "battery1_current"],
  ["Power", "battery1_power"]];
const batteryStatus = [["State of charge (SOC)", "battery1_soc"],
  ["State of health (SOH)", "battery1_soh"], ["Temperature", "battery1_temperature"]];

const BATTERY_COMPARISON_CHANNELS = [
  "battery1_soc", "battery1_voltage", "battery1_current", "battery1_power",
  "battery1_temperature", "battery1_soh", "bms_soc", "bms_soh",
  "bms_total_voltage", "bms_total_current", "bms_cell_average_temperature",
  "bms_realtime_capacity", "integrated_battery_charge_wh",
  "integrated_battery_discharge_wh", "integrated_battery_net_wh",
];
const BATTERY_COMPARISON_RAW_CHANNELS = Object.freeze(
  BATTERY_COMPARISON_CHANNELS.filter(name => !name.startsWith("integrated_")));
const BATTERY_COMPARISON_ENERGY_CHANNELS = Object.freeze(
  BATTERY_COMPARISON_CHANNELS.filter(name => name.startsWith("integrated_")));
const BATTERY_COMPARISON_WINDOW_MS = 75000;
let batteryComparisonDeviceId = null;
let batteryComparisonFetchedAt = 0;
let batteryComparisonSeq = 0;
let batteryComparisonController = null;
const BATTERY_COMPARISON_ROWS = [
  ["SOC", "soc", "Inverter battery SOC (0x0608) vs BMS pack SOC (0x9012)"],
  ["Δ SOC (BMS − inverter)", "dsoc", "Calculated only from paired same-snapshot SOC values; not a calibrated agreement"],
  ["Voltage", "voltage", "Inverter battery interface voltage (0x0604) vs BMS pack total voltage (0x900F)"],
  ["Current", "current", "Inverter battery current (0x0605) vs BMS pack current (0x9010); BMS firmware-specific scale verified from raw words; sign and measurement point unresolved"],
  ["Power", "power", "Inverter battery power (0x0606) vs BMS V×I display candidate from firmware-scaled voltage×current; no BMS power register is recorded"],
  ["Temperature", "temperature", "Inverter battery interface temperature (0x0607) vs BMS cell average temperature (0x9011); firmware-specific scale verified from raw words"],
  ["SOH", "soh", "Inverter battery SOH (0x0609) vs BMS pack realtime SOH (0x9013)"],
  ["BMS capacity", "capacity", "BMS realtime capacity (0x900E) firmware-scaled value; physical unit (0.1% vs 0.1Ah) unresolved; raw word preserved"],
];
const BATTERY_COMPARISON_INVERTER_CHANNELS = Object.freeze([
  "battery1_soc", "battery1_voltage", "battery1_current", "battery1_power",
  "battery1_temperature", "battery1_soh",
]);
const BATTERY_COMPARISON_NOTE_OMARCHY =
  "Inverter values are the inverter battery interface; BMS values are shared local-acquisition pack telemetry (†). BMS scaling is firmware-specific and verified from the inverter firmware response builder: ARI V120005 documented scales; Labor V112351 capacity ×0.1, current ×0.01 A and temperature ×1 °C from preserved raw words. The 0x900E capacity unit (0.1% vs 0.1Ah) and 0x9010 current sign/measurement point remain unresolved; raw evidence is preserved. BMS power is a V×I display candidate only. Locally integrated energy is integrated by the shared local-acquisition recorder for both ARI and Labor and remains separate from device-reported energy counters in Battery information and History › Device energy counters.";
function comparisonCell() {
  const cell = document.createElement("td");
  const strong = document.createElement("strong");
  strong.textContent = "—";
  const unit = document.createElement("span");
  unit.className = "unit";
  const indicator = document.createElement("sup");
  indicator.className = "measurement-indicator is-empty";
  indicator.setAttribute("aria-hidden", "true");
  cell.append(strong, unit, indicator);
  return cell;
}
function buildBatteryComparison(battery) {
  const section = document.createElement("section");
  section.className = "battery-comparison";
  section.dataset.batteryComparison = "";
  section.hidden = true;
  section.setAttribute("aria-label", "Inverter and BMS battery comparison");
  const header = document.createElement("header");
  const title = document.createElement("h3");
  title.textContent = "Inverter vs BMS battery comparison";
  const meta = document.createElement("span");
  meta.className = "battery-comparison-meta";
  meta.dataset.batteryComparisonMeta = "";
  meta.textContent = "Persistent Omarchy history not loaded";
  header.append(title, meta);
  const table = document.createElement("table");
  table.className = "battery-comparison-table";
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const [text, detail] of [
    ["Quantity", ""],
    ["Inverter battery interface", "0x0604 block · charge-positive"],
    ["BMS pack telemetry †", "0x900E/8 · firmware-scaled · raw preserved"],
  ]) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = text;
    if (detail) {
      const small = document.createElement("small");
      small.textContent = detail;
      th.append(small);
    }
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = document.createElement("tbody");
  for (const [label, key, note] of BATTERY_COMPARISON_ROWS) {
    const tr = document.createElement("tr");
    tr.dataset.batteryPair = key;
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = label;
    th.title = note;
    const inverter = comparisonCell();
    inverter.dataset.batterySide = "inverter";
    const bms = comparisonCell();
    bms.dataset.batterySide = "bms";
    tr.append(th, inverter, bms);
    tbody.append(tr);
  }
  table.append(thead, tbody);
  const gloss = document.createElement("p");
  gloss.className = "battery-comparison-gloss";
  gloss.textContent = "Markers: * calculated · † unvalidated source · ≈ estimated · " +
    "raw = raw count (physical unit unresolved) · pp = percentage points";
  gloss.title = "Markers follow the shared measurement legend. BMS capacity is a " +
    "firmware-scaled raw count whose physical unit remains unresolved; Δ SOC is " +
    "shown in percentage points (pp).";
  const energy = document.createElement("div");
  energy.className = "battery-energy";
  const energyHeading = document.createElement("h4");
  energyHeading.textContent = "Locally integrated battery energy";
  const energySource = document.createElement("span");
  energySource.dataset.batteryEnergySource = "";
  energySource.textContent = "Omarchy recorder · not device counters";
  energy.append(energyHeading, energySource);
  const energyGrid = document.createElement("div");
  energyGrid.className = "battery-energy-grid";
  for (const [label, key] of [["Charge", "echg"], ["Discharge", "edis"], ["Net", "enet"]]) {
    const item = document.createElement("div");
    item.className = "battery-energy-item";
    item.dataset.batteryEnergy = key;
    const name = document.createElement("span");
    name.textContent = label;
    const strong = document.createElement("strong");
    strong.textContent = "—";
    const unit = document.createElement("span");
    unit.className = "unit";
    const indicator = document.createElement("sup");
    indicator.className = "measurement-indicator is-empty";
    indicator.setAttribute("aria-hidden", "true");
    item.append(name, strong, unit, indicator);
    energyGrid.append(item);
  }
  energy.append(energyGrid);
  const note = document.createElement("details");
  note.className = "battery-comparison-note";
  note.open = false;
  const noteSummary = document.createElement("summary");
  noteSummary.textContent = "Sources & limitations · device-reported energy counters in Battery information";
  const noteBody = document.createElement("p");
  noteBody.dataset.batteryComparisonNoteFull = "";
  noteBody.textContent = BATTERY_COMPARISON_NOTE_OMARCHY;
  note.append(noteSummary, noteBody);
  section.append(header, table, gloss, energy, note);
  battery.append(section);
}
function comparisonMeasurement(sample, extra = {}) {
  if (!sample || sample.value == null || !Number.isFinite(Number(sample.value)))
    return null;
  return {
    ...sample,
    value: Number(sample.value),
    name: sample.name,
    channel: sample.name,
    recorded_at: sample.recorded_at,
    response_received_at: sample.response_received_at || sample.recorded_at,
    ...extra,
  };
}
function setComparisonCell(cell, measurement, title = "") {
  if (!cell) return;
  const strong = cell.querySelector("strong");
  const unit = cell.querySelector(".unit");
  const indicator = cell.querySelector(".measurement-indicator");
  if (!measurement) {
    strong.textContent = "—";
    unit.textContent = "";
    unit.title = "";
    strong.title = title || "No fresh persistent Omarchy sample";
    cell.dataset.valueAvailable = "false";
    const info = {symbols: "", description: "", origin: "unavailable"};
    applyMeasurementIndicator(cell, null, {indicator, info, prefix: title});
    return;
  }
  const valueText = measurement.unit === "raw" ?
    (Number.isInteger(Number(measurement.value)) ? String(Number(measurement.value)) :
      Number(measurement.value).toFixed(2)) :
    formatValue(measurement.value, measurement.name || measurement.channel,
      measurement.unit);
  strong.textContent = valueText;
  unit.textContent = normalizeUnit(measurement.unit || "");
  unit.title = unit.textContent === "raw" ?
    "Raw count from firmware-scaled telemetry; physical unit unresolved" :
    unit.textContent === "pp" ? "Percentage points" : "";
  const info = measurementIndicator(measurement, {valueText});
  applyMeasurementIndicator(cell, measurement, {
    indicator, info, prefix: title || measurement.name,
  });
  strong.title = [
    title,
    measurement.boundary,
    measurement.formula ? `Formula: ${measurement.formula}` : null,
    measurement.assumption ? `Assumption: ${measurement.assumption}` : null,
    measurement.recorded_at || measurement.response_received_at
      ? `Recorded ${measurement.recorded_at || measurement.response_received_at}` : null,
    info.description,
  ].filter(Boolean).join(" · ");
  cell.dataset.valueAvailable = "true";
  cell.dataset.quality = measurement.quality || measurement.semantic_status || "";
  cell.dataset.recordedAt = measurement.recorded_at || "";
}
function latestUsableComparisons(samples, {derived = false} = {}) {
  const latest = new Map();
  const bySequence = new Map();
  for (const sample of samples || []) {
    if (!sample || sample.value == null || !Number.isFinite(Number(sample.value)))
      continue;
    const usable = sample.fresh === true && (
      sample.outcome === "success" || (derived && sample.outcome === "derived"));
    if (!usable) continue;
    latest.set(sample.name, sample);
    if (sample.sequence != null) {
      if (!bySequence.has(sample.sequence)) bySequence.set(sample.sequence, new Map());
      bySequence.get(sample.sequence).set(sample.name, sample);
    }
  }
  const pair = (...names) => {
    const sequences = [...bySequence.keys()].sort((a, b) => Number(b) - Number(a));
    for (const sequence of sequences) {
      const entries = bySequence.get(sequence);
      if (names.every(name => entries.has(name))) {
        return Object.fromEntries(names.map(name => [name, entries.get(name)]));
      }
    }
    return null;
  };
  return {latest, pair};
}
function renderBatteryComparison(block, payload) {
  if (!block) return;
  const samples = Array.isArray(payload?.samples) ? payload.samples : [];
  const raw = latestUsableComparisons(samples);
  const derived = latestUsableComparisons(samples, {derived: true});
  const latest = name => raw.latest.get(name) || null;
  const integrated = name => derived.latest.get(name) || null;
  const measurement = name => comparisonMeasurement(latest(name));
  const row = key => block.querySelector(`[data-battery-pair=${key}]`);
  const note = block.querySelector("[data-battery-comparison-note-full]");
  if (note) note.textContent = BATTERY_COMPARISON_NOTE_OMARCHY;
  const energySource = block.querySelector("[data-battery-energy-source]");
  if (energySource) energySource.textContent =
    "Shared local acquisition · firmware-scaled telemetry · not device counters";
  setComparisonCell(row("soc")?.querySelector('[data-battery-side="inverter"]'),
    measurement("battery1_soc"));
  setComparisonCell(row("soc")?.querySelector('[data-battery-side="bms"]'),
    measurement("bms_soc"));
  const socPair = raw.pair("battery1_soc", "bms_soc");
  let difference = null;
  if (socPair) {
    const inverter = socPair.battery1_soc, bms = socPair.bms_soc;
    difference = {
      ...bms,
      name: "derived_soc_difference", channel: "derived_soc_difference",
      value: Number(bms.value) - Number(inverter.value), unit: "pp",
      calculated: true, semantic_status: "calculated",
      formula: "bms_soc − battery1_soc",
      assumption: "Same local-acquisition recording snapshot; inverter and BMS SOC definitions/scales are not independently validated",
      source_location: "Same snapshot inverter battery SOC 0x0608 and BMS pack SOC 0x9012",
      boundary: "Boundary-crossing calculated difference; not a calibrated SOC agreement",
      sources: [
        {name: "battery1_soc", value: inverter.value, unit: inverter.unit,
         measurement_id: inverter.measurement_id, recorded_at: inverter.recorded_at},
        {name: "bms_soc", value: bms.value, unit: bms.unit,
         measurement_id: bms.measurement_id, recorded_at: bms.recorded_at},
      ],
    };
  }
  const dsocRow = row("dsoc");
  const dsocHeading = dsocRow?.querySelector("th");
  if (dsocHeading) dsocHeading.title =
    "Calculated only from paired same-snapshot SOC values; not a calibrated agreement";
  setComparisonCell(dsocRow?.querySelector('[data-battery-side="inverter"]'),
    null, "Calculated from paired inverter and BMS SOC; see BMS column");
  setComparisonCell(dsocRow?.querySelector('[data-battery-side="bms"]'),
    comparisonMeasurement(difference),
    "BMS − inverter SOC; same-snapshot calculated difference");
  const bmsTitles = {
    voltage: "BMS pack total voltage 0x900F (firmware scale ×0.1 V on both builds)",
    current: "BMS pack current 0x9010 (firmware-specific scale from raw word; sign and measurement point unresolved; raw preserved)",
    temperature: "BMS cell average temperature 0x9011 (firmware-specific scale verified from raw word; ARI ×0.1 °C, Labor ×1 °C)",
    soh: "BMS pack realtime SOH 0x9013",
  };
  for (const [key, inverterName, bmsName] of [
    ["voltage", "battery1_voltage", "bms_total_voltage"],
    ["current", "battery1_current", "bms_total_current"],
    ["temperature", "battery1_temperature", "bms_cell_average_temperature"],
    ["soh", "battery1_soh", "bms_soh"],
  ]) {
    setComparisonCell(row(key)?.querySelector('[data-battery-side="inverter"]'),
      measurement(inverterName));
    const sample = latest(bmsName);
    const bms = comparisonMeasurement(sample);
    if (bms) {
      if (bms.unit === "unresolved") bms.unit = "raw";
      const rawWord = sample?.raw_integer != null ? ` · raw ${sample.raw_integer}` :
        (Array.isArray(sample?.raw_words) && sample.raw_words.length ?
          ` · raw ${sample.raw_words.join(",")}` : "");
      bms.boundary = `${bmsTitles[key] || "BMS pack telemetry 0x900E/8"}${rawWord}`;
    }
    setComparisonCell(row(key)?.querySelector('[data-battery-side="bms"]'), bms,
      bmsTitles[key]);
  }
  setComparisonCell(row("power")?.querySelector('[data-battery-side="inverter"]'),
    measurement("battery1_power"));
  const powerPair = raw.pair("bms_total_voltage", "bms_total_current");
  let bmsPower = null;
  if (powerPair) {
    const voltage = powerPair.bms_total_voltage, current = powerPair.bms_total_current;
    bmsPower = {
      ...current,
      name: "derived_bms_power_candidate", channel: "derived_bms_power_candidate",
      value: Number(voltage.value) * Number(current.value), unit: "W",
      calculated: true, estimated: true, calculation_origin: "estimated",
      source_qualified: true, semantic_status: "calculated",
      validation_status: "documented_unverified",
      formula: "bms_total_voltage × bms_total_current",
      assumption: "Display candidate from firmware-scaled BMS voltage/current raw words; BMS current sign and measurement point remain unresolved; not a BMS power measurement",
      source_location: "BMS pack telemetry 0x900E/8 (0x900F voltage, 0x9010 current)",
      boundary: "Derived candidate; no BMS power register is recorded",
      sources: [
        {name: "bms_total_voltage", value: voltage.value, unit: voltage.unit,
         measurement_id: voltage.measurement_id, recorded_at: voltage.recorded_at},
        {name: "bms_total_current", value: current.value, unit: current.unit,
         measurement_id: current.measurement_id, recorded_at: current.recorded_at},
      ],
    };
  }
  setComparisonCell(row("power")?.querySelector('[data-battery-side="bms"]'),
    comparisonMeasurement(bmsPower),
    "BMS V×I display candidate; not a BMS power measurement");
  const capacitySample = latest("bms_realtime_capacity");
  const capacity = comparisonMeasurement(capacitySample, {
    unit: "raw",
    unit_status: "unresolved",
  });
  if (capacity) {
    const rawWord = capacitySample?.raw_integer != null ?
      `raw ${capacitySample.raw_integer}` :
      (Array.isArray(capacitySample?.raw_words) && capacitySample.raw_words.length ?
        `raw words ${capacitySample.raw_words.join(",")}` : "raw word preserved");
    capacity.boundary = `BMS realtime capacity 0x900E · firmware-scaled (${capacitySample?.firmware_scale ?? "verified profile"}) · ${rawWord} · physical unit unresolved (0.1% vs 0.1Ah)`;
  }
  setComparisonCell(row("capacity")?.querySelector('[data-battery-side="inverter"]'),
    null, "No inverter-side equivalent; BMS-only field");
  setComparisonCell(row("capacity")?.querySelector('[data-battery-side="bms"]'),
    capacity, "BMS capacity firmware-scaled value; physical unit unresolved; raw word preserved");
  for (const [key, channel] of [
    ["echg", "integrated_battery_charge_wh"],
    ["edis", "integrated_battery_discharge_wh"],
    ["enet", "integrated_battery_net_wh"],
  ]) {
    const item = block.querySelector(`[data-battery-energy=${key}]`);
    if (!item) continue;
    setComparisonCell(item, comparisonMeasurement(integrated(channel)),
      "Locally integrated by the shared local-acquisition recorder from inverter battery power; not a device energy counter");
  }
  const usableSamples = samples.filter(s => s.fresh === true &&
    s.outcome === "success" && s.value != null &&
    !String(s.name || "").startsWith("integrated_"));
  const times = usableSamples.map(s => s.recorded_at).filter(Boolean).sort();
  const meta = block.querySelector("[data-battery-comparison-meta]");
  if (meta) {
    const sourceSamples = usableSamples.filter(s => s.name === "battery1_power");
    const retention = payload?.retention || {};
    const retentionText = retention.retention_hours != null ?
      `retention ${retention.retention_hours} h / ${Number(retention.max_rows || 0).toLocaleString("en-GB")} rows` : "";
    meta.textContent = times.length ?
      `Recorded ${times[0]} – ${times.at(-1)} · ${new Set(sourceSamples.map(s => s.sequence)).size} fresh snapshots · Omarchy SQLite + RAM-first summaries${retentionText ? ` · ${retentionText}` : ""}` :
      "No fresh persistent Omarchy records in the last 75 s";
    meta.title = "Shared local-acquisition recorder history (both ARI and Labor); recording continues while Workstation/Viewer is offline. Battery/BMS values share snapshot sequence for calculated differences; BMS firmware-specific scaling is applied from preserved raw words.";
  }
  block.dataset.recordingCoverage = timesText(times);
}
function timesText(times) {
  return times.length ? `${times[0]} – ${times.at(-1)}` : "none";
}
function renderBatteryComparisonUnavailable(block, error) {
  if (!block) return;
  const meta = block.querySelector("[data-battery-comparison-meta]");
  if (meta) {
    meta.textContent = `Battery comparison unavailable · ${(error?.message || "offline").slice(0, 160)}`;
    meta.title = "Existing live battery measurements remain displayed; no additional device request was made";
  }
  for (const cell of block.querySelectorAll("td, .battery-energy-item"))
    setComparisonCell(cell, null, (error?.message || "Battery comparison unavailable").slice(0, 160));
}
function scheduleBatteryComparison(deviceId) {
  const block = document.querySelector("#battery-measurements [data-battery-comparison]");
  if (!block) return;
  if (deviceId !== "inverter_home" && deviceId !== "inverter_lab") {
    block.hidden = true;
    return;
  }
  block.hidden = false;
  if (pageHidden() || isPanelContentHidden("battery")) return;
  const now = Date.now();
  if (batteryComparisonDeviceId === deviceId &&
      now - batteryComparisonFetchedAt < 4000) return;
  batteryComparisonDeviceId = deviceId;
  batteryComparisonFetchedAt = now;
  const requestSeq = ++batteryComparisonSeq;
  batteryComparisonController?.abort();
  const controller = new AbortController();
  batteryComparisonController = controller;
  const end = new Date();
  const start = new Date(end.getTime() - BATTERY_COMPARISON_WINDOW_MS);
  const energyStart = new Date(end.getTime() - 6 * 60 * 60 * 1000);
  // Both ARI and Labor use the shared local-acquisition history and integrated
  // energy infrastructure. Integrated counters live in compact minute
  // summaries while live inverter/BMS samples live in the RAM ring; request
  // each from its own bounded path and merge. Raw words are requested so the
  // Viewer can apply and verify firmware-specific BMS scaling without losing
  // raw evidence.
  const request = Promise.all([
    queryLocalHistory(deviceId, {
      start: start.toISOString(), end: end.toISOString(),
      channels: BATTERY_COMPARISON_RAW_CHANNELS, limit: 2500,
      includeRaw: true,
    }, controller.signal),
    queryLocalHistory(deviceId, {
      start: energyStart.toISOString(), end: end.toISOString(),
      channels: BATTERY_COMPARISON_ENERGY_CHANNELS, limit: 2000,
    }, controller.signal).catch(() => ({samples: []})),
  ]).then(([raw, energy]) => ({
    ...raw,
    samples: [...(raw?.samples || []), ...(energy?.samples || [])],
    retention: raw?.retention || energy?.retention || null,
  }));
  request.then(payload => {
    if (requestSeq !== batteryComparisonSeq ||
        batteryComparisonDeviceId !== deviceId || pageHidden() ||
        isPanelContentHidden("battery")) return;
    renderBatteryComparison(block, payload);
  }).catch(error => {
    if (error?.name === "AbortError" ||
        requestSeq !== batteryComparisonSeq ||
        batteryComparisonDeviceId !== deviceId || pageHidden() ||
        isPanelContentHidden("battery")) return;
    renderBatteryComparisonUnavailable(block, error);
  });
}

// Battery PCU panel: selected-module FC03 telemetry plus optional separate
// sequential one-shot PCU 1 / PCU 2 investigation measurements. It reuses the
// existing measurement rows, indicator/qualification helpers and local
// history endpoint; it never requests a device read or writes the selector.
const PCU_TELEMETRY_CHANNELS = Object.freeze([
  "pcu_selector", "pcu_selected_state_code",
  "pcu_selected_internal_temperature_c", "pcu_selected_radiator1_temperature_c",
  "pcu_selected_hv_voltage_v", "pcu_selected_lv_voltage_v",
  "pcu_selected_lv_current_a", "pcu_selected_lv_power_w",
]);
const PCU_MODULE_IDS = Object.freeze([1, 2]);
const PCU_MODULE_CHANNELS = Object.freeze({
  id: "id", serial: "serial", serialWords: "serial_words",
  state: "state_code", stateLabel: "state_label",
  internal: "internal_temperature_c", radiator: "radiator1_temperature_c",
  hv: "hv_voltage_v", lvVoltage: "lv_voltage_v",
  lvCurrent: "lv_current_a", lvPower: "lv_power_w",
});
const PCU_ENERGY_KINDS = Object.freeze([
  ["echg", "charge"], ["edis", "discharge"], ["enet", "net"],
]);
function pcuEnergyChannels(moduleId) {
  if (!Number.isInteger(moduleId) || moduleId < 1 || moduleId > 32) return [];
  return PCU_ENERGY_KINDS.map(([, kind]) =>
    `integrated_pcu_${moduleId}_lv_${kind}_wh`);
}
const PCU_TEMPERATURE_DELTA_CHANNEL = "pcu_temperature_delta";
let pcuPanelBuilt = false;
const pcuPanel = {};
let deviceIdForPcu = null;
const pcuEnergyRequests = new WeakMap();

function pcuLastVerified(measurement) {
  return Boolean(measurement && measurement.fresh === false &&
    (measurement.freshness === "last_verified" ||
     measurement.source === "omarchy_pcu_investigation"));
}
function pcuIsAutomaticMeasurement(measurement) {
  return Boolean(measurement && typeof measurement.source === "string" &&
    measurement.source.startsWith("omarchy_pcu_dual"));
}
function pcuModuleMapAutomatic(map) {
  return Boolean(map && Object.values(map).some(pcuIsAutomaticMeasurement));
}
function pcuMeasurementsAllFresh(map, stale = false) {
  if (!map || stale) return false;
  const core = [map.state, map.internal, map.radiator, map.hv,
    map.lvVoltage, map.lvCurrent, map.lvPower].filter(Boolean);
  return core.length > 0 &&
    core.every(measurement => pcuMeasurementFresh(measurement, false));
}
function pcuMeasurementFresh(measurement, stale = false) {
  if (!measurement || stale || measurement.value == null ||
      !Number.isFinite(Number(measurement.value))) return false;
  if (measurement.fresh === false) return false;
  if (measurement.communication_outcome != null &&
      measurement.communication_outcome !== "success") return false;
  if (measurement.decode_outcome != null &&
      measurement.decode_outcome !== "success") return false;
  if (measurement.attribution_withheld === true ||
      measurement.outcome === "attribution_withheld" ||
      measurement.withheld_reason) return false;
  return true;
}
function pcuMeasurementAttributionWithheld(measurement, selectorConsistent) {
  if (selectorConsistent === false) return true;
  if (!measurement) return false;
  if (measurement.attribution_withheld === true ||
      measurement.withheld === true ||
      measurement.outcome === "attribution_withheld" ||
      typeof measurement.withheld_reason === "string" &&
        measurement.withheld_reason.toLowerCase().includes("attribution")) return true;
  return false;
}
function pcuSelectorContext(snapshot) {
  const blocks = Array.isArray(snapshot?.blocks) ? snapshot.blocks : [];
  let selectorBlock = null;
  let selectorCheck = null;
  for (const name of ["pcu_selector", "pcu_state_temperature", "pcu_electrical"]) {
    const block = blocks.find(item => item?.name === name) || null;
    if (block && block.selector_check &&
        typeof block.selector_check === "object") {
      selectorBlock = selectorBlock || block;
      selectorCheck = block.selector_check;
      break;
    }
    if (block && !selectorBlock) selectorBlock = block;
  }
  const consistent = selectorCheck?.consistent;
  const withheld = Boolean(
    consistent === false ||
    selectorCheck?.attribution === "withheld" ||
    selectorCheck?.identity_verified === false ||
    selectorBlock?.outcome === "attribution_withheld" ||
    selectorBlock?.attribution_withheld === true ||
    selectorBlock?.withheld_reason ||
    selectorBlock?.outcome === "unsupported_by_mask" ||
    selectorBlock?.outcome === "capability_unknown" ||
    selectorBlock?.outcome === "mask_not_acquired");
  const reason = selectorBlock?.withheld_reason ||
    selectorCheck?.withheld_reason || selectorBlock?.error ||
    (consistent === false ?
      "PCU selector readback before and after the measurement group did not match; module attribution is withheld and no selector write was performed" :
      "Selected-module identity/attribution is unverified; values are withheld as unavailable");
  return {selectorBlock, selectorCheck, consistent, withheld, reason};
}
function pcuTextMeasurementAvailable(measurement, stale = false,
                                     allowLastVerified = false) {
  if (!measurement || stale || measurement.value == null) return false;
  if (measurement.fresh === false &&
      !(allowLastVerified && pcuLastVerified(measurement))) return false;
  if (measurement.communication_outcome != null &&
      measurement.communication_outcome !== "success") return false;
  if (measurement.decode_outcome != null &&
      measurement.decode_outcome !== "success") return false;
  return true;
}
function pcuMeasurementTimestamp(measurement) {
  return measurement?.response_received_at || measurement?.captured_at ||
    measurement?.recorded_at || null;
}
function pcuMeasurementAgeSeconds(measurement, now = Date.now()) {
  if (!measurement) return null;
  const supplied = measurement.measurement_age_s ?? measurement.age_s;
  if (supplied != null && Number.isFinite(Number(supplied)))
    return Math.max(0, Number(supplied));
  const timestamp = pcuMeasurementTimestamp(measurement);
  if (!timestamp) return null;
  const parsed = new Date(timestamp);
  if (!Number.isFinite(parsed.getTime())) return null;
  return Math.max(0, (now - parsed.getTime()) / 1000);
}
function pcuFormatAge(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return "—";
  const value = Math.max(0, Number(seconds));
  if (value < 120) return `${value < 10 ? value.toFixed(1) : value.toFixed(0)} s`;
  if (value < 3600) {
    const minutes = Math.floor(value / 60);
    const remainder = Math.round(value - minutes * 60);
    return remainder ? `${minutes}m ${remainder}s` : `${minutes}m`;
  }
  const hours = Math.floor(value / 3600);
  const minutes = Math.round((value - hours * 3600) / 60);
  return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
}
function pcuLatestTiming(measurements) {
  const entries = Object.values(measurements || {}).filter(Boolean)
    .map(measurement => ({
      measurement,
      timestamp: pcuMeasurementTimestamp(measurement),
      age: pcuMeasurementAgeSeconds(measurement),
    }))
    .filter(entry => entry.timestamp || entry.age != null);
  if (!entries.length) return {timestamp: null, ageSeconds: null};
  entries.sort((left, right) =>
    String(left.timestamp || "").localeCompare(String(right.timestamp || "")));
  const latest = entries[entries.length - 1];
  return {timestamp: latest.timestamp, ageSeconds: latest.age};
}
function pcuShortTime(value) {
  if (!value) return null;
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) return String(value);
  return `${parsed.toISOString().slice(11, 19)}Z`;
}
function pcuSection(title, key) {
  const section = document.createElement("section");
  section.className = "phase-group";
  section.dataset.pcuGroup = key;
  const heading = document.createElement("h3");
  heading.textContent = title;
  section.append(heading);
  return section;
}
function pcuEnergyItem(label, key) {
  const item = document.createElement("div");
  item.className = "battery-energy-item pcu-energy-item";
  item.dataset.pcuEnergy = key;
  const name = document.createElement("span");
  name.textContent = label;
  const strong = document.createElement("strong");
  strong.textContent = "—";
  const unit = document.createElement("span");
  unit.className = "unit";
  const indicator = document.createElement("sup");
  indicator.className = "measurement-indicator is-empty";
  indicator.setAttribute("aria-hidden", "true");
  item.append(name, strong, unit, indicator);
  return item;
}
function buildPcuEnergyGroup(title = "Integrated low-side energy", key = "energy") {
  const energy = pcuSection(title, key);
  energy.classList.add("pcu-energy-group");
  const energyMeta = document.createElement("span");
  energyMeta.className = "pcu-energy-source";
  energyMeta.dataset.pcuEnergyMeta = "";
  energyMeta.textContent = "RAM-first local integration · not device counter";
  const energyGrid = document.createElement("div");
  energyGrid.className = "pcu-energy-grid";
  energyGrid.dataset.pcuEnergyGrid = "";
  for (const [label, itemKey] of [["Charge", "echg"], ["Discharge", "edis"], ["Net", "enet"]])
    energyGrid.append(pcuEnergyItem(label, itemKey));
  energy.append(energyMeta, energyGrid);
  return {energy, energyMeta, energyGrid};
}
const PCU_COMPARISON_ROWS = Object.freeze([
  {key: "state", label: "State", suffix: "state_code", kind: "state",
   title: "PCU state 0x6020 (enum: 0 Update, 1 Check, 2 Normal, 3 Active, 4 Fault, 5 Permanent fault)"},
  {key: "hv", label: "High-side voltage", suffix: "hv_voltage_v", kind: "measurement",
   unit: "V", title: "DC high-voltage side voltage 0x602C; no high-side current/power register documented"},
  {key: "lv_voltage", label: "Low-side voltage", suffix: "lv_voltage_v", kind: "measurement",
   unit: "V", title: "DC low-voltage side voltage 0x602D"},
  {key: "lv_current", label: "Low-side current", suffix: "lv_current_a", kind: "measurement",
   unit: "A", title: "DC low-side current 0x602E (charging positive, discharging negative)"},
  {key: "lv_power", label: "Low-side power", suffix: "lv_power_w", kind: "measurement",
   unit: "W", title: "DC low-side power 0x602F (10 W/LSB; charging positive, discharging negative); not aggregate battery power"},
  {key: "lv_vi", label: "Calculated V×I", suffix: "lv_vi_w", kind: "calculated_vi",
   unit: "W", title: "Calculated low-side V×I = 0x602D voltage × 0x602E current; derived from quantized words; descriptive only, not conversion loss or efficiency"},
  {key: "internal", label: "Internal temperature", suffix: "internal_temperature_c", kind: "measurement",
   unit: "°C", title: "Chassis internal temperature 0x6021"},
  {key: "radiator", label: "Radiator temperature", suffix: "radiator1_temperature_c", kind: "measurement",
   unit: "°C", title: "Radiator 1 temperature 0x6022"},
  {key: "charge", label: "Integrated charge", suffix: "integrated_charge_wh", kind: "energy",
   unit: "Wh", energyKind: "charge", title: "RAM-first locally integrated PCU module low-side charge; not a device counter; gaps are not bridged"},
  {key: "discharge", label: "Integrated discharge", suffix: "integrated_discharge_wh", kind: "energy",
   unit: "Wh", energyKind: "discharge", title: "RAM-first locally integrated PCU module low-side discharge; not a device counter; gaps are not bridged"},
  {key: "net", label: "Integrated net energy", suffix: "integrated_net_wh", kind: "energy",
   unit: "Wh", energyKind: "net", title: "RAM-first locally integrated PCU module low-side net energy; not a device counter; gaps are not bridged"},
  {key: "age", label: "Measurement age", suffix: "measurement_age", kind: "age",
   title: "Age since the actual capture/response timestamp; timestamps are shown in details"},
]);
function pcuComparisonCell(channel, moduleId = null) {
  const cell = document.createElement("td");
  cell.className = "pcu-comparison-cell";
  cell.dataset.channel = channel || "";
  if (moduleId != null) cell.dataset.pcuModule = String(moduleId);
  const strong = document.createElement("strong");
  strong.textContent = "—";
  const unit = document.createElement("span");
  unit.className = "unit";
  const indicator = document.createElement("sup");
  indicator.className = "measurement-indicator is-empty";
  indicator.setAttribute("aria-hidden", "true");
  cell.append(strong, unit, indicator);
  return cell;
}
function pcuComparisonChannel(prefix, moduleId, row) {
  if (row.kind === "energy") {
    return `integrated_pcu_${moduleId}_lv_${row.energyKind}_wh`;
  }
  return `${prefix}_${moduleId}_${row.suffix}`;
}
function buildPcuComparisonTable(prefix, {includeEnergy = true, history = false} = {}) {
  const table = document.createElement("table");
  table.className = "pcu-comparison-table";
  table.dataset.pcuComparisonTable = prefix;
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const corner = document.createElement("th");
  corner.scope = "col";
  corner.textContent = "Measurement";
  headRow.append(corner);
  const statuses = {};
  const headers = {};
  for (const moduleId of PCU_MODULE_IDS) {
    const th = document.createElement("th");
    th.scope = "col";
    th.dataset.pcuModuleHeader = String(moduleId);
    const label = document.createElement("span");
    label.className = "pcu-module-column-title";
    label.textContent = `PCU ${moduleId}`;
    const status = document.createElement("span");
    status.className = "pcu-module-status";
    status.dataset.pcuModuleStatus = String(moduleId);
    status.textContent = history ? "LAST VERIFIED" : "STALE";
    th.append(label, status);
    if (history) th.dataset.pcuHistoryCard = String(moduleId);
    headRow.append(th);
    statuses[moduleId] = status;
    headers[moduleId] = th;
  }
  thead.append(headRow);
  const tbody = document.createElement("tbody");
  const cells = {};
  for (const row of PCU_COMPARISON_ROWS) {
    if (row.kind === "energy" && !includeEnergy) continue;
    const tr = document.createElement("tr");
    tr.dataset.pcuRow = row.key;
    if (row.kind === "calculated_vi" || row.kind === "energy") tr.classList.add("calc");
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = row.label;
    th.title = row.title;
    tr.append(th);
    for (const moduleId of PCU_MODULE_IDS) {
      const channel = pcuComparisonChannel(prefix, moduleId, row);
      const cell = pcuComparisonCell(channel, moduleId);
      if (row.kind === "energy") cell.dataset.pcuEnergyModule = String(moduleId);
      tr.append(cell);
      cells[`${moduleId}:${row.key}`] = cell;
    }
    tbody.append(tr);
  }
  table.append(thead, tbody);
  return {table, statuses, headers, cells};
}
function pcuComparisonDetailRow(label, channel) {
  const row = createRow(label, channel);
  row.classList.add("pcu-provenance-row");
  return row;
}
function buildPcuPanel(host) {
  host.replaceChildren();
  const meta = document.createElement("div");
  meta.className = "pcu-meta";
  meta.dataset.pcuMeta = "";
  const selected = document.createElement("span");
  selected.dataset.pcuSelected = "";
  selected.textContent = "Selected module: not in current snapshot";
  const freshness = document.createElement("span");
  freshness.dataset.pcuFreshness = "";
  freshness.textContent = "Freshness: not in current snapshot";
  const scope = document.createElement("span");
  scope.dataset.pcuScope = "";
  scope.textContent = "Scope: selected module only";
  meta.append(selected, freshness, scope);

  const single = document.createElement("div");
  single.className = "pcu-single";
  single.dataset.pcuSingle = "";

  const identity = pcuSection("Module identity / state", "identity");
  const selectedRow = createRow("Selected module", "pcu_selector");
  const stateRow = createRow("Module state", "pcu_selected_state_code");
  identity.append(selectedRow, stateRow);

  const hv = pcuSection("High-voltage side", "hv");
  const hvVoltageRow = createRow("DC high-voltage side", "pcu_selected_hv_voltage_v");
  hv.append(hvVoltageRow);

  const lv = pcuSection("Low-voltage side", "lv");
  const lvVoltageRow = createRow("DC low-voltage side", "pcu_selected_lv_voltage_v");
  const lvCurrentRow = createRow("Low-side current", "pcu_selected_lv_current_a");
  const lvPowerRow = createRow("Low-side power", "pcu_selected_lv_power_w");
  lv.append(lvVoltageRow, lvCurrentRow, lvPowerRow);

  const thermal = pcuSection("Thermal measurements", "thermal");
  const internalRow = createRow("PCU internal", "pcu_selected_internal_temperature_c");
  const radiatorRow = createRow("PCU radiator 1", "pcu_selected_radiator1_temperature_c");
  const batteryTempRow = createRow("Battery temperature", "battery1_temperature");
  const deltaRow = createRow("Δ PCU internal − battery", PCU_TEMPERATURE_DELTA_CHANNEL);
  deltaRow.classList.add("derived");
  deltaRow.dataset.pcuTempDelta = "";
  thermal.append(internalRow, radiatorRow, batteryTempRow, deltaRow);

  const singleEnergy = buildPcuEnergyGroup();
  const note = document.createElement("p");
  note.className = "pcu-scope-note";
  note.textContent = "Selected module only (0x6044 read-only) · module 2 not in current snapshot · no high-side current/power or efficiency estimate.";
  note.title = "Selected PCU module telemetry only; selector 0x6044 is read-only and never written. Module 2 values are not acquired or fabricated. High-side current/power and conversion efficiency are not documented or estimated.";
  single.append(identity, hv, lv, thermal, singleEnergy.energy, note);

  const dual = document.createElement("div");
  dual.className = "pcu-dual";
  dual.dataset.pcuDual = "";
  dual.hidden = true;
  const dualNote = document.createElement("p");
  dualNote.className = "pcu-scope-note pcu-dual-note";
  dualNote.dataset.pcuDualNote = "";
  dualNote.textContent = "PCU 1: current scheduled telemetry · PCU 2: last verified one-shot capture · not simultaneous · selector restoration verified for historical capture.";
  const comparison = buildPcuComparisonTable("pcu_module", {includeEnergy: true});
  comparison.table.dataset.pcuComparison = "";
  comparison.table.setAttribute("aria-label", "Battery PCU 1 and PCU 2 comparison");

  const provenanceDetails = document.createElement("details");
  provenanceDetails.className = "pcu-details pcu-provenance-details";
  provenanceDetails.dataset.pcuProvenanceDetails = "";
  provenanceDetails.open = false;
  const provenanceSummary = document.createElement("summary");
  provenanceSummary.textContent = "Serial numbers & technical provenance";
  const provenanceBody = document.createElement("div");
  provenanceBody.className = "pcu-provenance-grid";
  const provenance = {};
  for (const moduleId of PCU_MODULE_IDS) {
    const section = document.createElement("section");
    section.className = "pcu-provenance-card";
    section.dataset.pcuProvenanceCard = String(moduleId);
    const heading = document.createElement("h4");
    heading.textContent = `PCU ${moduleId}`;
    const idRow = pcuComparisonDetailRow("Module identity", `pcu_module_${moduleId}_id`);
    const serialRow = pcuComparisonDetailRow("Serial number", `pcu_module_${moduleId}_serial`);
    const serialWordsRow = pcuComparisonDetailRow("Serial raw words", `pcu_module_${moduleId}_serial_words`);
    const provenanceLine = document.createElement("p");
    provenanceLine.className = "pcu-provenance-line";
    provenanceLine.dataset.pcuProvenanceLine = String(moduleId);
    section.append(heading, idRow, serialRow, serialWordsRow, provenanceLine);
    provenanceBody.append(section);
    provenance[moduleId] = {section, idRow, serialRow, serialWordsRow, provenanceLine};
  }
  provenanceDetails.append(provenanceSummary, provenanceBody);

  const history = document.createElement("details");
  history.className = "pcu-details pcu-history";
  history.dataset.pcuHistory = "";
  history.open = false;
  history.hidden = true;
  const historySummary = document.createElement("summary");
  historySummary.textContent = "Historical sequential one-shot comparison (not live)";
  const historyNote = document.createElement("p");
  historyNote.className = "pcu-scope-note";
  historyNote.dataset.pcuHistoryNote = "";
  historyNote.textContent = "Historical one-shot PCU 1 → PCU 2 capture · not simultaneous · not live.";
  const historyMeta = document.createElement("p");
  historyMeta.className = "pcu-history-meta";
  historyMeta.dataset.pcuHistoryMeta = "";
  const historyTable = buildPcuComparisonTable("pcu_history_module", {
    includeEnergy: false, history: true});
  history.append(historySummary, historyNote, historyMeta, historyTable.table);
  dual.append(dualNote, comparison.table, provenanceDetails, history);

  host.append(meta, single, dual);
  Object.assign(pcuPanel, {
    host, meta, selected, freshness, scope, single, dual, dualNote, comparison,
    provenanceDetails, provenance, history, historyNote, historyMeta,
    historyTable, selectedRow, stateRow, hvVoltageRow, lvVoltageRow,
    lvCurrentRow, lvPowerRow, internalRow, radiatorRow, batteryTempRow,
    deltaRow, energyMeta: singleEnergy.energyMeta,
    energyGrid: singleEnergy.energyGrid,
  });
  pcuPanelBuilt = true;
}
function setPcuDisplayRow(row, text, measurement, title,
                         {stale = false, unit = "", allowLastVerified = false} = {}) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = Boolean(text && measurement &&
    (allowLastVerified ? pcuTextMeasurementAvailable(measurement, stale, true) :
      (pcuMeasurementFresh(measurement, stale) && !(measurement.fresh === false))));
  strong.textContent = text || "—";
  if (unitEl) {
    unitEl.textContent = available ? normalizeUnit(unit) : "";
    unitEl.classList.toggle("state-code-badge",
      available && unitEl.textContent.startsWith("Code"));
  }
  const info = measurementIndicator(available ? measurement : null, {valueText: strong.textContent});
  const rawTitle = available ?
    `${measurement.semantic_status}; ${measurement.response_received_at || "calculation"}; ${title}` :
    `${title}; no usable fresh measurement in the current snapshot`;
  strong.title = `${rawTitle}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, available ? measurement : null, {
    indicator, info, prefix: rawTitle,
  });
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", Boolean(available && measurement &&
    ["candidate", "documented_unverified", "provisional", "unvalidated"].includes(
      measurement.semantic_status)));
}
function setPcuTextRow(row, text, measurement, title,
                      {stale = false, allowLastVerified = false} = {}) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = Boolean(text && measurement &&
    pcuTextMeasurementAvailable(measurement, stale, allowLastVerified));
  strong.textContent = available ? text : "—";
  if (unitEl) unitEl.textContent = "";
  const info = measurementIndicator(available ? measurement : null, {valueText: strong.textContent});
  const rawTitle = available ?
    `${measurement.semantic_status}; ${measurement.response_received_at || "one-shot capture"}; ${title}` :
    `${title}; no usable fresh measurement in the current snapshot`;
  strong.title = `${rawTitle}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, available ? measurement : null, {
    indicator, info, prefix: rawTitle,
  });
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", Boolean(available && measurement &&
    ["candidate", "documented_unverified", "provisional", "unvalidated"].includes(
      measurement.semantic_status)));
}
function setPcuMeasurementRow(row, measurement, title, stale, scope = "selected-module",
                              {allowLastVerified = false} = {}) {
  if (!row) return;
  const lastVerified = allowLastVerified && pcuLastVerified(measurement);
  const rowStale = Boolean(stale ||
    (measurement && measurement.fresh === false && !lastVerified));
  setRow(row, measurement && measurement.value != null ? measurement : null,
    {stale: rowStale});
  const label = row.querySelector(".label");
  if (label) label.title = title;
  const strong = row.querySelector("strong");
  if (strong) {
    const prefix = strong.title || "";
    const suffix = rowStale && measurement ? "; stale or outside current freshness" : "";
    strong.title = `${prefix}${prefix ? "; " : ""}${title}${suffix}`;
  }
  row.dataset.pcuScope = scope;
  row.dataset.measurementStatus = lastVerified ? "last_verified" : "live";
  row.dataset.measuredAt = pcuMeasurementTimestamp(measurement) || "";
  row.dataset.measurementAgeS = pcuMeasurementAgeSeconds(measurement) == null ? "" :
    String(pcuMeasurementAgeSeconds(measurement));
}
function setPcuCardDisplayRow(row, text, measurement, title,
                              {stale = false, unit = "", allowLastVerified = false} = {}) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = Boolean(text && measurement && measurement.value != null &&
    (measurement.communication_outcome == null ||
      measurement.communication_outcome === "success") &&
    (measurement.decode_outcome == null ||
      measurement.decode_outcome === "success"));
  strong.textContent = available ? text : "—";
  if (unitEl) {
    unitEl.textContent = available ? normalizeUnit(unit) : "";
    unitEl.classList.toggle("state-code-badge",
      available && unitEl.textContent.startsWith("Code"));
  }
  const info = measurementIndicator(available ? measurement : null, {valueText: strong.textContent});
  const rawTitle = available ?
    `${measurement.semantic_status || "measurement"}; ${pcuMeasurementTimestamp(measurement) || "timestamp unavailable"}; ${title}` :
    `${title}; measurement unavailable`;
  strong.title = `${rawTitle}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, available ? measurement : null, {
    indicator, info, prefix: rawTitle,
  });
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.measurementStatus = allowLastVerified ? "last_verified" : "live";
  row.dataset.measuredAt = pcuMeasurementTimestamp(measurement) || "";
  row.dataset.measurementAgeS = pcuMeasurementAgeSeconds(measurement) == null ? "" :
    String(pcuMeasurementAgeSeconds(measurement));
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", Boolean(available && measurement &&
    ["candidate", "documented_unverified", "provisional", "unvalidated"].includes(
      measurement.semantic_status)));
}
function setPcuCardTextRow(row, text, measurement, title,
                           {stale = false, allowLastVerified = false} = {}) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = Boolean(text && measurement && measurement.value != null &&
    (measurement.communication_outcome == null ||
      measurement.communication_outcome === "success") &&
    (measurement.decode_outcome == null ||
      measurement.decode_outcome === "success"));
  strong.textContent = available ? text : "—";
  if (unitEl) unitEl.textContent = "";
  const info = measurementIndicator(available ? measurement : null, {valueText: strong.textContent});
  const rawTitle = available ?
    `${measurement.semantic_status || "measurement"}; ${pcuMeasurementTimestamp(measurement) || "timestamp unavailable"}; ${title}` :
    `${title}; measurement unavailable`;
  strong.title = `${rawTitle}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, available ? measurement : null, {
    indicator, info, prefix: rawTitle,
  });
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.measurementStatus = allowLastVerified ? "last_verified" : "live";
  row.dataset.measuredAt = pcuMeasurementTimestamp(measurement) || "";
  row.dataset.measurementAgeS = pcuMeasurementAgeSeconds(measurement) == null ? "" :
    String(pcuMeasurementAgeSeconds(measurement));
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", Boolean(available && measurement &&
    ["candidate", "documented_unverified", "provisional", "unvalidated"].includes(
      measurement.semantic_status)));
}
function setPcuCalculatedRow(row, value, unit, title, timestamp, stale) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = value != null && Number.isFinite(Number(value));
  const valueText = available ? Number(value).toFixed(2) : "—";
  strong.textContent = valueText;
  if (unitEl) unitEl.textContent = available ? normalizeUnit(unit) : "";
  const calculation = available ? {
    name: row.dataset.channel, value: Number(value), unit,
    calculated: true, semantic_status: "calculated",
    formula: title, response_received_at: timestamp,
  } : null;
  const info = measurementIndicator(calculation, {valueText});
  strong.title = `${title}${timestamp ? `; from ${timestamp}` : ""}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, calculation, {indicator, info, prefix: title});
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.measuredAt = timestamp || "";
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", available);
}
function setPcuAgeRow(row, timestamp, ageSeconds, title, stale) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = Boolean(timestamp || ageSeconds != null);
  const ageText = pcuFormatAge(ageSeconds);
  strong.textContent = available ?
    `${ageText}${timestamp ? ` · ${pcuShortTime(timestamp)}` : ""}` : "—";
  if (unitEl) unitEl.textContent = "";
  const info = measurementIndicator(available ? {
    value: ageSeconds, unit: "s", calculated: true,
    semantic_status: "calculated", response_received_at: timestamp,
  } : null, {valueText: ageText});
  strong.title = `${title}${timestamp ? `; actual timestamp ${timestamp}` : ""}; age ${ageText}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(row, available ? {
    value: ageSeconds, unit: "s", calculated: true,
    semantic_status: "calculated", response_received_at: timestamp,
  } : null, {indicator, info, prefix: title});
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.measuredAt = timestamp || "";
  row.dataset.measurementAge = ageText;
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
  row.classList.toggle("unavailable", !available);
}
function setPcuDeltaRow(row, delta, title, calculation, stale) {
  if (!row) return;
  const strong = row.querySelector("strong");
  const unitEl = row.querySelector(".unit");
  const indicator = row.querySelector(".measurement-indicator");
  const available = delta !== null && delta !== undefined && Number.isFinite(Number(delta));
  const value = available ? Number(delta) : null;
  const valueText = available ? `${value > 0 ? "+" : ""}${value.toFixed(1)}` : "—";
  strong.textContent = valueText;
  if (unitEl) unitEl.textContent = "°C";
  if (unitEl) unitEl.title = "";
  const measurement = available ? calculation : null;
  const info = measurementIndicator(measurement, {valueText});
  strong.title = [title, info.description].filter(Boolean).join(" · ");
  applyMeasurementIndicator(row, measurement, {indicator, info, prefix: title});
  row.dataset.channel = PCU_TEMPERATURE_DELTA_CHANNEL;
  row.dataset.quantity = "neutral";
  row.dataset.stale = stale ? "true" : "false";
  row.dataset.valueAvailable = available ? "true" : "false";
  row.dataset.numeric = available ? String(value) : "";
  row.dataset.pcuDeltaAvailable = available ? "true" : "false";
  row.classList.toggle("unavailable", !available);
  row.classList.toggle("provisional", available);
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
}
function pcuModuleMeasurementMap(get, moduleId, prefix = "pcu_module") {
  const channel = suffix => `${prefix}_${moduleId}_${suffix}`;
  return {
    id: get(channel(PCU_MODULE_CHANNELS.id)),
    serial: get(channel(PCU_MODULE_CHANNELS.serial)),
    serialWords: get(channel(PCU_MODULE_CHANNELS.serialWords)),
    state: get(channel(PCU_MODULE_CHANNELS.state)),
    stateLabel: get(channel(PCU_MODULE_CHANNELS.stateLabel)),
    internal: get(channel(PCU_MODULE_CHANNELS.internal)),
    radiator: get(channel(PCU_MODULE_CHANNELS.radiator)),
    hv: get(channel(PCU_MODULE_CHANNELS.hv)),
    lvVoltage: get(channel(PCU_MODULE_CHANNELS.lvVoltage)),
    lvCurrent: get(channel(PCU_MODULE_CHANNELS.lvCurrent)),
    lvPower: get(channel(PCU_MODULE_CHANNELS.lvPower)),
  };
}
function pcuModuleHasData(m) {
  return Boolean(m && Object.values(m).some(Boolean));
}
function setPcuTableAgeCell(cell, timestamp, ageSeconds, title, stale) {
  if (!cell) return;
  const strong = cell.querySelector("strong");
  const unitEl = cell.querySelector(".unit");
  const indicator = cell.querySelector(".measurement-indicator");
  const available = Boolean(timestamp || ageSeconds != null);
  const ageText = pcuFormatAge(ageSeconds);
  strong.textContent = available ? ageText : "—";
  if (unitEl) unitEl.textContent = "";
  const measurement = available ? {
    value: ageSeconds, unit: "s", calculated: true,
    semantic_status: "calculated", response_received_at: timestamp,
  } : null;
  const info = measurementIndicator(measurement, {valueText: ageText});
  strong.title = `${title}${timestamp ? `; actual timestamp ${timestamp}` : ""}; age ${ageText}${info.description ? `; ${info.description}` : ""}`;
  applyMeasurementIndicator(cell, measurement, {indicator, info, prefix: title});
  cell.dataset.stale = stale ? "true" : "false";
  cell.dataset.valueAvailable = available ? "true" : "false";
  cell.dataset.measuredAt = timestamp || "";
  cell.dataset.measurementAge = ageText;
  cell.dataset.measurementAgeS = ageSeconds == null ? "" : String(ageSeconds);
  cell.dataset.origin = info.origin;
  cell.dataset.qualification = info.qualification || "";
  cell.dataset.indicator = info.symbols;
  cell.classList.toggle("unavailable", !available);
}
const pcuTableEnergyRequests = new WeakMap();
function schedulePcuTableEnergy(table, deviceId, moduleId, available) {
  if (!table) return;
  const cells = [...table.querySelectorAll(
    `[data-pcu-energy-module="${moduleId}"][data-channel]`)];
  if (!cells.length) return;
  let states = pcuTableEnergyRequests.get(table);
  if (!states) {
    states = {};
    pcuTableEnergyRequests.set(table, states);
  }
  let current = states[moduleId];
  if (!current) {
    current = {deviceId: null, available: null, fetchedAt: 0, seq: 0};
    states[moduleId] = current;
  }
  const reset = message => {
    for (const cell of cells) setComparisonCell(cell, null, message);
  };
  if (!deviceId || !available) {
    if (current.deviceId !== deviceId || current.available !== available ||
        current.fetchedAt !== 0) {
      current.deviceId = deviceId;
      current.available = available;
      current.fetchedAt = 0;
      current.seq += 1;
      reset("No fresh locally integrated PCU low-side energy sample available for combined-freshness window");
    }
    return;
  }
  const now = Date.now();
  if (current.deviceId === deviceId && current.available === true &&
      now - current.fetchedAt < 10000) return;
  current.deviceId = deviceId;
  current.available = true;
  current.fetchedAt = now;
  const requestSeq = ++current.seq;
  const end = new Date();
  const start = new Date(end.getTime() - 6 * 60 * 60 * 1000);
  queryLocalHistory(deviceId, {
    start: start.toISOString(), end: end.toISOString(),
    channels: pcuEnergyChannels(moduleId), limit: 2000,
  }).then(payload => {
    if (requestSeq !== current.seq || current.deviceId !== deviceId ||
        current.available !== true) return;
    const samples = [...(Array.isArray(payload?.samples) ? payload.samples : [])]
      .sort((a, b) => String(a.recorded_at || a.response_received_at || "")
        .localeCompare(String(b.recorded_at || b.response_received_at || "")));
    const usable = latestUsableComparisons(samples);
    for (const cell of cells) {
      const channel = cell.dataset.channel;
      const sample = usable.latest.get(channel);
      const measurement = comparisonMeasurement(sample);
      setComparisonCell(cell, measurement,
        `Locally integrated by the Omarchy RAM-first runtime from PCU module ${moduleId} low-side power; not a device counter; gaps are not bridged; module-scoped only`);
    }
  }).catch(error => {
    if (requestSeq !== current.seq || current.deviceId !== deviceId ||
        current.available !== true) return;
    reset(`Local PCU low-side energy integration unavailable · ${(error?.message || "offline").slice(0, 120)}`);
  });
}
function renderPcuComparison(tablePack, prefix, moduleId, m, {
  live = false, stale = false, allowLastVerified = false, summary = null,
  titleScope = "current scheduled telemetry", provenance = null,
  withheld = false, withheldReason = "",
} = {}) {
  if (!tablePack) return;
  const cells = tablePack.cells;
  const rowStale = live ? stale : false;
  const fieldOptions = {allowLastVerified};
  const cellFor = key => cells[`${moduleId}:${key}`];
  const field = key => withheld ? null : m[key];
  const stateCode = !withheld && m.state?.value != null ? Number(m.state.value) : null;
  const stateLabel = !withheld && (m.stateLabel?.value ||
    (stateCode != null ? pcuStateLabel(stateCode) : null));
  const reasonSuffix = withheld && withheldReason ? `; ${withheldReason}` : "";
  setPcuCardDisplayRow(cellFor("state"), stateLabel,
    !withheld && m.state ? {...m.state, value: stateCode ?? m.state.value} : null,
    `PCU ${moduleId} state 0x6020 (enum: 0 Update, 1 Check, 2 Normal, 3 Active, 4 Fault, 5 Permanent fault; raw code ${stateCode ?? "—"}); ${titleScope}${reasonSuffix}`,
    {stale, unit: stateCode != null ? `code ${stateCode}` : "",
      allowLastVerified});
  setPcuMeasurementRow(cellFor("hv"), field("hv"),
    `PCU ${moduleId} DC high-voltage side voltage 0x602C; ${titleScope}; no high-side current/power register documented${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  setPcuMeasurementRow(cellFor("lv_voltage"), field("lvVoltage"),
    `PCU ${moduleId} DC low-voltage side voltage 0x602D; ${titleScope}${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  setPcuMeasurementRow(cellFor("lv_current"), field("lvCurrent"),
    `PCU ${moduleId} DC low-side current 0x602E (charging positive, discharging negative); ${titleScope}${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  setPcuMeasurementRow(cellFor("lv_power"), field("lvPower"),
    `PCU ${moduleId} DC low-side power 0x602F (10 W/LSB; charging positive, discharging negative); ${titleScope}; not aggregate battery power${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  const lvVoltage = !withheld && m.lvVoltage?.value != null ? Number(m.lvVoltage.value) : null;
  const lvCurrent = !withheld && m.lvCurrent?.value != null ? Number(m.lvCurrent.value) : null;
  const vi = lvVoltage != null && lvCurrent != null &&
    Number.isFinite(lvVoltage) && Number.isFinite(lvCurrent) ?
    lvVoltage * lvCurrent : null;
  const viTimestamp = withheld ? null :
    ([pcuMeasurementTimestamp(m.lvVoltage),
      pcuMeasurementTimestamp(m.lvCurrent)].filter(Boolean).sort().at(-1) || null);
  setPcuCalculatedRow(cellFor("lv_vi"), vi, "W",
    `Calculated PCU ${moduleId} low-side V×I = 0x602D voltage × 0x602E current; derived from quantized words; descriptive only, not conversion loss or efficiency${reasonSuffix}`,
    viTimestamp, rowStale);
  setPcuMeasurementRow(cellFor("internal"), field("internal"),
    `PCU ${moduleId} chassis internal temperature 0x6021; ${titleScope}${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  setPcuMeasurementRow(cellFor("radiator"), field("radiator"),
    `PCU ${moduleId} radiator 1 temperature 0x6022; ${titleScope}${reasonSuffix}`,
    rowStale, `module-${moduleId}`, fieldOptions);
  const timing = withheld ? {timestamp: null, ageSeconds: null} : pcuLatestTiming(m);
  setPcuTableAgeCell(cellFor("age"), timing.timestamp, timing.ageSeconds,
    `Measurement age for PCU ${moduleId} (${titleScope})`, rowStale);
  if (provenance) {
    const idValue = m.id?.value ?? summary?.module_id ?? null;
    const serialText = summary?.serial_ascii || m.serial?.value || null;
    const serialWords = summary?.serial_words ||
      (Array.isArray(m.serialWords?.value) ? m.serialWords.value.join(", ") :
        m.serialWords?.value || null);
    setPcuCardDisplayRow(provenance.idRow,
      idValue != null ? `PCU ${moduleId}` :
        (pcuModuleHasData(m) ? `PCU ${moduleId}` : null),
      m.id ? {...m.id, value: idValue ?? m.id.value ?? 0} : null,
      `PCU ${moduleId} one-shot module identity 0x6010; firmware echoes the selected ordinal here, so serial and selector/population checks are required`,
      {stale: live ? false : stale, unit: idValue != null ? `ID ${idValue}` : "",
        allowLastVerified: true});
    setPcuCardTextRow(provenance.serialRow, serialText, m.serial || m.serialWords,
      `PCU ${moduleId} serial 0x6011–0x601A candidate ASCII high-byte-first (raw words preserved; ASCII/U16 conflict documented); module-specific capture`,
      {stale: live ? false : stale, allowLastVerified: true});
    setPcuCardTextRow(provenance.serialWordsRow,
      Array.isArray(m.serialWords?.value) ? m.serialWords.value.join(", ") :
        m.serialWords?.value || null,
      m.serialWords || m.serial,
      `PCU ${moduleId} serial raw words 0x6011–0x601A preserved for technical provenance`,
      {stale: live ? false : stale, allowLastVerified: true});
    const bits = [];
    const compactBits = [];
    const provenanceTiming = pcuLatestTiming({
      id: m.id, serial: m.serial, serialWords: m.serialWords,
    });
    const capturedAt = summary?.captured_at || provenanceTiming.timestamp;
    if (capturedAt) {
      bits.push(`captured ${capturedAt}`);
      compactBits.push(`captured ${capturedAt}`);
    }
    if (summary?.capture_order?.length) {
      bits.push(`capture order #${summary.capture_order.join(",")}`);
      compactBits.push(`order #${summary.capture_order.join(",")}`);
    }
    const raw = (m.serial || m.serialWords);
    if (raw?.source) bits.push(`source ${raw.source}`);
    if (raw?.freshness) {
      bits.push(`freshness ${raw.freshness}`);
      compactBits.push(raw.freshness);
    }
    if (raw?.semantic_status) bits.push(`semantics ${raw.semantic_status}`);
    if (raw?.raw_words?.length) bits.push(`raw words ${JSON.stringify(raw.raw_words)}`);
    const fullProvenance = bits.join(" · ") || "No verified module capture available";
    provenance.provenanceLine.textContent = compactBits.join(" · ") || fullProvenance;
    provenance.provenanceLine.title = fullProvenance;
  }
}
function renderPcuCardSelection(card, moduleId, m, {
  mode = "live", stale = false, summary = null,
} = {}) {
  const live = mode === "live";
  const hasData = pcuModuleHasData(m);
  const timing = pcuLatestTiming(m);
  const statusText = live ? (stale || !hasData ? "STALE" : "LIVE") :
    (stale || !hasData ? "STALE" : "LAST VERIFIED");
  const statusKind = statusText === "LIVE" ? "live" :
    statusText === "LAST VERIFIED" ? "last-verified" : "stale";
  const statusNode = card.status;
  if (statusNode) {
    statusNode.textContent = statusText;
    statusNode.dataset.status = statusKind;
  }
  const header = card.header;
  if (header) {
    header.title = timing.timestamp ?
      `PCU ${moduleId} · ${statusText} · captured ${timing.timestamp} · age ${pcuFormatAge(timing.ageSeconds)}` :
      `PCU ${moduleId} · ${statusText} · no capture timestamp available`;
  }
  return {statusText, statusKind, timing, hasData};
}
function renderPcuPanel(snapshot, map, deviceId, status, stale) {
  const host = document.getElementById("pcu-measurements");
  if (!host) return;
  if (!pcuPanelBuilt || !host.childElementCount) buildPcuPanel(host);
  deviceIdForPcu = deviceId;
  const get = name => map.get(name) || null;
  const selector = get("pcu_selector");
  const state = get("pcu_selected_state_code");
  const internal = get("pcu_selected_internal_temperature_c");
  const radiator = get("pcu_selected_radiator1_temperature_c");
  const electrode = {
    hv: get("pcu_selected_hv_voltage_v"),
    lvVoltage: get("pcu_selected_lv_voltage_v"),
    lvCurrent: get("pcu_selected_lv_current_a"),
    lvPower: get("pcu_selected_lv_power_w"),
  };
  const batteryTemp = get("battery1_temperature");
  const selectorContext = pcuSelectorContext(snapshot);
  const selectorBlock = selectorContext.selectorBlock;
  const selectorConsistent = selectorContext.consistent;
  const attributionWithheld = selectorContext.withheld ||
    pcuMeasurementAttributionWithheld(selector, selectorConsistent) ||
    ["pcu_selected_state_code", "pcu_selected_internal_temperature_c",
     "pcu_selected_hv_voltage_v", "pcu_selected_lv_voltage_v",
     "pcu_selected_lv_current_a", "pcu_selected_lv_power_w"]
      .some(name => pcuMeasurementAttributionWithheld(get(name),
        selectorConsistent));
  const attributionReason = selectorContext.reason;
  const moduleMaps = Object.fromEntries(PCU_MODULE_IDS.map(id =>
    [id, pcuModuleMeasurementMap(get, id)]));
  const automatic = snapshot?.pcu_dual && typeof snapshot.pcu_dual === "object" ?
    snapshot.pcu_dual : null;
  const automaticModules = automatic?.modules && typeof automatic.modules === "object" ?
    automatic.modules : null;
  const auto1 = pcuModuleMapAutomatic(moduleMaps[1]);
  const auto2 = pcuModuleMapAutomatic(moduleMaps[2]);
  const automaticPresent = Boolean(automatic && (automatic.enabled === true ||
    auto1 || auto2 || automaticModules));
  const hasModuleData = PCU_MODULE_IDS.some(id => pcuModuleHasData(moduleMaps[id]));
  const investigation = snapshot?.pcu_investigation;
  const historicalSequential = Boolean(investigation &&
    (investigation.capture_mode === "sequential_one_shot" ||
      investigation.simultaneous === false) &&
    (hasModuleData || (investigation.modules &&
      Object.keys(investigation.modules).length)));
  const dualMode = Boolean(historicalSequential ||
    (automaticPresent && hasModuleData));

  if (dualMode) {
    pcuPanel.single.hidden = true;
    pcuPanel.dual.hidden = false;
    const selectorValue = !attributionWithheld && selector &&
      Number.isFinite(Number(selector.value)) ?
      Math.trunc(Number(selector.value)) : null;
    const liveCore = attributionWithheld ? {
      state: null, internal: null, radiator: null,
      hv: null, lvVoltage: null, lvCurrent: null, lvPower: null,
    } : {
      state, internal, radiator,
      hv: electrode.hv,
      lvVoltage: electrode.lvVoltage,
      lvCurrent: electrode.lvCurrent,
      lvPower: electrode.lvPower,
    };
    const liveMeasurements = Object.values(liveCore).filter(Boolean);
    const selectedLiveFresh = !stale && !attributionWithheld &&
      selectorConsistent !== false &&
      selectorValue === 1 && liveMeasurements.length > 0 &&
      liveMeasurements.every(measurement => pcuMeasurementFresh(measurement, false));
    const autoSummary = moduleId => {
      const item = automaticModules?.[moduleId];
      return item && (item.serial_ascii || item.fresh === true ||
        item.captured_at) ? item : null;
    };
    const pcu1Summary = autoSummary("1") ||
      investigation?.modules?.["1"] || automaticModules?.["1"] || null;
    const pcu2Summary = autoSummary("2") ||
      investigation?.modules?.["2"] || automaticModules?.["2"] || null;
    // Automatic measurements take precedence over the historical one-shot
    // capture whenever valid. Only fall back to selected live telemetry for
    // PCU 1 when no automatic module 1 measurement exists.
    const pcu1Map = auto1 ? moduleMaps[1] : {
      ...moduleMaps[1],
      state,
      stateLabel: null,
      internal,
      radiator,
      hv: electrode.hv,
      lvVoltage: electrode.lvVoltage,
      lvCurrent: electrode.lvCurrent,
      lvPower: electrode.lvPower,
    };
    // Automatic dual-PCU captures carry their own identity and restoration
    // qualification; withholding the separate selected-module blocks (for
    // example a missing selected-module selector_check) must not hide valid
    // automatic module telemetry. Selected-module fallback remains gated by
    // attributionWithheld below.
    const auto1Fresh = auto1 &&
      pcu1Summary?.fresh === true &&
      pcuMeasurementsAllFresh(pcu1Map, stale) &&
      selectorConsistent !== false;
    const liveFresh = auto1 ? Boolean(auto1Fresh) : selectedLiveFresh;
    const verified = investigation?.ok === true &&
      investigation?.outcome === "success" &&
      investigation?.restoration_verified === true &&
      investigation?.sequential === true &&
      investigation?.simultaneous === false;
    const pcu2Map = moduleMaps[2];
    const auto2Fresh = auto2 &&
      pcu2Summary?.fresh === true &&
      pcuMeasurementsAllFresh(pcu2Map, stale);
    const auto2LastVerified = auto2 && pcuModuleHasData(pcu2Map) &&
      (pcu2Summary?.freshness === "last_verified" ||
       pcu2Map.lvPower?.freshness === "last_verified" ||
       automatic?.restoration?.verified === true);
    const pcu2Verified = Boolean(
      auto2Fresh || auto2LastVerified ||
      (!auto2 && verified && pcuModuleHasData(pcu2Map)));
    const pcu2Live = Boolean(auto2Fresh);
    const liveStatus = liveFresh ? "LIVE" : "STALE";
    const pcu2Status = pcu2Live ? "LIVE" :
      (pcu2Verified ? "LAST VERIFIED" : "STALE");
    const liveTiming = pcuLatestTiming(auto1 ? pcu1Map : liveCore);
    const pcu2Timing = pcuLatestTiming(pcu2Map);
    pcuPanel.selected.textContent = `PCU 1: ${liveStatus} · PCU 2: ${pcu2Status}`;
    pcuPanel.selected.title = auto1 || auto2 ?
      "PCU 1 and PCU 2 use automatic sequential scheduled dual-PCU capture telemetry when valid (never simultaneous); the historical one-shot investigation capture remains separate." :
      "PCU 1 comes from current scheduled acquisition telemetry (selector 0x6044 read-only). PCU 2 comes from its last verified one-shot investigation capture. Historical sequential comparison is preserved separately in collapsible details.";
    pcuPanel.freshness.textContent =
      `Age: PCU 1 ${liveTiming.ageSeconds == null ? "—" : pcuFormatAge(liveTiming.ageSeconds)} · PCU 2 ${pcu2Timing.ageSeconds == null ? "—" : pcuFormatAge(pcu2Timing.ageSeconds)}`;
    pcuPanel.freshness.title = "Independent per-module measurement ages. Automatic sequential captures are never simultaneous; historical values are never labelled as fresh live measurements.";
    const scopeText = pcu2Live && liveStatus === "LIVE" ? "live" :
      (pcu2Verified ? "live-and-last-verified" : "stale");
    pcuPanel.scope.textContent = auto1 || auto2 ?
      "Scope: automatic sequential PCU 1 / PCU 2 · historical comparison separate" :
      "Scope: PCU 1 live scheduled · PCU 2 last verified · historical comparison separate";
    pcuPanel.scope.title = "Automatic sequential dual-PCU captures and/or the last verified investigation capture are shown with their actual timestamps; no simultaneous claim or cross-module aggregation is made.";
    pcuPanel.dualNote.title = auto1 || auto2 ?
      "PCU 1 and PCU 2: automatic sequential captures with selector restoration verification; not simultaneous; historical one-shot comparison remains separate." :
      (investigation?.restoration_verified ?
        "PCU 1: current scheduled telemetry · PCU 2: last verified one-shot capture · not simultaneous · selector restoration verified for historical capture." :
        "PCU 1: current scheduled telemetry · PCU 2: last verified one-shot capture · not simultaneous.");
    pcuPanel.dualNote.textContent = auto1 || auto2 ?
      "Automatic sequential PCU 1 / PCU 2 capture · not simultaneous · historical comparison separate." :
      (investigation?.restoration_verified ?
        "PCU 1 current scheduled · PCU 2 last verified one-shot · not simultaneous · restoration verified." :
        "PCU 1 current scheduled · PCU 2 last verified one-shot · not simultaneous.");
    host.dataset.pcuSelectorConsistent = selectorConsistent === false ? "false" :
      selectorConsistent === true ? "true" : "unknown";
    host.dataset.pcuModule = "1,2";
    host.dataset.pcuPcu1Status = liveStatus.toLowerCase();
    host.dataset.pcuPcu2Status = pcu2Status.toLowerCase().replace(" ", "-");
    const automaticFreshForAttribution = Boolean(
      (auto1 && auto1Fresh) || (auto2 && pcu2Live));
    const panelAttributionWithheld = attributionWithheld &&
      !automaticFreshForAttribution;
    host.dataset.pcuFreshness = panelAttributionWithheld ?
      (selectorConsistent === false ? "selector_inconsistent" :
        "attribution_withheld") : (liveFresh ? "live" : "stale");
    host.dataset.pcuAttribution = panelAttributionWithheld ?
      "withheld" : "verified";
    if (panelAttributionWithheld) {
      host.dataset.pcuWithheldReason = attributionReason;
    } else {
      delete host.dataset.pcuWithheldReason;
    }
    host.dataset.pcuScope = scopeText;
    host.dataset.pcuSimultaneous = "false";
    host.dataset.pcuCaptureMode = auto1 || auto2 ? "automatic-dual" : "dual-source";

    renderPcuComparison(pcuPanel.comparison, "pcu_module", 1, pcu1Map, {
      live: true, stale: !liveFresh, allowLastVerified: false,
      summary: pcu1Summary,
      titleScope: auto1 ? "automatic sequential PCU 1 capture" :
        "current scheduled telemetry",
      provenance: pcuPanel.provenance[1],
      withheld: attributionWithheld && !auto1,
      withheldReason: attributionReason,
    });
    renderPcuComparison(pcuPanel.comparison, "pcu_module", 2, pcu2Map, {
      live: pcu2Live, stale: !pcu2Verified,
      allowLastVerified: !pcu2Live,
      summary: pcu2Summary,
      titleScope: pcu2Live ? "automatic live scheduled PCU 2 capture" :
        "last verified PCU 2 capture",
      provenance: pcuPanel.provenance[2],
    });
    renderPcuCardSelection({status: pcuPanel.comparison.statuses[1],
      header: pcuPanel.comparison.headers[1]}, 1, pcu1Map,
      {mode: "live", stale: !liveFresh, summary: pcu1Summary});
    renderPcuCardSelection({status: pcuPanel.comparison.statuses[2],
      header: pcuPanel.comparison.headers[2]}, 2, pcu2Map,
      {mode: pcu2Live ? "live" : "last_verified", stale: !pcu2Verified,
       summary: pcu2Summary});
    schedulePcuTableEnergy(pcuPanel.comparison.table, deviceId, 1,
      pcuModuleHasData(pcu1Map) && liveFresh);
    schedulePcuTableEnergy(pcuPanel.comparison.table, deviceId, 2,
      pcuModuleHasData(pcu2Map) && pcu2Verified);

    const historyMaps = Object.fromEntries(PCU_MODULE_IDS.map(id =>
      [id, pcuModuleMeasurementMap(get, id, "pcu_history_module")]));
    const hasSeparateHistory = PCU_MODULE_IDS.some(id =>
      pcuModuleHasData(historyMaps[id]));
    const displayHistoryMaps = hasSeparateHistory ? historyMaps : moduleMaps;
    const historyHasData = PCU_MODULE_IDS.some(id =>
      pcuModuleHasData(displayHistoryMaps[id]));
    pcuPanel.history.hidden = !historyHasData;
    pcuPanel.historyNote.title = investigation?.restoration_verified ?
      "Original verified one-shot PCU 1 then PCU 2 capture, preserved separately with actual historical timestamps; selector restoration verified. Not live measurements." :
      "Original one-shot PCU 1 then PCU 2 capture, preserved separately with actual historical timestamps; not simultaneous and not live.";
    pcuPanel.historyNote.textContent = investigation?.restoration_verified ?
      "Historical one-shot PCU 1 → PCU 2 capture · not simultaneous · not live · selector restoration verified." :
      "Historical one-shot PCU 1 → PCU 2 capture · not simultaneous · not live.";
    pcuPanel.historyMeta.textContent = PCU_MODULE_IDS.map(id => {
      const timing = pcuLatestTiming(displayHistoryMaps[id]);
      const summary = investigation?.modules?.[String(id)] || null;
      const order = Array.isArray(summary?.capture_order) && summary.capture_order.length ?
        ` · order #${summary.capture_order.join(",")}` : "";
      return `PCU ${id}: ${timing.timestamp || "timestamp unavailable"}${order}`;
    }).join(" · ");
    if (historyHasData) {
      for (const id of PCU_MODULE_IDS) {
        const summary = investigation?.modules?.[String(id)] || null;
        renderPcuComparison(pcuPanel.historyTable, "pcu_history_module", id,
          displayHistoryMaps[id], {
            live: false, stale: false, allowLastVerified: true,
            summary, titleScope: "historical sequential one-shot capture (not live)",
            provenance: null,
          });
        renderPcuCardSelection({status: pcuPanel.historyTable.statuses[id],
          header: pcuPanel.historyTable.headers[id]}, id,
          displayHistoryMaps[id],
          {mode: "last_verified", stale: false, summary});
      }
    }
    return;
  }

  pcuPanel.single.hidden = false;
  pcuPanel.dual.hidden = true;
  pcuPanel.history.hidden = true;
  host.dataset.pcuSimultaneous = "not_applicable";
  host.dataset.pcuCaptureMode = "selected-module";
  host.dataset.pcuScope = "selected-module";
  const measurements = PCU_TELEMETRY_CHANNELS.map(get);
  const available = attributionWithheld ? [] : measurements.filter(Boolean);
  const freshCount = attributionWithheld ? 0 :
    measurements.filter(m => pcuMeasurementFresh(m, stale)).length;
  const selectorValue = !attributionWithheld && selector &&
    Number.isFinite(Number(selector.value)) ?
    Math.trunc(Number(selector.value)) : null;
  const latestTimestamp = available.map(m => m.response_received_at || m.recorded_at)
    .filter(Boolean).sort().at(-1) || null;
  const timeText = pcuShortTime(latestTimestamp);
  pcuPanel.selected.textContent = attributionWithheld ?
    "Selected module: unavailable — attribution withheld" :
    selectorConsistent === false ?
      "Selected module: selector inconsistent" :
      selectorValue != null ? `Selected module: PCU ${selectorValue}` :
        "Selected module: not in current snapshot";
  pcuPanel.selected.title = attributionWithheld ?
    `Selected-module attribution withheld: ${attributionReason}` :
    selectorConsistent === false ?
      "PCU selector readback before and after the measurement group did not match; module attribution is withheld and no selector write was performed" :
      selectorValue != null ?
        `Selected PCU module from read-only selector 0x6044${selectorConsistent === true ? " (before/after match)" : ""}; module 2 telemetry is not acquired without a selector write` :
        "Selected PCU module selector not present in the current snapshot";
  host.dataset.pcuSelectorConsistent = selectorConsistent === false ? "false" :
    selectorConsistent === true ? "true" : "unknown";
  host.dataset.pcuAttribution = attributionWithheld ? "withheld" : "verified";
  if (attributionWithheld) host.dataset.pcuWithheldReason = attributionReason;
  else delete host.dataset.pcuWithheldReason;
  let freshnessText = "Freshness: not in current snapshot";
  if (attributionWithheld) {
    freshnessText = selectorConsistent === false ?
      "Freshness: selector inconsistent · attribution withheld" :
      "Freshness: attribution withheld";
  } else if (available.length) {
    if (stale) freshnessText = `Freshness: stale${timeText ? ` · last ${timeText}` : ""}`;
    else if (freshCount === measurements.length)
      freshnessText = `Freshness: fresh${timeText ? ` · ${timeText}` : ""}`;
    else if (freshCount > 0)
      freshnessText = `Freshness: partial${timeText ? ` · ${timeText}` : ""}`;
    else freshnessText = `Freshness: stale${timeText ? ` · last ${timeText}` : ""}`;
  } else if (stale) {
    freshnessText = "Freshness: stale · PCU telemetry not in current snapshot";
  }
  if (selectorConsistent === false)
    freshnessText = `Freshness: selector inconsistent${attributionWithheld ? " · attribution withheld" : ""}`;
  pcuPanel.freshness.textContent = freshnessText;
  pcuPanel.freshness.title = attributionWithheld ?
    `Selected-module values withheld: ${attributionReason}` :
    "Freshness reflects the current non-stale snapshot plus successful communication/decode outcomes; PCU rows also show their own acquisition timestamps. PCU blocks are optional slow reads (selected module only), bracketed by selector readbacks.";
  pcuPanel.scope.textContent = attributionWithheld ?
    "Scope: unavailable — selected-module attribution withheld" :
    "Scope: selected module only";
  pcuPanel.scope.title = attributionWithheld ?
    attributionReason :
    "Selected PCU module telemetry only; selector 0x6044 is read-only and never written. Module 2 values are not acquired or fabricated. High-side current/power and conversion efficiency are not documented or estimated.";
  host.dataset.pcuModule = selectorValue != null ? String(selectorValue) : "";
  host.dataset.pcuPcu1Status = "";
  host.dataset.pcuPcu2Status = "";
  host.dataset.pcuFreshness = attributionWithheld ?
    (selectorConsistent === false ? "selector_inconsistent" : "attribution_withheld") :
    freshnessText.includes("selector inconsistent") ? "selector_inconsistent" :
    freshnessText.includes("partial") ? "partial" :
    freshnessText.includes("not acquired") ||
    freshnessText.includes("not in current snapshot") ? "not_acquired" :
    freshnessText.includes("stale") ? "stale" : "fresh";

  const stateLabel = !attributionWithheld && state ? pcuStateLabel(state.value) : null;
  const stateCode = !attributionWithheld && state && state.value != null ?
    Number(state.value) : null;
  const withheldTitle = attributionWithheld ?
    `Selected-module attribution withheld: ${attributionReason}` : null;
  setPcuDisplayRow(pcuPanel.selectedRow,
    selectorValue != null ? `PCU ${selectorValue}` : null,
    attributionWithheld ? null : selector,
    withheldTitle ||
    "Selected PCU module from read-only selector 0x6044; selected-module scope only; module 2 not acquired without a selector write",
    {stale: stale || attributionWithheld});
  setPcuDisplayRow(pcuPanel.stateRow, stateLabel,
    attributionWithheld ? null : state,
    `${withheldTitle || `Selected PCU module state 0x6020 (enum: 0 Update, 1 Check, 2 Normal, 3 Active, 4 Fault, 5 Permanent fault; raw code ${stateCode ?? "—"}); selected-module scope only`}`,
    {stale: stale || attributionWithheld,
      unit: stateCode != null ? `code ${stateCode}` : ""});

  setPcuMeasurementRow(pcuPanel.hvVoltageRow,
    attributionWithheld ? null : electrode.hv,
    `${withheldTitle || "Selected PCU DC high-voltage side voltage 0x602C (documented U16 ×0.1 V); no high-side current/power register documented"}`,
    stale || attributionWithheld);
  setPcuMeasurementRow(pcuPanel.lvVoltageRow,
    attributionWithheld ? null : electrode.lvVoltage,
    `${withheldTitle || "Selected PCU DC low-voltage side voltage 0x602D (documented U16 ×0.1 V); selected-module scope"}`,
    stale || attributionWithheld);
  setPcuMeasurementRow(pcuPanel.lvCurrentRow,
    attributionWithheld ? null : electrode.lvCurrent,
    `${withheldTitle || "Selected PCU DC low-side current 0x602E (documented S16 ×0.1 A; charging positive, discharging negative); selected-module scope"}`,
    stale || attributionWithheld);
  setPcuMeasurementRow(pcuPanel.lvPowerRow,
    attributionWithheld ? null : electrode.lvPower,
    `${withheldTitle || "Selected PCU DC low-side power 0x602F (documented S16 ×0.01 kW = 10 W/LSB; charging positive, discharging negative); selected-module low-side only; not aggregate battery charging power or a conversion-efficiency estimate"}`,
    stale || attributionWithheld);

  setPcuMeasurementRow(pcuPanel.internalRow,
    attributionWithheld ? null : internal,
    `${withheldTitle || "Selected PCU chassis internal temperature 0x6021 (documented U16 ×1 °C)"}`,
    stale || attributionWithheld);
  setPcuMeasurementRow(pcuPanel.radiatorRow,
    attributionWithheld ? null : radiator,
    `${withheldTitle || "Selected PCU radiator 1 temperature 0x6022 (documented S16 ×1 °C)"}`,
    stale || attributionWithheld);
  setPcuMeasurementRow(pcuPanel.batteryTempRow, batteryTemp,
    "Inverter battery interface temperature 0x0607; comparison reference only; existing Battery panel remains independent", stale);

  const deltaFresh = !attributionWithheld && selectorConsistent !== false &&
    pcuMeasurementFresh(internal, stale) &&
    pcuMeasurementFresh(batteryTemp, stale);
  if (deltaFresh) {
    const pcuTemp = Number(internal.value);
    const batteryValue = Number(batteryTemp.value);
    const delta = pcuTemp - batteryValue;
    const calculation = {
      name: PCU_TEMPERATURE_DELTA_CHANNEL,
      channel: PCU_TEMPERATURE_DELTA_CHANNEL,
      value: delta, unit: "°C", calculated: true,
      semantic_status: "calculated",
      formula: "pcu_selected_internal_temperature_c − battery1_temperature",
      assumption: "Same current non-stale snapshot; selected PCU chassis internal temperature minus inverter battery temperature; not a thermal model, limit or calibrated agreement",
      source_location: "Selected PCU internal temperature 0x6021 and inverter battery temperature 0x0607",
      boundary: "Selected PCU module thermal reading vs inverter battery interface; module 2 not acquired",
      sources: [
        {name: "pcu_selected_internal_temperature_c", value: internal.value,
         unit: internal.unit, measurement_id: internal.measurement_id,
         response_received_at: internal.response_received_at},
        {name: "battery1_temperature", value: batteryTemp.value,
         unit: batteryTemp.unit, measurement_id: batteryTemp.measurement_id,
         response_received_at: batteryTemp.response_received_at},
      ],
    };
    setPcuDeltaRow(pcuPanel.deltaRow, delta,
      `Calculated from fresh selected PCU internal ${pcuTemp.toFixed(1)} °C and battery ${batteryValue.toFixed(1)} °C; selected-module scope; not a thermal model or limit`,
      calculation, stale);
  } else {
    const reason = stale ?
      "Requires fresh PCU internal temperature and battery temperature; current snapshot is stale" :
      (!internal || !batteryTemp) ?
        "Requires fresh selected PCU internal temperature and inverter battery temperature; measurement missing in current snapshot" :
        "Requires fresh PCU internal temperature and battery temperature; one or both measurements are not fresh";
    setPcuDeltaRow(pcuPanel.deltaRow, null, reason, null, stale);
  }
  const hasPcu = !attributionWithheld && measurements.some(Boolean);
  schedulePcuEnergy(pcuPanel.energyGrid, pcuPanel.energyMeta, deviceId,
    hasPcu && selectorConsistent !== false && !attributionWithheld,
    attributionWithheld ? null : selectorValue);
}
function resetPcuEnergy(grid, meta, message = "RAM-first local integration · not device counter") {
  if (!grid) return;
  grid.dataset.pcuEnergyModule = "";
  if (meta) {
    meta.textContent = message;
    meta.title = "Locally integrated by the Omarchy RAM-first runtime from selected PCU low-side power, separated by module identity; not a device counter; gaps are not bridged";
  }
  for (const [key] of PCU_ENERGY_KINDS) {
    const item = grid.querySelector(`[data-pcu-energy="${key}"]`);
    setComparisonCell(item, null, "No fresh locally integrated PCU low-side energy sample yet");
  }
}
function renderPcuEnergy(grid, meta, payload, error = null, moduleId = null) {
  if (!grid) return;
  grid.dataset.pcuEnergyModule = moduleId != null ? String(moduleId) : "";
  if (error) {
    if (meta) {
      meta.textContent = `Local integration unavailable · ${(error?.message || "offline").slice(0, 120)}`;
      meta.title = "Existing live PCU measurements remain displayed; no additional device request was made";
    }
    for (const [key] of PCU_ENERGY_KINDS)
      setComparisonCell(grid.querySelector(`[data-pcu-energy="${key}"]`), null,
        "Local PCU low-side energy integration unavailable or not yet recorded");
    return;
  }
  const samples = [...(Array.isArray(payload?.samples) ? payload.samples : [])]
    .sort((a, b) => String(a.recorded_at || a.response_received_at || "")
      .localeCompare(String(b.recorded_at || b.response_received_at || "")));
  const usable = latestUsableComparisons(samples);
  let latestTime = null;
  for (let index = 0; index < PCU_ENERGY_KINDS.length; index += 1) {
    const [key] = PCU_ENERGY_KINDS[index];
    const channel = pcuEnergyChannels(moduleId)[index];
    const sample = channel ? usable.latest.get(channel) : null;
    const measurement = comparisonMeasurement(sample);
    if (measurement?.recorded_at) latestTime = latestTime && latestTime > measurement.recorded_at ?
      latestTime : measurement.recorded_at;
    setComparisonCell(grid.querySelector(`[data-pcu-energy="${key}"]`), measurement,
      `Locally integrated by the Omarchy RAM-first runtime from selected PCU module ${moduleId ?? "—"} low-side power; not a device counter; gaps are not bridged; module-scoped only`);
  }
  if (meta) {
    meta.textContent = latestTime ?
      `PCU module ${moduleId ?? "—"} · RAM-first local integration · latest ${pcuShortTime(latestTime)} · not device counter` :
      `PCU module ${moduleId ?? "—"} · no fresh locally integrated low-side energy sample yet`;
    meta.title = "Locally integrated by the Omarchy RAM-first runtime from selected PCU low-side power; accumulators are separated by module identity and gaps are not bridged; not a device counter";
  }
}
function schedulePcuEnergy(grid, meta, deviceId, hasPcu, moduleId) {
  if (!grid) return;
  if (pageHidden() || isPanelContentHidden("battery-pcu")) return;
  const validModule = Number.isInteger(moduleId) && moduleId >= 1 && moduleId <= 32;
  let state = pcuEnergyRequests.get(grid);
  if (!state) {
    state = {deviceId: null, moduleId: null, fetchedAt: 0, seq: 0};
    pcuEnergyRequests.set(grid, state);
  }
  if (!deviceId || !hasPcu || !validModule) {
    if (state.deviceId !== deviceId || state.moduleId !== moduleId ||
        state.fetchedAt !== 0) {
      state.deviceId = deviceId;
      state.moduleId = moduleId;
      state.fetchedAt = 0;
      state.seq += 1;
      resetPcuEnergy(grid, meta, validModule ?
        `PCU module ${moduleId} · RAM-first local integration · not device counter` :
        "Select a known PCU module to view module-scoped energy integration");
    }
    return;
  }
  const now = Date.now();
  if (state.deviceId === deviceId && state.moduleId === moduleId &&
      now - state.fetchedAt < 10000) return;
  state.deviceId = deviceId;
  state.moduleId = moduleId;
  state.fetchedAt = now;
  const requestSeq = ++state.seq;
  state.controller?.abort();
  const controller = new AbortController();
  state.controller = controller;
  const end = new Date();
  const start = new Date(end.getTime() - 6 * 60 * 60 * 1000);
  const channels = pcuEnergyChannels(moduleId);
  queryLocalHistory(deviceId, {
    start: start.toISOString(), end: end.toISOString(),
    channels, limit: 2000,
  }, controller.signal).then(payload => {
    if (requestSeq !== state.seq || state.deviceId !== deviceId ||
        state.moduleId !== moduleId) return;
    renderPcuEnergy(grid, meta, payload, null, moduleId);
  }).catch(error => {
    if (requestSeq !== state.seq || state.deviceId !== deviceId ||
        state.moduleId !== moduleId) return;
    renderPcuEnergy(grid, meta, null, error, moduleId);
  });
}
export function signed(value) { return formatValue(value, "active_power", "W"); }
export function byName(snapshot) { return new Map((snapshot?.measurements || []).map(m => [m.name, m])); }
function createRow(label, id) {
  const element = document.createElement("div");
  element.className = "measurement-row";
  element.dataset.channel = id;
  const name = document.createElement("span");
  name.className = "label";
  name.textContent = label;
  const value = document.createElement("strong");
  value.textContent = "—";
  const unit = document.createElement("span");
  unit.className = "unit";
  const indicator = document.createElement("span");
  indicator.className = "measurement-indicator is-empty";
  indicator.setAttribute("aria-hidden", "true");
  element.append(name, value, unit, indicator);
  return element;
}
function attachMeter(row, {group, phase = "total", config}) {
  if (row.querySelector(".cell-meter")) return null;
  row.classList.add("metered");
  row.dataset.phase = phase;
  row.dataset.quantity = GROUP_QUANTITY[group] || quantityOf(row.dataset.channel);
  row.dataset.meter = config.signed ? "signed" : "unsigned";
  const meter = document.createElement("span");
  meter.className = "cell-meter";
  meter.setAttribute("aria-hidden", "true");
  for (const part of ["meter-track", "meter-trail pos", "meter-trail neg",
                      "meter-level pos", "meter-level neg",
                      "meter-peak pos", "meter-peak neg", "meter-instant"]) {
    const span = document.createElement("span");
    span.className = part;
    meter.append(span);
  }
  row.append(meter);
  const item = {cell: row, channel: row.dataset.channel, phase,
                meter: true, group, config, diagnosticChannel: null,
                labelEl: row.querySelector(".label"),
                row: row.dataset.channel};
  dcMeterCells.push(item);
  return item;
}

function setValue(element, m, channel, {stale = false} = {}) {
  const number = element.querySelector("strong");
  const diagnostic = Boolean(m?.diagnostic_display || m?.diagnostic_only ||
    m?.source === "diagnostic" ||
    m?.basis === "diagnostic_mask_unsupported_phase_active_power");
  number.textContent = m ? formatValue(m.value, channel, m.unit) : "—";
  if (m?.capability_status === "unsupported" && !diagnostic)
    number.textContent = "—";
  const presentation = electricalPresentation(channel, m?.value, m, {
    valueText: number.textContent, stale,
  });
  number.classList.remove("power-positive", "power-negative", "power-zero");
  applyElectricalValue(number, presentation);
  element.dataset.quantity = presentation.quantity;
  element.dataset.stale = stale ? "true" : "false";
  if (presentation.boundary) element.dataset.powerBoundary = presentation.boundary;
  else delete element.dataset.powerBoundary;
  if (presentation.direction) {
    element.dataset.direction = presentation.direction.state;
    element.dataset.directionUnvalidated = presentation.direction.unvalidated ? "true" : "false";
  } else {
    delete element.dataset.direction;
    delete element.dataset.directionUnvalidated;
  }
  const sign = presentation.quantity === "active" && !presentation.missing && m
    ? presentation.direction?.arithmeticSign || "" : "";
  if (sign) element.dataset.sign = sign;
  else delete element.dataset.sign;
  const word = m?.capability_word;
  const diagnosticNote = diagnostic ?
    "; DIAGNOSTIC ONLY: mask-unsupported phase active power; arithmetic consistency only, not physically validated; excluded from production aggregates and energy" : "";
  const activeLoadChannel = channel.startsWith("load_active_power_");
  const activeLoadNote = activeLoadChannel ? LOAD_PROVENANCE_NOTES[channel] : null;
  const rawTitle = m ? `${m.semantic_status}; sign: ${m.sign_status}; capability: ${m.capability_status || "unknown"}${
    word == null ? "" : `; original word 0x${word.toString(16).toUpperCase().padStart(4, "0")}`}${
    m.capability_status === "unsupported" && word ?
      "; mask declares unsupported but the device returned a non-zero word (unresolved)" : ""}; ${
    m.response_received_at || "calculation"}${
    m.outside_expected_range ? "; OUTSIDE EXPECTED |PF| ≤ 1 (unchanged)" : ""}${diagnosticNote}` :
    "No acquired measurement in latest cycle";
  const info = measurementIndicator(m, {
    valueText: number.textContent, direction: presentation.direction,
  });
  const directionNote = presentation.direction ?
    presentation.direction.accessibleLabel : "";
  number.title = m ? `${rawTitle}; ${info.description}` +
    `${directionNote ? `; ${directionNote}` : ""}${activeLoadNote ? `; ${activeLoadNote}` : ""}` : rawTitle;
  if (presentation.direction) {
    number.setAttribute("aria-label", `${number.textContent} ${m?.unit === "1" ? "" : normalizeUnit(m?.unit || "")}` +
      `${directionNote ? `; ${directionNote}` : ""}`);
  } else {
    number.removeAttribute("aria-label");
  }
  const label = element.querySelector(".label");
  if (label) {
    const baseLabelTitle = activeLoadNote ? activeLoadNote : m?.outside_expected_range ?
      "Unexpected calculated PF magnitude; original P/S is preserved" :
      diagnostic ?
        "Diagnostic only: mask-unsupported phase active power; not independently validated or calculation-eligible" :
      m?.capability_status === "unsupported" ?
        "Declared unsupported by this response's capability mask; the original word remains stored" :
      channel.includes("power_factor_") && channel.endsWith("_candidate") ?
        "Candidate inverter power-factor definition; validation pending" : "";
    label.title = [baseLabelTitle,
      presentation.direction?.unvalidated ? presentation.direction.qualification : null]
      .filter(Boolean).join(" · ");
  }
  element._titleBase = number.title;
  element.classList.toggle("unexpected", Boolean(m?.outside_expected_range));
  element.classList.toggle("provisional", Boolean(m && (
    m.semantic_status === "candidate" || m.semantic_status === "provisional" ||
    m.capability_status === "unknown")));
  const unit = element.querySelector(".unit");
  if (unit) unit.textContent = normalizeUnit(m?.unit === "1" ? "" : m?.unit || "");
  let indicator = [...element.children].find(child =>
    child.classList.contains("measurement-indicator"));
  if (!indicator) {
    indicator = document.createElement("span");
    indicator.className = "measurement-indicator is-empty";
    unit ? unit.insertAdjacentElement("afterend", indicator) : element.append(indicator);
  }
  applyMeasurementIndicator(element, m, {
    indicator, info, prefix: rawTitle, separator: "; "});
  element.classList.toggle("unavailable", !m || number.textContent === "—");
  element.dataset.valueAvailable = m && number.textContent !== "—" ? "true" : "false";
  element.dataset.capability = m?.capability_status || "";
  const measurementState = m?.capability_status === "unsupported" ? "unsupported" :
    !m || number.textContent === "—" ? "unavailable" :
    Number(m.value) === 0 ? "zero" : "measured";
  element.dataset.measurementState = measurementState;
  element.dataset.diagnostic = diagnostic ? "true" : "false";
  element.dataset.origin = info.origin;
  element.dataset.qualification = info.qualification || "";
  element.dataset.indicator = info.symbols;
  const numeric = m && number.textContent !== "—" ? Number(m.value) : null;
  element.dataset.numeric = numeric != null && Number.isFinite(numeric) ? String(numeric) : "";
}
function setRow(element, m, {stale = false} = {}) {
  setValue(element, m, element.dataset.channel, {stale});
}
function setDerivedRow(row, value, unit, title, provisional = false, measurement = null,
                       {stale = false, channel = null} = {}) {
  if (!row) return;
  const strong = row.querySelector("strong");
  strong.textContent = value == null ? "—" : value;
  strong.title = title || "";
  row.querySelector(".unit").textContent = normalizeUnit(unit || "");
  const name = channel || row.dataset.channel || "derived";
  const presentation = electricalPresentation(name, typeof value === "number" ? value : null,
    measurement, {valueText: strong.textContent, unit, stale});
  strong.classList.remove("power-positive", "power-negative", "power-zero");
  applyElectricalValue(strong, presentation);
  row.dataset.quantity = presentation.quantity;
  row.dataset.stale = stale ? "true" : "false";
  if (presentation.quantity === "active" && value != null) {
    const sign = presentation.direction?.arithmeticSign;
    if (sign) row.dataset.sign = sign;
    if (presentation.direction) row.dataset.direction = presentation.direction.state;
  }
  row.classList.toggle("provisional", Boolean(provisional));
  const info = measurementIndicator(measurement || {value, unit},
    {valueText: strong.textContent, direction: presentation.direction});
  if (title && info.description && measurement)
    strong.title = `${title}; ${info.description}`;
  const indicator = [...row.children].find(child =>
    child.classList.contains("measurement-indicator"));
  applyMeasurementIndicator(row, measurement || {value, unit}, {
    indicator, info, prefix: strong.title || "", separator: "; "});
  row.dataset.origin = info.origin;
  row.dataset.qualification = info.qualification || "";
  row.dataset.indicator = info.symbols;
}
const UNIT_SUFFIXES = new Set(["text", "raw", "bitmask", "count", "cycle"]);
export const displayUnit = unit => !unit || unit === "1" || UNIT_SUFFIXES.has(unit) ? "" : normalizeUnit(unit);
export const hexWord = (value, width = 4) => `0x${Number(value).toString(16)
  .toUpperCase().padStart(width, "0")}`;
export function onlineGroups(value) {
  const number = Number(value);
  if (!Number.isInteger(number) || number < 0 || number > 0xFFFF) return null;
  return Array.from({length: 16}, (_, bit) => bit + 1)
    .filter(group => (number >> (group - 1)) & 1);
}
export function setBitList(value, width = 32) {
  const bits = [];
  for (let bit = 0; bit < width; bit += 1)
    if ((Number(value) >> bit) & 1) bits.push(bit);
  return bits;
}
function provenance(observation) {
  if (!observation) return "";
  return `${observation.observed_at} · ${hexWord(observation.register)} · ${
    observation.catalogue_id}@${observation.catalogue_version} · ${observation.decoder_version} · ${
    observation.validation_status}`;
}
export function packLayoutText(value) {
  const layout = Number(value);
  if (!Number.isInteger(layout) || layout < 0 || layout > 0xFFFF)
    return {value: "Unresolved", detail: `original value ${JSON.stringify(value)}`};
  const groups = (layout >> 8) & 0xFF, packs = layout & 0xFF;
  if (!groups || !packs)
    return {value: `Unresolved ${hexWord(layout)}`, detail: "a zero group/pack field cannot describe a tower"};
  return {value: `${groups} group${groups === 1 ? "" : "s"} × ${packs} pack${packs === 1 ? "" : "s"} (${hexWord(layout)})`,
          detail: "documented byte layout, provisional decoding"};
}
function capacityFreshness(inferred) {
  const freshness = inferred?.freshness || {};
  const state = {current: "Current", last_known: "Last known", stale: "Stale"}[freshness.state] || "Unresolved";
  const observed = inferred?.snapshot_completed_at || inferred?.observed_at;
  const refresh = freshness.refresh === "interrupted" ? " · refresh interrupted" :
    freshness.refresh === "completed_without_capacity_inputs" ?
      " · latest refresh had no capacity inputs" : "";
  return `${state}${observed ? ` · observed ${observed}` : ""}${refresh}`;
}
const BMS_LOW_TEMPERATURE_MESSAGE = "Battery low-temperature charging indication";
const BMS_FIRMWARE_PROFILES = {
  10033: {firmware: "V010033", activation: 5.0, release: 10.9},
  10012: {firmware: "V010012", activation: 5.0, release: 5.9},
};
function bmsFirmwareProfile(observation) {
  if (!observation) return null;
  const code = Number(observation.value);
  if (!Number.isInteger(code)) return null;
  const profile = BMS_FIRMWARE_PROFILES[code];
  return profile ? {...profile, code} : null;
}
function bmsLowTemperatureState(observation) {
  if (!observation) return {flagSet: null, message: null};
  const numeric = Number(observation.value);
  const words = Array.isArray(observation.raw_words) ? observation.raw_words : [];
  const flagSet = Boolean(
    (Number.isFinite(numeric) && ((numeric >>> 0) & 0x10000000)) ||
    (words.length && (Number(words[0]) & 0x1000)));
  return {
    flagSet,
    message: flagSet ? BMS_LOW_TEMPERATURE_MESSAGE : null,
  };
}
function bmsFirmwareDefaultText(profile) {
  if (!profile) return "BMS firmware profile unresolved; firmware-default thresholds unavailable";
  const thresholds = profile.thresholds || profile;
  const firmware = profile.firmware || thresholds.firmware || "BMS";
  const activation = profile.activation ?? thresholds.activation_threshold_c;
  const release = profile.release ?? thresholds.release_threshold_c;
  if (activation === undefined || release === undefined)
    return `${firmware} firmware profile: firmware-default thresholds unavailable`;
  return `${firmware} firmware defaults: activation ≤${activation} °C, ` +
    `release >${release} °C (defaults only; runtime configuration not read)`;
}
function fmtEquivalentPower(value, unit = "W") {
  if (value === null || value === undefined || !Number.isFinite(Number(value)))
    return null;
  const number = Number(value);
  return `${Math.abs(number) >= 100 ? number.toFixed(1) : number.toFixed(2)} ${unit}`;
}
function formatMetadataNumber(value, digits = 2) {
  const number = Number(value);
  if (!Number.isFinite(number)) return String(value);
  if (Number.isInteger(number)) return String(number);
  return String(Number(number.toFixed(digits)));
}
function formatIsoTimestampShort(value) {
  if (!value) return "";
  const text = String(value);
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|\+00:00)$/.exec(text);
  return match ? `${match[1]} ${match[2]} UTC` : text;
}
export function renderBatteryInfo(target, device) {
  if (!target) return;
  // Keep the disclosure elements themselves stable across live refreshes so
  // each section preserves its own open/closed state, focus and scroll anchor.
  const existingNotes = target.querySelector(":scope > details.battery-capacity-note");
  const existingDiagnostics = target.querySelector(":scope > details.battery-diagnostics");
  for (const child of [...target.children]) {
    if (child !== existingNotes && child !== existingDiagnostics) child.remove();
  }
  const values = device?.discovery?.values || {};
  const bmsStatus = device?.bms_status || null;
  const inferred = device?.battery_capacity_inferred;
  const rows = [];
  const add = (label, text, title) => rows.push([label, text, title]);
  const attempt = device?.discovery?.attempt;
  const attemptAt = attempt ? (attempt.completed_at || attempt.started_at) : null;
  add("Discovery refresh",
    attempt ? `${device.discovery.refresh_state}${attemptAt ? ` · ${formatIsoTimestampShort(attemptAt)}` : ""}` : "Not attempted",
    `Metadata discovery snapshot state; no browser request is made by this view${attemptAt ? ` · exact timestamp ${attemptAt}` : ""}`);
  add("Battery identification",
    values.bms_manufacturer ? String(values.bms_manufacturer.value).trim() : "Not acquired",
    values.bms_manufacturer ?
      `${provenance(values.bms_manufacturer)} · provisionally decoded module string; manufacturer semantics not established` :
      "No equipment module string acquired");
  const bmsProfile = bmsFirmwareProfile(values.bms_version);
  add("BMS version code",
    values.bms_version ?
      (bmsProfile ?
        `${bmsProfile.firmware} (code ${bmsProfile.code}, inferred mapping)` :
        `Code ${values.bms_version.value}`) : "Not acquired",
    values.bms_version ?
      `${provenance(values.bms_version)} · ${bmsProfile ?
        "inferred archive-version mapping, not official encoding; " +
          bmsFirmwareDefaultText(bmsProfile) :
        "version encoding unresolved"}` :
      "No BMS version acquired");
  add("Cell type",
    values.bms_cell_type ? "Unresolved" : "Not acquired",
    values.bms_cell_type ?
      `${provenance(values.bms_cell_type)} · original code ${values.bms_cell_type.value}; code table not established` :
      "No cell-type code acquired");
  if (values.bms_pack_layout) {
    const layout = packLayoutText(values.bms_pack_layout.value);
    add("Pack layout", layout.value, `${provenance(values.bms_pack_layout)} · ${layout.detail}`);
  } else add("Pack layout", "Not acquired", "No pack layout acquired");
  if (values.bms_alarms) {
    const bits = setBitList(values.bms_alarms.value);
    const lowTemp = bmsLowTemperatureState(values.bms_alarms);
    const bitText = bits.length ? `bit${bits.length === 1 ? "" : "s"} ${bits.join(", ")} set` : "no set bits";
    add("BMS status words",
      `${hexWord(values.bms_alarms.value, 8)} · ${bitText}` +
        (lowTemp.flagSet ? ` · ${lowTemp.message}` : ""),
      `${provenance(values.bms_alarms)} · word-0 bit 12 / combined bit 28 = ${BMS_LOW_TEMPERATURE_MESSAGE}; ` +
      `${bmsFirmwareDefaultText(bmsProfile)}; other bit meanings unresolved; ` +
      "a set bit is not a confirmed fault and zero is not alarm-free; not treated as harmless or as a control permission");
  } else add("BMS status words", "Not acquired", "No BMS status words acquired");
  if (bmsStatus) {
    const lowTemp = bmsStatus.low_temperature_charging || {};
    if (lowTemp.flag_set) {
      add("Low-temperature charging flag", BMS_LOW_TEMPERATURE_MESSAGE,
        `${bmsStatus.operator_message || BMS_LOW_TEMPERATURE_MESSAGE} · ` +
        `${bmsFirmwareDefaultText(bmsStatus.firmware)} · ` +
        "indication only; not a BMS charging permission and not classified harmless");
    }
    const limits = bmsStatus.dynamic_current_limits || {};
    if (limits.charge_limit_a !== null && limits.charge_limit_a !== undefined)
      add("Dynamic charge current limit", `${limits.charge_limit_a} A`,
        "Reported 0x0644 charge current limit; documented candidate, dynamic BMS authority unverified and not a charging permission");
    if (limits.discharge_limit_a !== null && limits.discharge_limit_a !== undefined)
      add("Dynamic discharge current limit", `${limits.discharge_limit_a} A`,
        "Reported 0x0645 discharge current limit; documented candidate, dynamic BMS authority unverified and not a permission");
    const power = bmsStatus.equivalent_power || {};
    for (const [key, label] of [["charge", "Equivalent charge power"],
                                ["discharge", "Equivalent discharge power"]]) {
      const candidate = power[key];
      if (!candidate) continue;
      const raw = fmtEquivalentPower(candidate.raw_product_w);
      const conservative = fmtEquivalentPower(candidate.conservative_power_limit_w);
      if (raw && conservative) {
        add(label,
          `${raw} = measured ${formatMetadataNumber(power.battery_voltage_v, 1)} V × ${formatMetadataNumber(candidate.current_limit_a, 2)} A · conservative 0.9 candidate ${conservative}`,
          "Derived display candidate using measured inverter battery voltage; not a BMS permission, manufacturer-validated limit or control-usable value");
      }
    }
    const configured = bmsStatus.configured_limits_context || {};
    const configuredCharge = configured.configured_charge_limit_a?.value_a;
    const configuredDischarge = configured.configured_discharge_limit_a?.value_a;
    if (configuredCharge !== undefined || configuredDischarge !== undefined) {
      add("Configured battery limits (context)",
        `${configuredCharge == null ? "—" : formatMetadataNumber(configuredCharge, 2)} A / ${configuredDischarge == null ? "—" : formatMetadataNumber(configuredDischarge, 2)} A`,
        "Inverter-held configured limits, distinct from dynamic current-limit readback and never substituted for BMS permission");
    }
    const temperature = bmsStatus.temperature || {};
    if (temperature.battery_temperature_c !== null && temperature.battery_temperature_c !== undefined) {
      const measuredTemperature = Number(temperature.battery_temperature_c);
      add("Battery temperature for flag context",
        `${Number.isFinite(measuredTemperature) ? measuredTemperature.toFixed(1) : temperature.battery_temperature_c} °C`,
        "Measured inverter battery temperature; firmware-default hysteresis thresholds are not the actual runtime configuration");
    }
  }
  if (values.bms_online_groups) {
    const groups = onlineGroups(values.bms_online_groups.value);
    add("Groups online", groups ? (groups.length ?
      `${groups.join(", ")} (${hexWord(values.bms_online_groups.value)})` :
      `None reported (${hexWord(values.bms_online_groups.value)})`) : "Unresolved",
      `${provenance(values.bms_online_groups)} · bitmap, one bit per battery group; not a module count`);
  }
  if (values.battery_configured_capacity_ah || values.battery_rated_voltage) {
    const ah = values.battery_configured_capacity_ah;
    const voltage = values.battery_rated_voltage;
    add("Configured battery capacity",
      `${ah ? `${formatMetadataNumber(ah.value, 2)} Ah` : "Ah not acquired"} · ${voltage ? `${formatMetadataNumber(voltage.value, 1)} V rated` : "rated voltage not acquired"} · unresolved`,
      `${provenance(ah)} · inverter-held configuration; energy interpretation unresolved and not used for nominal capacity`);
  }
  for (const [key, label, unit] of [
    ["battery_max_charge_current", "Maximum charge current", "A"],
    ["battery_max_discharge_current", "Maximum discharge current", "A"],
    ["battery_charging_voltage", "Charging voltage", "V"],
    ["battery_minimum_discharge_voltage", "Minimum discharge voltage", "V"],
    ["battery_eps_buffer", "Off-grid recovery buffer", "%"],
  ]) {
    const observation = values[key];
    if (!observation) continue;
    add(label, `${formatMetadataNumber(observation.value, 2)} ${unit}`,
      `${provenance(observation)} · inverter-held battery configuration, not a BMS dynamic limit`);
  }
  for (const [key, label] of [
    ["battery_charge_total_lifetime", "Lifetime charge"],
    ["battery_discharge_total_lifetime", "Lifetime discharge"],
  ]) {
    const observation = values[key];
    if (observation) add(label, `${formatMetadataNumber(observation.value, 2)} kWh`,
      `${provenance(observation)} · device energy counter, not sample-derived`);
  }
  add("Direction convention", "Charge positive",
    "SOFAR 2021 protocol 0x0605/0x0606: charge is positive, discharge negative; observationally consistent with stored SOC and lifetime counters, not independently meter-validated");
  add("Charge cycles", values.battery_cycle_count ?
    formatMetadataNumber(values.battery_cycle_count.value, 0) : "Not acquired",
    values.battery_cycle_count ? `${provenance(values.battery_cycle_count)} · interpretation provisional` :
      "No cycle count acquired");
  const pack = device?.battery_pack;
  if (pack && pack.served_pack) {
    const served = pack.served_pack;
    const identity = pack.state === "identified" ?
      `Group ${served.group_number} · pack ${served.pack_number} (${hexWord(served.raw)})` :
      pack.state === "changed" ?
        `Changed during read (${hexWord(served.before)} → ${hexWord(served.after)})` :
        pack.state === "values_unresolved" ?
          `Group ${served.group_number} · pack ${served.pack_number}; values unresolved` :
          `Unconfirmed (${hexWord(served.raw)})`;
    add("Served battery pack", identity,
      `${pack.note} · consistency ${pack.consistency} · snapshot ${pack.snapshot_id} · ${pack.snapshot_completed_at}`);
    const prefix = pack.state === "identified" ? "Pack" : "Unidentified pack";
    for (const [key, label, unit] of [
      ["bms_pack_remaining_ah", "remaining charge", "Ah"],
      ["bms_pack_full_ah", "full-charge capacity", "Ah"],
      ["bms_pack_cycles", "cycles", "cycles"],
    ]) {
      const observation = pack.values?.[key];
      if (observation) add(`${prefix} ${label}`, `${formatMetadataNumber(observation.value, 2)} ${unit}`,
        `${observation.observed_at} · ${hexWord(observation.register)} · ${observation.snapshot_id}`);
    }
  }
  add("Total SOC", values.battery_capacity_total ?
    `${formatMetadataNumber(values.battery_capacity_total.value, 2)} %` : "Not acquired", provenance(values.battery_capacity_total));
  add("Total SOH", values.battery_soh_total ?
    `${formatMetadataNumber(values.battery_soh_total.value, 2)} %` : "Not acquired", provenance(values.battery_soh_total));
  if (values.battery_string_count)
    add("Battery strings reported", formatMetadataNumber(values.battery_string_count.value, 0),
        provenance(values.battery_string_count));
  if (inferred) {
    const observed = inferred.snapshot_completed_at || inferred.observed_at;
    const freshnessText = capacityFreshness(inferred);
    const freshnessDisplay = observed ?
      freshnessText.replace(String(observed), formatIsoTimestampShort(observed)) : freshnessText;
    add("Capacity status", freshnessDisplay,
      `Derived metadata freshness from the discovery snapshot; stale or last-known values are not presented as current${observed ? ` · exact observed timestamp ${observed}` : ""}`);
    add("Capacity basis", "Module profile × pack layout",
      `${inferred.derivation} · ${inferred.limitations} · ${inferred.sources}`);
  }
  add("Capacity · local reference",
    device?.battery_capacity_kwh != null ? `${formatMetadataNumber(device.battery_capacity_kwh, 2)} kWh` : "Not configured",
    device?.battery_capacity_kwh != null ?
      "Locally configured reference, not measured and not an acquired register" :
      "No local reference configured");
  const rowsFragment = document.createDocumentFragment();
  for (const [label, text, title] of rows) {
    const row = document.createElement("div");
    if (label.length > 28 || String(text).length > 44) row.classList.add("wide");
    const name = document.createElement("span");
    name.textContent = label;
    const value = document.createElement("strong");
    value.textContent = text;
    if (title) value.title = title;
    row.append(name, value);
    rowsFragment.append(row);
  }
  let notes = existingNotes;
  if (!notes) {
    notes = document.createElement("details");
    notes.className = "battery-capacity-note";
  }
  let notesSummary = notes.querySelector(":scope > summary");
  if (!notesSummary) {
    notesSummary = document.createElement("summary");
    notes.prepend(notesSummary);
  }
  notesSummary.textContent = "Capacity & validation notes";
  let note = notes.querySelector(":scope > p");
  if (!note) {
    note = document.createElement("p");
    notes.append(note);
  }
  note.className = "muted";
  note.textContent = (inferred ?
    "Calculated nominal energy = equipment-reported module type and pack layout × the manufacturer's per-module nominal energy. It is a documented candidate, not an acquired capacity register and not usable energy. " :
    "Nominal and usable energy are not established from a validated device register. ") +
    "Dynamically displayed BMS values are equipment-reported candidates, not independently validated.";
  for (const child of [...notes.children])
    if (child !== notesSummary && child !== note) child.remove();
  let diagnostics = existingDiagnostics;
  if (!diagnostics) {
    diagnostics = document.createElement("details");
    diagnostics.className = "battery-diagnostics";
  }
  let summary = diagnostics.querySelector(":scope > summary");
  if (!summary) {
    summary = document.createElement("summary");
    diagnostics.prepend(summary);
  }
  summary.textContent = "Register diagnostics";
  for (const child of [...diagnostics.children])
    if (child !== summary) child.remove();
  const keys = Object.keys(values).filter(key => /^(bms_|battery_)/.test(key));
  if (!keys.length) {
    const line = document.createElement("div");
    line.textContent = "No equipment metadata acquired.";
    diagnostics.append(line);
  }
  for (const key of keys) {
    const observation = values[key];
    const line = document.createElement("div");
    line.textContent = `${key} · ${hexWord(observation.register)} · ${observation.observed_at} · ` +
      `${observation.catalogue_id}@${observation.catalogue_version} · ${observation.decoder_version} · ` +
      `words ${JSON.stringify(observation.raw_words)} · ${observation.validation_status}`;
    diagnostics.append(line);
  }
  if (notes.parentNode !== target) target.append(notes);
  if (diagnostics.parentNode !== target) target.append(diagnostics);
  if (notes.nextElementSibling !== diagnostics) target.append(notes, diagnostics);
  target.insertBefore(rowsFragment, notes);
}
let acBuilt = false;
const acCells = [];
const dcMeterCells = [];
const acKeyCells = [];
const acMatrixState = new Map();
const acUnavailableExpanded = {};
function applyAcUnavailableState(location) {
  const state = acMatrixState.get(location);
  if (!state) return;
  const visible = acUnavailableExpanded[location] !== false;
  const count = Number(state.article.dataset.unavailableCount || 0);
  state.article.dataset.showUnavailable = String(visible);
  if (state.toggle) {
    state.toggle.hidden = count === 0;
    state.toggle.setAttribute("aria-expanded", String(visible));
    state.toggle.textContent = visible ?
      `Hide unavailable rows (${count})` : `Show unavailable rows (${count})`;
    state.toggle.title = visible ?
      "Hide all-unavailable rows (Reactive power / Reported S when unavailable)" :
      "Show dimmed all-unavailable rows";
  }
}
function updateAcUnavailableRows() {
  for (const [location, state] of acMatrixState) {
    let count = 0;
    for (const row of state.rows) {
      const items = row.items || [];
      const allUnavailable = items.length > 0 && items.every(item =>
        item.cell.dataset.valueAvailable !== "true");
      row.tr.dataset.allUnavailable = allUnavailable ? "true" : "false";
      if (allUnavailable) count += 1;
    }
    state.article.dataset.unavailableCount = String(count);
    applyAcUnavailableState(location);
  }
}
function appendAlternateToMain(item) {
  const alternate = item.alternateItem;
  if (!alternate) return;
  const strong = item.cell.querySelector("strong");
  const alternateStrong = alternate.cell.querySelector("strong");
  const alternateUnit = alternate.cell.querySelector(".unit")?.textContent || "";
  const alternateIndicator = alternate.cell.querySelector(
    ".measurement-indicator")?.textContent || "";
  if (!strong || !alternateStrong) return;
  const alternateText = alternateStrong.textContent === "—" ?
    "unavailable" :
    `${alternateStrong.textContent}${alternateUnit ? ` ${alternateUnit}` : ""}` +
      `${alternateIndicator}`;
  const note = `${item.alternateLabel || "Secondary"}: ${alternateText}`;
  item.cell.dataset.alternate = note;
  strong.dataset.alternate = note;
  if (!strong.title.includes(note)) strong.title = `${strong.title}; ${note}`;
  const label = item.labelEl;
  if (label && !label.title.includes(item.alternateLabel || "Secondary"))
    label.title = `${label.title ? `${label.title} · ` : ""}${item.alternateLabel || "Secondary"} shown in details and value tooltip`;
}
function buildAcWorkspace() {
  const keys = document.getElementById("ac-keys");
  keys.replaceChildren();
  acKeyCells.length = 0;
  for (const [channel, label] of AC_KEYS) {
    const key = document.createElement("div");
    key.className = "ac-key";
    key.dataset.channel = channel;
    const name = document.createElement("span");
    name.className = "label";
    name.textContent = label;
    name.title = channel === "ac_frequency" ?
      "Reported system frequency" :
      "Independently reported total; not a phase sum";
    const strong = document.createElement("strong");
    strong.textContent = "—";
    const unit = document.createElement("span");
    unit.className = "unit";
    const indicator = document.createElement("span");
    indicator.className = "measurement-indicator is-empty";
    indicator.setAttribute("aria-hidden", "true");
    key.append(name, strong, unit, indicator);
    keys.append(key);
    acKeyCells.push(key);
  }
  const host = document.getElementById("ac-matrices");
  host.replaceChildren();
  acCells.length = 0;
  acMatrixState.clear();
  for (const spec of AC_MATRICES) {
    const article = document.createElement("article");
    article.className = "ac-matrix";
    article.dataset.location = spec.location;
    article.dataset.showUnavailable = "false";
    article.dataset.unavailableCount = "0";
    const header = document.createElement("header");
    const title = document.createElement("h2");
    title.textContent = spec.title;
    const unavailableToggle = document.createElement("button");
    unavailableToggle.type = "button";
    unavailableToggle.className = "ac-toggle ac-unavailable-toggle";
    unavailableToggle.hidden = true;
    unavailableToggle.setAttribute("aria-expanded", "true");
    unavailableToggle.textContent = "Hide unavailable rows (0)";
    unavailableToggle.addEventListener("click", () => {
      acUnavailableExpanded[spec.location] = acUnavailableExpanded[spec.location] === false;
      applyAcUnavailableState(spec.location);
    });
    header.append(title, unavailableToggle);
    const table = document.createElement("table");
    table.className = "ac-table";
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    const corner = document.createElement("th");
    corner.scope = "col";
    corner.textContent = "Measurement";
    headRow.append(corner);
    for (const phase of AC_PHASES) {
      const th = document.createElement("th");
      th.scope = "col";
      th.dataset.phase = phase;
      th.textContent = phase === "total" ? "Total" : phase.toUpperCase();
      headRow.append(th);
    }
    thead.append(headRow);
    const tbody = document.createElement("tbody");
    const matrixRows = [];
    let alternateRow = null;
    for (const row of spec.rows) {
      const tr = document.createElement("tr");
      if (row.calc) tr.classList.add("calc");
      const label = document.createElement("th");
      label.scope = "row";
      label.textContent = row.label;
      label.title = row.title || row.label;
      tr.append(label);
      const rowItems = [];
      const mainItemsByPhase = new Map();
      for (const phase of AC_PHASES) {
        const cell = document.createElement("td");
        cell.dataset.phase = phase;
        const channel = row.channel(phase);
        const strong = document.createElement("strong");
        strong.textContent = "—";
        const unit = document.createElement("span");
        unit.className = "unit";
        const indicator = document.createElement("span");
        indicator.className = "measurement-indicator is-empty";
        indicator.setAttribute("aria-hidden", "true");
        cell.append(strong, unit, indicator);
        if (channel) {
          cell.dataset.channel = channel;
          const group = phase === "total" ? (row.totalGroup || row.group) : row.group;
          const meterConfig = row.meter ? AC_METER_GROUPS[group] : null;
          const hasMeter = Boolean(meterConfig &&
            (phase !== "total" || row.totalMeter));
          cell.dataset.quantity = quantityOf(channel,
            row.meter ? AC_METER_GROUPS[row.group]?.unit : "");
          if (hasMeter) {
            cell.dataset.meter = row.meter;
            const meter = document.createElement("span");
            meter.className = "cell-meter";
            meter.setAttribute("aria-hidden", "true");
            for (const part of ["meter-track", "meter-trail pos", "meter-trail neg",
                                "meter-level pos", "meter-level neg",
                                "meter-peak pos", "meter-peak neg", "meter-instant"]) {
              const span = document.createElement("span");
              span.className = part;
              meter.append(span);
            }
            cell.append(meter);
          }
          const item = {cell, channel, phase,
                        diagnosticChannel: row.diagnosticChannel ?
                          row.diagnosticChannel(phase) : null,
                        meter: hasMeter,
                        group,
                        config: hasMeter ? meterConfig : null,
                        labelEl: label,
                        alternateLabel: row.alternateLabel || "",
                        row: `${spec.location}:${row.label}`};
          acCells.push(item);
          rowItems.push(item);
          mainItemsByPhase.set(phase, item);
        } else {
          cell.dataset.unavailable = "not_applicable";
          strong.title = "Not available for this measurement point";
        }
        tr.append(cell);
      }
      tbody.append(tr);
      matrixRows.push({tr, label, items: rowItems});
      if (row.alternate) {
        if (!alternateRow) {
          alternateRow = document.createElement("tr");
          alternateRow.className = "ac-alternate-row";
          const container = document.createElement("td");
          container.colSpan = AC_PHASES.length + 1;
          const details = document.createElement("details");
          details.className = "ac-alternate-details";
          const summary = document.createElement("summary");
          summary.textContent = `${row.alternateLabel || "Secondary"} — secondary row (also in tooltip)`;
          const altTable = document.createElement("table");
          altTable.className = "ac-alternate-table";
          const altBody = document.createElement("tbody");
          const altRow = document.createElement("tr");
          for (const phase of AC_PHASES) {
            const channel = row.alternate(phase);
            if (!channel) continue;
            const altCell = document.createElement("td");
            altCell.dataset.phase = phase;
            altCell.dataset.channel = channel;
            altCell.dataset.secondary = "true";
            const phaseLabel = document.createElement("span");
            phaseLabel.className = "ac-alternate-phase";
            phaseLabel.textContent = phase === "total" ? "Total" : phase.toUpperCase();
            const strong = document.createElement("strong");
            strong.textContent = "—";
            const unit = document.createElement("span");
            unit.className = "unit";
            const indicator = document.createElement("span");
            indicator.className = "measurement-indicator is-empty";
            indicator.setAttribute("aria-hidden", "true");
            altCell.append(phaseLabel, strong, unit, indicator);
            const altItem = {
              cell: altCell, channel, phase,
              diagnosticChannel: row.alternateDiagnostic ?
                row.alternateDiagnostic(phase) : null,
              meter: false, group: phase, config: null, labelEl: null,
              secondary: true,
              row: `${spec.location}:${row.alternateLabel || "secondary"}`,
            };
            acCells.push(altItem);
            const mainItem = mainItemsByPhase.get(phase);
            if (mainItem) mainItem.alternateItem = altItem;
            altRow.append(altCell);
          }
          altBody.append(altRow);
          altTable.append(altBody);
          details.append(summary, altTable);
          container.append(details);
          alternateRow.append(container);
        }
      }
    }
    if (alternateRow) tbody.append(alternateRow);
    table.append(thead, tbody);
    article.append(header, table);
    host.append(article);
    attachPanel(article, `ac-${spec.location}`, {header});
    acMatrixState.set(spec.location, {
      article, toggle: unavailableToggle, rows: matrixRows,
    });
  }
  acBuilt = true;
}
// Graphical indicators supplement the exact numbers. Bars are scaled per row
// across L1-L3 only, so phases are comparable; the reported total never sets
// the scale. Signed rows grow from the cell centre, unsigned from the left.
// A missing/unsupported value draws no bar; a measured zero draws a tick.
function meterParts(meter) {
  const part = selector => meter.querySelector(selector);
  return {
    track: part(".meter-track"),
    levelPos: part(".meter-level.pos"), levelNeg: part(".meter-level.neg"),
    trailPos: part(".meter-trail.pos"), trailNeg: part(".meter-trail.neg"),
    peakPos: part(".meter-peak.pos"), peakNeg: part(".meter-peak.neg"),
    instant: part(".meter-instant"),
  };
}
function setMeasure(part, property, value) {
  if (!part) return;
  const key = `_sofar${property}`;
  if (part[key] === value) return;
  part[key] = value;
  part.style[property] = value;
}
function setScale(part, percent, base) {
  if (!part) return;
  const value = `scaleX(${Math.max(0, Math.min(1, percent / base)).toFixed(4)})`;
  const key = "_sofarScale";
  if (part[key] === value) return;
  part[key] = value;
  part.style.transform = value;
}
function applyMeter(item, view) {
  const cell = item.cell;
  const meter = item.meterElement || (item.meterElement = cell.querySelector(".cell-meter"));
  if (!meter) return;
  if (!item.parts) item.parts = meterParts(meter);
  const parts = item.parts;
  if (!view || !view.valid) {
    if (!meter.hidden) meter.hidden = true;
    if (cell.dataset.meterState !== "na") cell.dataset.meterState = "na";
    if ("overRange" in cell.dataset) delete cell.dataset.overRange;
    return;
  }
  if (meter.hidden) meter.hidden = false;
  const state = view.value === 0 ? "zero" : "set";
  if (cell.dataset.meterState !== state) cell.dataset.meterState = state;
  if (cell.dataset.quantity === "active") {
    const direction = activePowerDirection(cell.dataset.channel || item.channel, view.value);
    cell.dataset.sign = direction.arithmeticSign || "";
    cell.dataset.direction = direction.state;
    cell.dataset.directionUnvalidated = direction.unvalidated ? "true" : "false";
  }
  const base = item.config.signed ? 50 : 100;
  setScale(parts.levelPos, view.pctPos, base);
  setScale(parts.levelNeg, view.pctNeg, base);
  setScale(parts.trailPos, view.trailPctPos, base);
  setScale(parts.trailNeg, view.trailPctNeg, base);
  if (item.config.signed) {
    setMeasure(parts.peakPos, "left", `${(50 + view.peakPctPos).toFixed(2)}%`);
    setMeasure(parts.peakNeg, "left", `${(50 - view.peakPctNeg).toFixed(2)}%`);
  } else {
    setMeasure(parts.peakPos, "left", `${view.peakPctPos.toFixed(2)}%`);
  }
  // Keep the peak-hold marker only while it has non-zero geometry; once it
  // decays to zero the neutral measured-zero tick is the only marker.
  if (parts.peakPos)
    setMeasure(parts.peakPos, "opacity", view.peakPctPos > 0 ? "0.6" : "0");
  if (parts.peakNeg)
    setMeasure(parts.peakNeg, "opacity", view.peakPctNeg > 0 ? "0.6" : "0");
  if (parts.instant) {
    const left = item.config.signed ?
      (view.value < 0 ? `calc(50% - ${view.instPct.toFixed(2)}%)` :
        `calc(50% + ${view.instPct.toFixed(2)}%)`) :
      `${view.instPct.toFixed(2)}%`;
    setMeasure(parts.instant, "left", left);
  }
  const over = view.overRange ? "true" : "false";
  if (cell.dataset.overRange !== over) cell.dataset.overRange = over;
  const strong = item.strong || (item.strong = cell.querySelector("strong"));
  const unit = normalizeUnit(item.config.unit);
  if (view.scale != null) {
    const scaleText = item.config.pf ? view.scale.toFixed(2) :
      formatValue(view.scale, item.channel, unit).replace(/^[+-]/, "");
    const marker = "; graphical bar scale ";
    if (item.scaleText !== scaleText) item.scaleText = scaleText;
    const base = cell._titleBase ?? strong.title.split(marker)[0];
    const scaleLabel = `${
      item.config.signed ? "±" : "0–"}${scaleText}${unit ? ` ${unit}` : ""}`;
    const desired = `${base}${marker}${scaleLabel}`;
    if (strong.title !== desired) strong.title = desired;
    if (item.labelEl) item.labelEl.dataset.meterScale = scaleLabel;
  }
}
function applyAcViews(views) {
  const deviceId = acPersistence.deviceId;
  if (deviceId == null) return;
  for (const item of [...acCells, ...dcMeterCells]) {
    if (!item.meter) continue;
    applyMeter(item, views.get(acPersistence.key(deviceId, item.group, item.phase)));
  }
}
let acPaused = false;
let acSuppressed = false;
export function setAcBarsPaused(paused) {
  acPaused = Boolean(paused);
  if (acPaused) {
    if (acAnimationFrame !== null) {
      cancelAnimationFrame(acAnimationFrame);
      acAnimationFrame = null;
    }
    const now = performance.now();
    acPersistence.settle(now);
    applyAcViews(acPersistence.views());
    return;
  }
  scheduleAcAnimation();
}
// Focus mode hides the measurement workspace without pausing acquisition.
// Suppress hidden bar animation independently from acquisition pause state.
export function setAcWorkspaceSuppressed(suppressed) {
  const next = Boolean(suppressed);
  if (next === acSuppressed) return;
  acSuppressed = next;
  if (acSuppressed) {
    if (acAnimationFrame !== null) {
      cancelAnimationFrame(acAnimationFrame);
      acAnimationFrame = null;
    }
    return;
  }
  scheduleAcAnimation();
}
function scheduleAcAnimation() {
  if (acPaused || acSuppressed || acAnimationFrame !== null ||
      document.visibilityState === "hidden" || !acVisible) return;
  acAnimationFrame = requestAnimationFrame(stepAcAnimation);
}
const AC_FRAME_MS = 1000 / 15;
let lastAcFrame = 0;
function stepAcAnimation(timestamp) {
  acAnimationFrame = null;
  if (timestamp - lastAcFrame < AC_FRAME_MS - 1) {
    scheduleAcAnimation();
    return;
  }
  lastAcFrame = timestamp;
  const views = acPersistence.step(timestamp);
  applyAcViews(views);
  if (!acPersistence.settled(timestamp)) scheduleAcAnimation();
}
let acVisibilityBound = false;
let acVisible = true;
let acObserver = null;
function bindAcVisibility() {
  if (acVisibilityBound) return;
  acVisibilityBound = true;
  if ("IntersectionObserver" in window && !acObserver) {
    acObserver = new IntersectionObserver(entries => {
      acVisible = entries.some(entry => entry.isIntersecting);
      if (!acVisible || acSuppressed) {
        if (acAnimationFrame !== null) {
          cancelAnimationFrame(acAnimationFrame);
          acAnimationFrame = null;
        }
      } else {
        scheduleAcAnimation();
      }
    }, {threshold: 0});
    acObserver.observe(document.querySelector(".ac-section"));
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (acAnimationFrame !== null) {
        cancelAnimationFrame(acAnimationFrame);
        acAnimationFrame = null;
      }
      return;
    }
    const now = performance.now();
    acPersistence.settle(now);
    applyAcViews(acPersistence.views());
    if (!acPaused && !acSuppressed) scheduleAcAnimation();
  });
}
function renderAcWorkspace(snapshot, map, deviceId, stale = false) {
  if (!acBuilt || !document.getElementById("ac-matrices")?.childElementCount)
    buildAcWorkspace();
  bindAcVisibility();
  const section = document.querySelector(".ac-section");
  const badge = document.getElementById("ac-stale");
  if (!snapshot) {
    acPersistence.reset();
    for (const item of acCells) {
      setValue(item.cell, null, item.channel);
      item.cell.dataset.stale = "false";
      if (item.meter) applyMeter(item, null);
    }
    for (const key of acKeyCells)
      setValue(key, null, key.dataset.channel);
    section.dataset.stale = "false";
    if (badge) badge.hidden = true;
    updateAcUnavailableRows();
    return;
  }
  const entries = [];
  for (const item of acCells) {
    let measurement = map.get(item.channel);
    if (!measurement && item.channel?.startsWith("pcc_voltage_estimated_")) {
      const phase = item.channel.split("_").pop();
      measurement = map.get(`pcc_voltage_${phase}`) || null;
    }
    if (!measurement && snapshot?.derived?.[item.channel]) {
      const calculation = snapshot.derived[item.channel];
      measurement = {...calculation,
        calculated: calculation.calculated !== false,
        semantic_status: calculation.semantic_status ||
          (calculation.calculated === false ? "estimated" : "calculated"),
        sign_status: calculation.sign_status || calculation.sign ||
          "assumed co-location"};
    }
    if ((!measurement || measurement.capability_status === "unsupported") &&
        item.diagnosticChannel && snapshot?.derived?.[item.diagnosticChannel]) {
      const calculation = snapshot.derived[item.diagnosticChannel];
      measurement = {...calculation,
        calculated: calculation.calculated !== false,
        semantic_status: calculation.semantic_status || "calculated",
        sign_status: "diagnostic_mask_unsupported",
        diagnostic_only: true};
    }
    setValue(item.cell, measurement, item.channel, {stale});
    if (item.meter) {
      const raw = item.cell.dataset.numeric;
      const value = raw === "" ? null : Number(raw);
      entries.push({
        group: item.group, phase: item.phase, value,
        unit: measurement?.unit || item.config.unit,
        signed: item.config.signed, minScale: item.config.min,
        pf: Boolean(item.config.pf),
      });
    }
  }
  for (const item of acCells)
    if (item.alternateItem) appendAlternateToMain(item);
  updateAcUnavailableRows();
  for (const key of acKeyCells)
    setValue(key, map.get(key.dataset.channel), key.dataset.channel, {stale});
  const now = performance.now();
  if (stale) {
    acPersistence.markStale(now);
    if (acAnimationFrame !== null) {
      cancelAnimationFrame(acAnimationFrame);
      acAnimationFrame = null;
    }
    section.dataset.stale = "true";
    if (badge) badge.hidden = false;
    applyAcViews(acPersistence.views());
    return;
  }
  section.dataset.stale = "false";
  if (badge) badge.hidden = true;
  acPersistence.markValid(now);
  const views = acPersistence.update(deviceId, entries, now);
  applyAcViews(views);
  scheduleAcAnimation();
}
function renderDcMeters(deviceId, stale = false) {
  if (!dcMeterCells.length) return;
  if (stale) {
    acPersistence.markStale(performance.now());
    applyAcViews(acPersistence.views());
    return;
  }
  acPersistence.markValid(performance.now());
  const entries = [];
  for (const item of dcMeterCells) {
    const raw = item.cell.dataset.numeric;
    const value = raw === "" ? null : Number(raw);
    entries.push({
      group: item.group, phase: item.phase, value,
      unit: item.config.unit, signed: item.config.signed,
      minScale: item.config.min, pf: false,
    });
  }
  const now = performance.now();
  const views = acPersistence.update(deviceId, entries, now);
  applyAcViews(views);
  scheduleAcAnimation();
}


// Battery Energy Balance panel: read-only projection of existing snapshots and
// RAM-first summaries. No additional Modbus requests; residuals are apparent
// differences only, never labelled conversion loss, efficiency or excess energy.
const ENERGY_BALANCE_ROWS = Object.freeze([
  {section: "power", key: "inverter_reported_battery_power_w", label: "Inverter reported battery power"},
  {section: "power", key: "inverter_calculated_battery_vi_w", label: "Inverter calculated battery V×I"},
  {section: "power", key: "pcu_1_low_side_power_w", label: "PCU 1 low-side power"},
  {section: "power", key: "pcu_1_calculated_lv_vi_w", label: "PCU 1 calculated low-side V×I"},
  {section: "power", key: "pcu_2_low_side_power_w", label: "PCU 2 low-side power"},
  {section: "power", key: "pcu_2_calculated_lv_vi_w", label: "PCU 2 calculated low-side V×I"},
  {section: "power", key: "combined_pcu_low_side_power_w", label: "Combined PCU low-side power"},
  {section: "power", key: "combined_calculated_lv_vi_w", label: "Combined calculated low-side V×I"},
  {section: "power", key: "apparent_power_residual_w", label: "Apparent power residual", derived: true,
   title: "Inverter reported battery power − combined PCU low-side power; apparent residual only, not confirmed conversion loss, efficiency or excess energy"},
  {section: "energy", key: "integrated_inverter_battery_net_wh", label: "Integrated inverter battery energy"},
  {section: "energy", key: "integrated_pcu_1_lv_net_wh", label: "Integrated PCU 1 energy"},
  {section: "energy", key: "integrated_pcu_2_lv_net_wh", label: "Integrated PCU 2 energy"},
  {section: "energy", key: "combined_pcu_lv_net_wh", label: "Combined PCU energy"},
  {section: "energy", key: "apparent_energy_residual_wh", label: "Apparent energy residual", derived: true,
   title: "Aligned inverter battery net energy − aligned combined PCU low-side net energy over common buckets; apparent residual only, not confirmed conversion loss, efficiency or excess energy"},
  {section: "energy", key: "soc_change_pp", label: "SOC change over selected period"},
]);
let energyBalanceBuilt = false;
let energyBalanceLifecycleBound = false;
const ENERGY_BALANCE_REFRESH_MS = 10000;
const ENERGY_BALANCE_STALE_REFRESH_MS = 30000;
const energyBalanceState = {
  host: null, rows: {}, meta: null, windowSelect: null, deviceId: null,
  windowS: 3600, fetchedAt: 0, seq: 0, snapshotKey: null, cachedKey: null,
  cachedPayload: null, inFlight: false, controller: null, stale: false,
};
function buildEnergyBalance(host) {
  host.replaceChildren();
  const controls = document.createElement("div");
  controls.className = "energy-balance-controls";
  const label = document.createElement("label");
  label.className = "energy-balance-window";
  const text = document.createElement("span");
  text.textContent = "Observation window";
  const select = document.createElement("select");
  select.dataset.energyWindow = "";
  select.setAttribute("aria-label", "Battery energy balance observation window");
  for (const [value, title] of [[900, "15 minutes"], [3600, "1 hour"],
                                [21600, "6 hours"], [86400, "24 hours"]]) {
    const option = document.createElement("option");
    option.value = String(value);
    option.textContent = title;
    if (value === 3600) option.selected = true;
    select.append(option);
  }
  select.addEventListener("change", () => {
    energyBalanceState.windowS = Math.max(60, Number(select.value) || 3600);
    energyBalanceState.fetchedAt = 0;
    energyBalanceState.cachedKey = null;
    energyBalanceState.cachedPayload = null;
    requestEnergyBalance(true, {snapshotKey: energyBalanceState.snapshotKey});
  });
  label.append(text, select);
  const meta = document.createElement("span");
  meta.className = "energy-balance-meta";
  meta.dataset.energyBalanceMeta = "";
  meta.textContent = "Loading battery energy balance…";
  controls.append(label, meta);
  const rows = {};
  const tables = {};
  for (const [section, heading] of [["power", "Power comparison"],
                                   ["energy", "Aligned energy & SOC"]] ) {
    const table = document.createElement("table");
    table.className = "energy-balance-table";
    table.dataset.energyBalanceSection = section;
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    for (const title of ["Quantity", "Value"]) {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = title;
      headRow.append(th);
    }
    thead.append(headRow);
    const tbody = document.createElement("tbody");
    tbody.dataset.energyBalanceRows = section;
    table.append(thead, tbody);
    tables[section] = table;
  }
  for (const spec of ENERGY_BALANCE_ROWS) {
    const tr = document.createElement("tr");
    tr.dataset.energyBalanceKey = spec.key;
    if (spec.derived) tr.classList.add("derived");
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = spec.label;
    if (spec.title) th.title = spec.title;
    const td = document.createElement("td");
    const strong = document.createElement("strong");
    strong.textContent = "—";
    const unit = document.createElement("span");
    unit.className = "unit";
    const indicator = document.createElement("sup");
    indicator.className = "measurement-indicator is-empty";
    indicator.setAttribute("aria-hidden", "true");
    td.append(strong, unit, indicator);
    tr.append(th, td);
    tables[spec.section].querySelector("tbody").append(tr);
    rows[spec.key] = {row: tr, cell: td, strong, unit, indicator, spec};
  }
  const note = document.createElement("details");
  note.className = "energy-balance-note";
  note.open = false;
  const noteSummary = document.createElement("summary");
  noteSummary.textContent = "Apparent residuals only — not confirmed conversion losses, efficiency or excess energy · no additional Modbus requests.";
  const noteBody = document.createElement("p");
  noteBody.textContent = "Combined values are shown only when timestamps, freshness, coverage and module identity align. Residuals are apparent differences — not confirmed conversion losses, efficiency or excess energy. Uses existing snapshots and RAM-first summaries; no additional Modbus requests.";
  note.append(noteSummary, noteBody);
  host.append(controls, tables.power, tables.energy, note);
  host.dataset.empty = "false";
  Object.assign(energyBalanceState, {host, rows, meta, windowSelect: select});
  energyBalanceBuilt = true;
}
function renderEnergyBalanceUnavailable(message) {
  const {rows, meta, host} = energyBalanceState;
  if (host) host.dataset.empty = "true";
  if (meta) {
    meta.textContent = `Battery Energy Balance — no aligned data available · ${message}`;
    meta.title = "Existing live battery/PCU panels remain displayed; no additional device request was made";
  }
  for (const entry of Object.values(rows || {})) {
    entry.strong.textContent = "—";
    entry.unit.textContent = "";
    entry.unit.title = "";
    entry.cell.dataset.valueAvailable = "false";
    entry.cell.dataset.available = "false";
    entry.cell.dataset.reason = message;
    entry.strong.title = `Unavailable · ${message}`;
    const info = {symbols: "", description: "", origin: "unavailable"};
    applyMeasurementIndicator(entry.cell, null,
      {indicator: entry.indicator, info, prefix: message});
  }
}
function renderEnergyBalance(payload) {
  const {rows, meta, host} = energyBalanceState;
  if (!rows) return;
  const window = payload?.window || {};
  const source = payload?.source || {};
  const sections = {power: payload?.instantaneous || {}, energy: payload?.energy || {}};
  const resolution = window.resolution ? ` · ${window.resolution}` : "";
  const windowText = window.start && window.end ?
    `${window.start} → ${window.end}${resolution}` : "Selected window unavailable";
  const sourceNote = source.snapshot_error || source.history_error ?
    ` · partial source gap: ${source.snapshot_error || source.history_error}` : "";
  let anyAvailable = false;
  for (const [key, entry] of Object.entries(rows)) {
    const spec = entry.spec;
    const valueRow = sections[spec.section]?.[key] || {};
    if (valueRow.available === true && valueRow.value != null &&
        Number.isFinite(Number(valueRow.value))) anyAvailable = true;
  }
  if (host) host.dataset.empty = anyAvailable ? "false" : "true";
  if (meta) {
    meta.textContent = anyAvailable ?
      `Window ${windowText}${sourceNote}` :
      `Battery Energy Balance — no aligned data available in window ${windowText}${sourceNote}`;
    meta.title = "Common observation window; integrated energy uses aligned same-bucket RAM-first summary deltas, never cumulative counters from different periods.";
  }
  for (const [key, entry] of Object.entries(rows)) {
    const spec = entry.spec;
    const valueRow = sections[spec.section]?.[key] || {};
    const available = valueRow.available === true && valueRow.value != null &&
      Number.isFinite(Number(valueRow.value));
    const unit = valueRow.unit || (spec.section === "power" ? "W" :
      key === "soc_change_pp" ? "pp" : "Wh");
    if (!available) {
      entry.strong.textContent = "—";
      entry.unit.textContent = "";
      entry.unit.title = "";
      entry.cell.dataset.valueAvailable = "false";
      entry.cell.dataset.available = "false";
      entry.cell.dataset.reason = valueRow.reason || "unavailable";
      entry.row.dataset.title = `${spec.label} unavailable: ${valueRow.reason || "unavailable"}`;
      entry.strong.title = `Unavailable · ${valueRow.reason || "unavailable"}`;
      const info = {symbols: "", description: "", origin: "unavailable"};
      applyMeasurementIndicator(entry.cell, null,
        {indicator: entry.indicator, info, prefix: spec.label});
      continue;
    }
    const number = Number(valueRow.value);
    const digits = spec.section === "energy" || key.includes("_vi_") ? 2 : 1;
    const prefix = key === "soc_change_pp" && number > 0 ? "+" : "";
    const text = `${prefix}${number.toFixed(digits)}`;
    entry.strong.textContent = text;
    entry.unit.textContent = normalizeUnit(unit);
    entry.unit.title = entry.unit.textContent === "pp" ? "Percentage points" : "";
    entry.cell.dataset.valueAvailable = "true";
    entry.cell.dataset.available = "true";
    entry.cell.dataset.reason = "";
    entry.cell.dataset.value = String(number);
    entry.cell.dataset.unit = unit;
    const calculation = {
      name: key, channel: key, value: number, unit,
      calculated: true, semantic_status: "calculated",
      formula: valueRow.formula || null,
      response_received_at: valueRow.timestamp || null,
      timestamp: valueRow.timestamp || null,
      coverage_fraction: valueRow.coverage_fraction,
      freshness: valueRow.freshness,
      interpretation: valueRow.interpretation,
    };
    const info = measurementIndicator(calculation, {valueText: text});
    applyMeasurementIndicator(entry.cell, calculation,
      {indicator: entry.indicator, info, prefix: spec.label});
    const titleParts = [spec.title, valueRow.formula,
      valueRow.interpretation,
      valueRow.timestamp ? `timestamp ${valueRow.timestamp}` : null,
      valueRow.coverage_fraction != null ?
        `coverage ${(Number(valueRow.coverage_fraction) * 100).toFixed(1)}%` : null,
      valueRow.gap_count ? `${valueRow.gap_count} gap(s)` : null,
      valueRow.freshness ? `freshness ${valueRow.freshness}` : null,
      info.description];
    entry.strong.textContent = prefix + number.toFixed(digits);
    entry.strong.title = titleParts.filter(Boolean).join(" · ");
    entry.row.dataset.title = titleParts.filter(Boolean).join(" · ");
  }
}
function energyBalanceKey(deviceId, windowS, snapshotKey) {
  return `${deviceId}|${windowS}|${snapshotKey || ""}`;
}
function energyBalanceSnapshotKey(snapshot, status) {
  if (!snapshot) return "";
  const cycle = snapshot.cycle || {};
  const stale = Boolean(status && status.fresh === false) ||
    Boolean(cycle.communication_outcome &&
            cycle.communication_outcome !== "success");
  return [
    stale ? "stale" : "fresh",
    cycle.cycle_id || cycle.completed_at || snapshot.generated_at || "",
    snapshot.generated_at || "",
  ].join("|");
}
function cancelEnergyBalanceRequest() {
  const controller = energyBalanceState.controller;
  energyBalanceState.controller = null;
  energyBalanceState.inFlight = false;
  if (controller) {
    try { controller.abort(); } catch (error) { /* already aborted */ }
  }
}
function bindEnergyBalanceLifecycle() {
  if (energyBalanceLifecycleBound) return;
  energyBalanceLifecycleBound = true;
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      cancelEnergyBalanceRequest();
      return;
    }
    if (!energyBalanceState.deviceId ||
        isPanelContentHidden("battery-energy-balance")) return;
    energyBalanceState.fetchedAt = 0;
    requestEnergyBalance(false, {snapshotKey: energyBalanceState.snapshotKey});
  });
  onPanelExpanded("battery-energy-balance", () => {
    if (!energyBalanceState.deviceId) return;
    energyBalanceState.fetchedAt = 0;
    requestEnergyBalance(false, {snapshotKey: energyBalanceState.snapshotKey});
  });
}
function requestEnergyBalance(force = false, {snapshotKey = null} = {}) {
  const deviceId = energyBalanceState.deviceId;
  if (!deviceId || !energyBalanceBuilt) return false;
  const key = energyBalanceKey(deviceId, energyBalanceState.windowS,
                               snapshotKey || energyBalanceState.snapshotKey);
  if (!force && snapshotKey && energyBalanceState.cachedKey === key &&
      energyBalanceState.cachedPayload) {
    return false;
  }
  if (!force && (energyBalanceState.inFlight ||
      document.visibilityState === "hidden" ||
      isPanelContentHidden("battery-energy-balance"))) return false;
  const now = Date.now();
  const minimumInterval = energyBalanceState.stale ?
    ENERGY_BALANCE_STALE_REFRESH_MS : ENERGY_BALANCE_REFRESH_MS;
  if (!force && now - energyBalanceState.fetchedAt < minimumInterval) return false;
  if (force && energyBalanceState.inFlight) cancelEnergyBalanceRequest();
  energyBalanceState.fetchedAt = now;
  const seq = ++energyBalanceState.seq;
  const controller = new AbortController();
  energyBalanceState.controller = controller;
  energyBalanceState.inFlight = true;
  batteryEnergyBalance(deviceId, {
    window_s: String(energyBalanceState.windowS),
  }, controller.signal).then(payload => {
    if (seq !== energyBalanceState.seq ||
        deviceId !== energyBalanceState.deviceId ||
        controller.signal.aborted) return;
    energyBalanceState.cachedKey = key;
    energyBalanceState.cachedPayload = payload;
    renderEnergyBalance(payload);
  }).catch(error => {
    if (error?.name === "AbortError" ||
        seq !== energyBalanceState.seq ||
        deviceId !== energyBalanceState.deviceId ||
        controller.signal.aborted) return;
    energyBalanceState.cachedKey = null;
    energyBalanceState.cachedPayload = null;
    renderEnergyBalanceUnavailable((error?.message || "offline").slice(0, 160));
  }).finally(() => {
    if (energyBalanceState.controller === controller) {
      energyBalanceState.controller = null;
      energyBalanceState.inFlight = false;
    }
  });
  return true;
}
function scheduleEnergyBalance(deviceId, snapshot = null, status = null) {
  const host = document.getElementById("battery-energy-balance");
  if (!host) return;
  if (!energyBalanceBuilt || !host.childElementCount) buildEnergyBalance(host);
  bindEnergyBalanceLifecycle();
  const snapshotKey = energyBalanceSnapshotKey(snapshot, status);
  const stale = snapshotKey.startsWith("stale|");
  if (energyBalanceState.deviceId !== deviceId) {
    cancelEnergyBalanceRequest();
    energyBalanceState.deviceId = deviceId;
    energyBalanceState.fetchedAt = 0;
    energyBalanceState.snapshotKey = snapshotKey;
    energyBalanceState.cachedKey = null;
    energyBalanceState.cachedPayload = null;
  } else if (snapshotKey) {
    energyBalanceState.snapshotKey = snapshotKey;
  }
  energyBalanceState.stale = stale;
  // Hidden/collapsed panels or background tabs keep the last rendered values
  // and stop polling; lifecycle handlers refresh on reveal/visibility return.
  if (document.visibilityState === "hidden" ||
      isPanelContentHidden("battery-energy-balance")) return;
  requestEnergyBalance(false, {snapshotKey});
}

export function renderMeasurements(snapshot, device = null, status = null) {
  const map = byName(snapshot);
  const support = snapshot?.ac_capability;
  for (const [name, measurement] of map) {
    const sameBlock = support?.available && support.block_id === measurement.block_id;
    const declared = sameBlock ? support.registers?.find(r => r.measurement_id === name) : null;
    const backendStatus = measurement.capability_status;
    // Backend annotations are authoritative. Keep the current response's
    // own mask overlay (and the legacy fallback for older payloads) aligned so
    // the same stored row is never interpreted differently in presentation.
    if (!declared && backendStatus === undefined &&
        !name.includes("_reactive_power_") &&
        !name.includes("apparent_power_total_reported") &&
        !name.includes("power_factor")) continue;
    const status = declared
      ? (declared.supported ? "supported" : "unsupported")
      : (backendStatus ?? "unknown");
    const legacyDiagnostic = Boolean(declared && !declared.supported &&
      /^inverter_active_power_l[123]$/.test(name));
    map.set(name, {...measurement,
      capability_status: status,
      capability_word: declared?.raw_word ?? measurement.capability_word ?? null,
      diagnostic_display: legacyDiagnostic || Boolean(measurement.diagnostic_display),
      diagnostic_reason: legacyDiagnostic ?
        "mask_unsupported_phase_active_power; diagnostic arithmetic only" :
        (measurement.diagnostic_reason ?? null)});
  }
  // LOAD mask availability can declare a register unsupported even when no
  // measurement row exists. Carry that declaration into the load cells so
  // unsupported is distinct from zero, unavailable and stale.
  const loadCapability = snapshot?.load_capability;
  if (Array.isArray(loadCapability?.registers)) {
    for (const register of loadCapability.registers) {
      if (!register?.measurement_id?.startsWith("load_active_power_")) continue;
      const capabilityStatus = register.supported ? "supported" : "unsupported";
      const existing = map.get(register.measurement_id);
      if (existing) {
        map.set(register.measurement_id, {
          ...existing,
          capability_status: existing.capability_status ?? capabilityStatus,
          capability_word: register.raw_word ?? existing.capability_word ?? null,
          raw_address: existing.raw_address ?? register.address,
        });
      } else {
        map.set(register.measurement_id, {
          name: register.measurement_id,
          value: null,
          unit: "W",
          capability_status: capabilityStatus,
          capability_word: register.raw_word ?? null,
          raw_address: register.address,
          semantic_status: register.semantic_status || "provisional",
          sign_status: "unvalidated_preserved",
          response_received_at: loadCapability.response_received_at || null,
          catalogue_id: loadCapability.catalogue_id || null,
          catalogue_version: loadCapability.catalogue_version || null,
          unavailable: true,
        });
      }
    }
  }
  const deviceId = device?.id || snapshot?.device_id || null;
  const stale = Boolean(status && status.fresh === false) ||
    Boolean(snapshot?.cycle?.communication_outcome &&
            snapshot.cycle.communication_outcome !== "success");
  renderAcWorkspace(snapshot, map, deviceId, stale);
  const pv = document.getElementById("pv-measurements");
  if (!pv.childElementCount) {
    for (const input of ["pv1", "pv2"]) {
      const group = createGroup(input.toUpperCase(), [["Voltage", `${input}_voltage`],
        ["Current", `${input}_current`], ["Power", `${input}_power`]]);
      const phase = input === "pv1" ? "l1" : "l2";
      for (const [suffix, groupName] of [["voltage", "pv_voltage"],
                                         ["current", "pv_current"],
                                         ["power", "pv_power"]]) {
        const row = group.querySelector(`[data-channel="${input}_${suffix}"]`);
        if (row) attachMeter(row, {group: groupName, phase,
                                   config: DC_METER_GROUPS[groupName]});
      }
      pv.append(group);
    }
    const combined = createRow("Total DC input power", "calculated");
    combined.dataset.derived = "pv";
    combined.classList.add("derived");
    attachMeter(combined, {group: "pv_total_power",
                           config: DC_METER_GROUPS.pv_total_power});
    pv.append(combined);
  }
  for (const row of pv.querySelectorAll("[data-channel]:not([data-derived])"))
    setRow(row, map.get(row.dataset.channel), {stale});
  const battery = document.getElementById("battery-measurements");
  if (!battery.childElementCount) {
    const electrical = createGroup("Electrical", batteryElectrical);
    for (const [suffix, groupName] of [["voltage", "battery_voltage"],
                                       ["current", "battery_current"],
                                       ["power", "battery_power"]]) {
      const row = electrical.querySelector(`[data-channel="battery1_${suffix}"]`);
      if (row) attachMeter(row, {group: groupName,
                                 config: DC_METER_GROUPS[groupName]});
    }
    const capacity = createRow("Nominal capacity", "calculated_capacity");
    capacity.dataset.derived = "capacity";
    capacity.classList.add("derived");
    capacity.querySelector(".label").title =
      "Calculated from equipment-reported module identity and pack layout; not a measured register";
    const identification = createRow("Battery identification", "battery_identification");
    identification.dataset.derived = "identification";
    const direction = createRow("Direction", "battery_direction");
    direction.dataset.derived = "direction";
    direction.classList.add("direction-row");
    electrical.append(capacity, identification, direction);
    const soc = document.createElement("div");
    soc.className = "soc-indicator";
    soc.dataset.derived = "soc";
    const socLabel = document.createElement("span");
    socLabel.className = "soc-label";
    socLabel.textContent = "SOC";
    const socLow = document.createElement("span");
    socLow.className = "soc-scale";
    socLow.textContent = "0";
    const socTrack = document.createElement("span");
    socTrack.className = "soc-track";
    const fill = document.createElement("span");
    fill.className = "soc-fill";
    socTrack.append(fill);
    const socHigh = document.createElement("span");
    socHigh.className = "soc-scale";
    socHigh.textContent = "100%";
    soc.append(socLabel, socLow, socTrack, socHigh);
    const details = document.createElement("details");
    details.className = "battery-details";
    details.open = false;
    const summary = document.createElement("summary");
    summary.textContent = "Battery information";
    const info = document.createElement("div");
    info.className = "battery-info muted";
    details.append(summary, info);
    battery.append(electrical, createGroup("Battery status", batteryStatus), soc, details);
    buildBatteryComparison(battery);
  }
  for (const row of battery.querySelectorAll("[data-channel]:not([data-derived])"))
    setRow(row, map.get(row.dataset.channel), {stale});
  const inferred = device?.battery_capacity_inferred;
  const capacityMeasurement = inferred ? {
    value: inferred.nominal_kwh, unit: "kWh", calculated: true,
    estimated: true, semantic_status: "calculated",
    formula: null,
    assumption: `${inferred.derivation}; ${inferred.limitations}`,
    source_location: inferred.basis || "equipment-reported module profile and pack layout",
    sources: Array.isArray(inferred.sources) ? inferred.sources.map(source =>
      typeof source === "string" ? {name: source} : source) : [],
    calculation_eligibility: "documented_candidate_estimate_not_usable_energy",
  } : null;
  setDerivedRow(battery.querySelector("[data-derived=capacity]"),
    inferred ? inferred.nominal_kwh : "—", inferred ? "kWh" : "",
    inferred ?
      `Calculated documented candidate · ${capacityFreshness(inferred)} · ${inferred.derivation} · ${inferred.limitations} · ${inferred.sources.join("; ")}` :
      "No validated nominal-capacity register; an optional local reference is listed in Battery information",
    Boolean(inferred), capacityMeasurement);
  const identification = device?.discovery?.values?.bms_manufacturer;
  setDerivedRow(battery.querySelector("[data-derived=identification]"),
    identification ? String(identification.value).trim() : "—", "",
    identification ? `${provenance(identification)} · provisionally decoded module string; manufacturer semantics not established` :
      "No equipment module string acquired", Boolean(identification));
  const batteryPower = map.get("battery1_power");
  const directionRow = battery.querySelector("[data-derived=direction]");
  if (directionRow) {
    const power = batteryPower && Number.isFinite(Number(batteryPower.value)) ?
      Number(batteryPower.value) : null;
    const directionText = power == null ? "—" :
      power > 0 ? "Charging" : power < 0 ? "Discharging" : "Idle";
    const strong = directionRow.querySelector("strong");
    strong.textContent = directionText;
    strong.title = power == null ? "Battery power unavailable" :
      "Positive battery power/current = charging (green); negative = discharging (red); " +
      "documented by SOFAR 0x0605/0x0606 and consistent with stored SOC and lifetime counters; " +
      "not independently meter-validated";
    const direction = activePowerDirection("battery1_power", power);
    applyElectricalValue(strong, electricalPresentation("battery1_power", power, batteryPower, {
      valueText: directionText, stale,
    }));
    directionRow.dataset.quantity = "active";
    directionRow.dataset.powerBoundary = "battery";
    directionRow.dataset.direction = direction.state;
    directionRow.dataset.directionUnvalidated = "false";
    directionRow.dataset.stale = stale ? "true" : "false";
    directionRow.querySelector(".unit").textContent = "";
    directionRow.classList.add("derived");
  }
  const socMeasurement = map.get("battery1_soc");
  const socValue = socMeasurement && Number.isFinite(Number(socMeasurement.value)) ?
    Math.max(0, Math.min(100, Number(socMeasurement.value))) : null;
  const socIndicator = battery.querySelector(".soc-indicator");
  socIndicator.querySelector(".soc-fill").style.width = socValue == null ? "0" : `${socValue}%`;
  socIndicator.setAttribute("role", "img");
  socIndicator.setAttribute("aria-label", socValue == null ?
    "State of charge unavailable" : `State of charge ${socValue} percent`);
  socIndicator.title = socValue == null ? "SOC unavailable" :
    `${socValue} % · inverter-reported · ${socMeasurement.response_received_at}`;
  renderBatteryInfo(battery.querySelector(".battery-info"), device);
  renderPcuPanel(snapshot, map, deviceId, status, stale);
  scheduleEnergyBalance(deviceId, snapshot, status);
  const derived = snapshot?.derived || {};
  const sums = document.getElementById("phase-sums");
  sums.replaceChildren();
  for (const [name, label] of [["inverter_active_phase_sum", "ΣP INV"],
    ["inverter_active_difference", "ΔP INV"], ["inverter_reactive_phase_sum", "ΣQ INV"],
    ["inverter_reactive_difference", "ΔQ INV"], ["pcc_active_phase_sum", "ΣP PCC"],
    ["pcc_active_difference", "ΔP PCC"], ["load_active_phase_sum", "ΣP LOAD"],
    ["load_active_difference", "ΔP LOAD"]]) {
    const span = document.createElement("span");
    const strong = document.createElement("strong");
    const calculation = derived[name] ? {...derived[name], calculated: true,
      semantic_status: "calculated"} : null;
    const derivedUnit = normalizeUnit(derived[name]?.unit || "");
    strong.textContent = derived[name] ? `${formatValue(derived[name].value, name, derived[name].unit)}${derivedUnit ? ` ${derivedUnit}` : ""}` : "—";
    const presentation = electricalPresentation(name, derived[name]?.value, calculation, {
      valueText: strong.textContent, stale,
    });
    strong.className = "";
    applyElectricalValue(strong, presentation);
    span.dataset.quantity = presentation.quantity;
    span.dataset.stale = stale ? "true" : "false";
    if (presentation.boundary) span.dataset.powerBoundary = presentation.boundary;
    if (presentation.direction) {
      span.dataset.direction = presentation.direction.state;
      span.dataset.directionUnvalidated = presentation.direction.unvalidated ? "true" : "false";
    }
    const loadCalculation = name.startsWith("load_active_");
    const evidence = loadCalculation ?
      (name.includes("difference") ?
        "ΔP LOAD = phase sum − register-reported total; sequential AC LOAD/EPS requests in one cycle, not simultaneous" :
        "ΣP LOAD = sum of reported signed phases from sequential AC LOAD/EPS requests in one cycle; total remains independently reported") :
      name.includes("difference") ?
      "Δ = sum of three reported phases − independently reported total; only when all inputs share a block" :
      "Σ = sum of all three reported phase values from the same block; unavailable if any input is unavailable";
    const info = measurementIndicator(calculation, {
      valueText: strong.textContent, direction: presentation.direction,
    });
    span.dataset.title = calculation ? `${evidence}; ${info.description}` : evidence;
    if (calculation) {
      const indicator = document.createElement("sup");
      indicator.className = "measurement-indicator";
      strong.append(indicator);
      applyMeasurementIndicator(strong, calculation, {indicator, info,
        prefix: evidence, separator: "; "});
    }
    span.append(label, strong);
    sums.append(span);
  }
  setValue(pv.querySelector("[data-derived='pv']"),
    derived.pv_interface_combined_power ? {...derived.pv_interface_combined_power,
      calculated: true, semantic_status: "calculated", sign_status: "unvalidated"} : null,
    "pv_interface_combined_power", {stale});
  renderDcMeters(deviceId, stale);
  scheduleBatteryComparison(deviceId);
}
function createGroup(heading, definitions, calculated = false) {
  const group = document.createElement("section");
  group.className = "phase-group";
  group.setAttribute("aria-label", heading);
  const title = document.createElement("h3");
  title.textContent = heading;
  if (heading === "Grid (PCC)")
    title.title = "Experimental PCC phase estimates require same-block evidence and a fresh grid-connected operating state at or before the cycle; unavailable otherwise with the reason shown in the value tooltip";
  group.append(title);
  for (const [label, channel] of definitions) {
    const row = createRow(label, channel);
    if (calculated) row.classList.add("derived");
    group.append(row);
  }
  return group;
}
