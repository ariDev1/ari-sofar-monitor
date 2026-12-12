// SOFAR labels map to stable catalogue IDs, never to inferred flow directions.
import {formatValue, signClass} from "./formatting.js";
const inverterRows = [
  ["U", "ac_voltage"], ["I", "inverter_current"],
  ["P", "inverter_active_power"], ["Q", "inverter_reactive_power"],
  ["PF", "inverter_power_factor"],
];
const pccRows = [
  ["I", "pcc_current"], ["P", "pcc_active_power"],
  ["Q", "pcc_reactive_power"], ["PF", "pcc_power_factor"],
];
const batteryElectrical = [["Voltage", "battery1_voltage"], ["Current", "battery1_current"],
  ["Power", "battery1_power"]];
const batteryStatus = [["State of charge (SOC)", "battery1_soc"],
  ["State of health (SOH)", "battery1_soh"], ["Temperature", "battery1_temperature"]];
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
  element.append(name, value, unit);
  return element;
}
function setRow(element, m) {
  const number = element.querySelector("strong");
  number.textContent = m ? formatValue(m.value, element.dataset.channel, m.unit) : "—";
  if (m?.capability_status === "unsupported") number.textContent = "—";
  else if (m?.capability_status === "unknown") number.textContent += " ?";
  const color = signClass(m?.value, element.dataset.channel, m?.unit);
  number.classList.toggle("positive", color === "positive");
  number.classList.toggle("negative", color === "negative");
  const word = m?.capability_word;
  number.title = m ? `${m.semantic_status}; sign: ${m.sign_status}; capability: ${m.capability_status || "unknown"}${
    word == null ? "" : `; original word 0x${word.toString(16).toUpperCase().padStart(4, "0")}`}${
    m.capability_status === "unsupported" && word ?
      "; mask declares unsupported but the device returned a non-zero word (unresolved)" : ""}; ${
    m.response_received_at || "calculation"}${
    m.assumption ? `; ${m.assumption}` : ""}${
    m.p_exceeds_s ? "; P MAGNITUDE EXCEEDS U·I (N withheld, not clamped)" : ""}${
    m.outside_expected_range ? "; OUTSIDE EXPECTED |PF| ≤ 1 (unchanged)" : ""}` :
    "No acquired measurement in latest cycle";
  element.querySelector(".label").title = m?.outside_expected_range ?
    "Unexpected calculated PF magnitude; original P/S is preserved" :
    m?.capability_status === "unsupported" ?
      "Declared unsupported by this response's capability mask; the original word remains stored" :
    element.dataset.channel.includes("power_factor_") &&
    element.dataset.channel.endsWith("_candidate") ?
      "Candidate inverter power-factor definition; validation pending" : "";
  element.classList.toggle("unexpected", Boolean(m?.outside_expected_range));
  element.classList.toggle("provisional", Boolean(m && (
    m.semantic_status === "candidate" || m.semantic_status === "provisional" ||
    m.capability_status === "unknown")));
  element.querySelector(".unit").textContent = m?.unit === "1" ? "" : m?.unit || "";
}
function setDerivedRow(row, value, unit, title, provisional = false) {
  if (!row) return;
  const strong = row.querySelector("strong");
  strong.textContent = value == null ? "—" : value;
  strong.title = title || "";
  row.querySelector(".unit").textContent = unit || "";
  row.classList.toggle("provisional", Boolean(provisional));
}
const UNIT_SUFFIXES = new Set(["text", "raw", "bitmask", "count", "cycle"]);
export const displayUnit = unit => !unit || unit === "1" || UNIT_SUFFIXES.has(unit) ? "" : unit;
export const hexWord = (value, width = 4) => `0x${Number(value).toString(16)
  .toUpperCase().padStart(width, "0")}`;
export function setBitList(value, width = 32) {
  const bits = [];
  for (let bit = 0; bit < width; bit += 1)
    if ((Number(value) >> bit) & 1) bits.push(bit);
  return bits;
}
function observationText(observation, {empty = "Not acquired"} = {}) {
  if (!observation) return empty;
  return `${observation.value}${displayUnit(observation.unit) ? ` ${displayUnit(observation.unit)}` : ""}${
    observation.stale ? " · older observation" : ""}`;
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
export function renderBatteryInfo(target, device) {
  if (!target) return;
  target.replaceChildren();
  const values = device?.discovery?.values || {};
  const inferred = device?.battery_capacity_inferred;
  const rows = [];
  const add = (label, text, title) => rows.push([label, text, title]);
  add("Battery identification",
    values.bms_manufacturer ? String(values.bms_manufacturer.value).trim() : "Not acquired",
    values.bms_manufacturer ?
      `${provenance(values.bms_manufacturer)} · provisionally decoded module string; manufacturer semantics not established` :
      "No equipment module string acquired");
  add("BMS version code",
    values.bms_version ? `Code ${values.bms_version.value}` : "Not acquired",
    values.bms_version ? `${provenance(values.bms_version)} · version encoding unresolved` :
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
    add("BMS status words",
      `${hexWord(values.bms_alarms.value, 8)} · ${bits.length ? `bit${bits.length === 1 ? "" : "s"} ${bits.join(", ")} set` : "no set bits"}`,
      `${provenance(values.bms_alarms)} · bit meanings unresolved; a set bit is not a confirmed fault and zero is not alarm-free`);
  } else add("BMS status words", "Not acquired", "No BMS status words acquired");
  add("Charge cycles", values.battery_cycle_count ?
    `${values.battery_cycle_count.value}` : "Not acquired",
    values.battery_cycle_count ? `${provenance(values.battery_cycle_count)} · interpretation provisional` :
      "No cycle count acquired");
  add("Total SOC", values.battery_capacity_total ?
    `${values.battery_capacity_total.value} %` : "Not acquired", provenance(values.battery_capacity_total));
  add("Total SOH", values.battery_soh_total ?
    `${values.battery_soh_total.value} %` : "Not acquired", provenance(values.battery_soh_total));
  if (values.battery_string_count)
    add("Battery strings reported", `${values.battery_string_count.value}`,
        provenance(values.battery_string_count));
  add("Capacity · local reference",
    device?.battery_capacity_kwh != null ? `${device.battery_capacity_kwh} kWh` : "Not configured",
    device?.battery_capacity_kwh != null ?
      "Locally configured reference, not measured and not an acquired register" :
      "No local reference configured");
  for (const [label, text, title] of rows) {
    const row = document.createElement("div");
    const name = document.createElement("span");
    name.textContent = label;
    const value = document.createElement("strong");
    value.textContent = text;
    if (title) value.title = title;
    row.append(name, value);
    target.append(row);
  }
  const note = document.createElement("p");
  note.className = "muted";
  note.textContent = (inferred ?
    "Calculated nominal energy = equipment-reported module type and pack layout × the manufacturer's per-module nominal energy. It is a documented candidate, not an acquired capacity register and not usable energy. " :
    "Nominal and usable energy are not established from a validated device register. ") +
    "Dynamically displayed BMS values are equipment-reported candidates, not independently validated.";
  target.append(note);
  const diagnostics = document.createElement("details");
  diagnostics.className = "battery-diagnostics";
  const summary = document.createElement("summary");
  summary.textContent = "Register diagnostics";
  diagnostics.append(summary);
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
  target.append(diagnostics);
}
export function renderMeasurements(snapshot, device = null) {
  const map = byName(snapshot);
  const support = snapshot?.ac_capability;
  for (const [name, measurement] of map) {
    const sameBlock = support?.available && support.block_id === measurement.block_id;
    const declared = sameBlock ? support.registers?.find(r => r.measurement_id === name) : null;
    if (declared || name.includes("_reactive_power_") ||
        name.includes("apparent_power_total_reported") || name.includes("power_factor"))
      map.set(name, {...measurement, capability_status: declared ?
        (declared.supported ? "supported" : "unsupported") : "unknown",
        capability_word: declared?.raw_word ?? null});
  }
  for (const panel of document.querySelectorAll(".phase-panel")) {
    const phase = panel.dataset.phase;
    const table = panel.querySelector(".measurement-table");
    if (!table.childElementCount) {
      if (phase === "total") {
        for (const [heading, definitions] of [
          ["Inverter AC", [["f", "ac_frequency"], ["P", "inverter_active_power_total"],
            ["Q", "inverter_reactive_power_total"], ["S", "inverter_apparent_power_total_reported"],
            ["PF", "power_factor_total_reported"]]],
          ["Grid (PCC)", [["P", "pcc_active_power_total"], ["Q", "pcc_reactive_power_total"],
            ["S", "pcc_apparent_power_total_reported"]]],
        ]) table.append(createGroup(heading, definitions));
      } else {
        const inverter = document.createElement("div");
        inverter.className = "phase-column";
        inverter.append(createGroup("Inverter AC", inverterRows.map(([label, prefix]) =>
          [label, `${prefix}_${prefix === "inverter_power_factor" ? `${phase}_candidate` : phase}`])),
        createGroup("Calculated", [["S*", `inverter_apparent_power_${phase}`],
          ["N*", `inverter_non_active_power_${phase}`],
          ["PF*", `inverter_calculated_pf_${phase}`]], true));
        const grid = document.createElement("div");
        grid.className = "phase-column";
        grid.append(createGroup("Grid (PCC)", pccRows.map(([label, prefix]) =>
          [label, `${prefix}_${phase}`])));
        table.append(inverter, grid);
      }
    }
    for (const row of table.querySelectorAll("[data-channel]")) {
      const calculation = snapshot?.derived?.[row.dataset.channel];
      setRow(row, map.get(row.dataset.channel) ||
        (calculation ? {...calculation, semantic_status: "calculated",
          sign_status: calculation.sign || "assumed co-location"} : null));
    }
  }
  const pv = document.getElementById("pv-measurements");
  if (!pv.childElementCount) {
    for (const input of ["pv1", "pv2"])
      pv.append(createGroup(input.toUpperCase(), [["Voltage", `${input}_voltage`],
        ["Current", `${input}_current`], ["Power", `${input}_power`]]));
    const combined = createRow("Total DC input power*", "calculated");
    combined.dataset.derived = "pv";
    combined.classList.add("derived");
    pv.append(combined);
  }
  for (const row of pv.querySelectorAll("[data-channel]:not([data-derived])"))
    setRow(row, map.get(row.dataset.channel));
  const battery = document.getElementById("battery-measurements");
  if (!battery.childElementCount) {
    const electrical = createGroup("Electrical", batteryElectrical);
    const capacity = createRow("Nominal capacity*", "calculated_capacity");
    capacity.dataset.derived = "capacity";
    capacity.classList.add("derived");
    capacity.querySelector(".label").title =
      "Calculated from equipment-reported module identity and pack layout; not a measured register";
    const identification = createRow("Battery identification", "battery_identification");
    identification.dataset.derived = "identification";
    electrical.append(capacity, identification);
    const soc = document.createElement("div");
    soc.className = "soc-indicator";
    soc.dataset.derived = "soc";
    const fill = document.createElement("div");
    fill.className = "soc-fill";
    soc.append(fill);
    const details = document.createElement("details");
    details.className = "battery-details";
    const summary = document.createElement("summary");
    summary.textContent = "Battery information";
    const info = document.createElement("div");
    info.className = "battery-info muted";
    details.append(summary, info);
    battery.append(electrical, createGroup("Battery status", batteryStatus), soc, details);
  }
  for (const row of battery.querySelectorAll("[data-channel]:not([data-derived])"))
    setRow(row, map.get(row.dataset.channel));
  const inferred = device?.battery_capacity_inferred;
  setDerivedRow(battery.querySelector("[data-derived=capacity]"),
    inferred ? inferred.nominal_kwh : "—", inferred ? "kWh" : "",
    inferred ?
      `Calculated documented candidate · ${inferred.derivation} · ${inferred.limitations} · ${inferred.sources.join("; ")}` :
      "No validated nominal-capacity register; an optional local reference is listed in Battery information",
    Boolean(inferred));
  const identification = device?.discovery?.values?.bms_manufacturer;
  setDerivedRow(battery.querySelector("[data-derived=identification]"),
    identification ? String(identification.value).trim() : "—", "",
    identification ? `${provenance(identification)} · provisionally decoded module string; manufacturer semantics not established` :
      "No equipment module string acquired", Boolean(identification));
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
  const derived = snapshot?.derived || {};
  const sums = document.getElementById("phase-sums");
  sums.replaceChildren();
  for (const [name, label] of [["inverter_active_phase_sum", "ΣP INV*"],
    ["inverter_active_difference", "ΔP INV*"], ["inverter_reactive_phase_sum", "ΣQ INV*"],
    ["inverter_reactive_difference", "ΔQ INV*"], ["pcc_active_phase_sum", "ΣP PCC*"],
    ["pcc_active_difference", "ΔP PCC*"]]) {
    const span = document.createElement("span");
    const strong = document.createElement("strong");
    strong.textContent = derived[name] ? `${formatValue(derived[name].value, name, derived[name].unit)} ${derived[name].unit}` : "—";
    strong.className = signClass(derived[name]?.value, name, derived[name]?.unit);
    span.title = name.includes("difference") ?
      "Δ = sum of three reported phases − independently reported total; only when all inputs share a block" :
      "Σ = sum of all three reported phase values from the same block; unavailable if any input is unavailable";
    span.append(label, strong);
    sums.append(span);
  }
  setRow(pv.querySelector("[data-derived='pv']"),
          derived.pv_interface_combined_power ? {...derived.pv_interface_combined_power, semantic_status: "calculated", sign_status: "unvalidated"} : null);
}
function createGroup(heading, definitions, calculated = false) {
  const group = document.createElement("section");
  group.className = "phase-group";
  group.setAttribute("aria-label", heading);
  const title = document.createElement("h3");
  title.textContent = heading;
  if (heading === "Grid (PCC)")
    title.title = "PCC voltage applicability is unverified; phase S, N and calculated PF are unavailable";
  group.append(title);
  for (const [label, channel] of definitions) {
    const row = createRow(label, channel);
    if (calculated) row.classList.add("derived");
    group.append(row);
  }
  return group;
}
