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
const batteryInformation = [
  ["battery_cycle_count", "Charge cycles · inverter"],
  ["battery_capacity_total", "Total SOC · inverter"],
  ["battery_soh_total", "Total SOH · inverter"],
  ["battery_string_count", "Battery strings reported"],
  ["bms_manufacturer", "BMS manufacturer"],
  ["bms_version", "BMS version · raw"],
  ["bms_cell_type", "Cell type · raw"],
  ["bms_pack_layout", "Pack layout · raw"],
  ["bms_alarms", "BMS alarm words"],
];
export function renderBatteryInfo(target, device) {
  if (!target) return;
  target.replaceChildren();
  const values = device?.discovery?.values || {};
  for (const [key, label] of batteryInformation) {
    const observation = values[key];
    const row = document.createElement("div");
    const name = document.createElement("span");
    name.textContent = label;
    const value = document.createElement("strong");
    value.textContent = observation ?
      `${observation.value}${observation.unit ? ` ${observation.unit}` : ""}${observation.stale ? " · older observation" : ""}` :
      "Not acquired";
    if (observation) value.title =
      `${observation.observed_at} · 0x${observation.register.toString(16).toUpperCase()} · ${observation.validation_status} · ${observation.source}`;
    row.append(name, value);
    target.append(row);
  }
  const inferred = device?.battery_capacity_inferred;
  if (inferred) {
    const row = document.createElement("div");
    const name = document.createElement("span");
    name.textContent = "Nominal energy · calculated candidate";
    const value = document.createElement("strong");
    value.textContent = `${inferred.nominal_kwh} kWh`;
    value.title = `${inferred.derivation} · ${inferred.limitations} · ${inferred.sources.join("; ")}`;
    row.append(name, value);
    target.append(row);
  }
  const note = document.createElement("p");
  note.className = "muted";
  note.textContent = (inferred ?
    "Calculated from the equipment-reported module name and pack layout plus the manufacturer's per-module nominal energy; not a device-reported nominal-capacity register, and not usable capacity. " :
    "Nominal and usable battery capacity in kWh: not established from a validated device register. ") +
    "BMS values are equipment-reported candidates, not independently validated.";
  target.append(note);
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
    const row = createRow("Battery capacity · local reference", "configured_capacity");
    row.dataset.derived = "capacity";
    electrical.append(row);
    battery.append(electrical, createGroup("Battery status", batteryStatus));
    const details = document.createElement("details");
    details.className = "battery-details";
    const summary = document.createElement("summary");
    summary.textContent = "Battery information";
    const info = document.createElement("div");
    info.className = "battery-info muted";
    details.append(summary, info);
    battery.append(details);
  }
  for (const row of battery.querySelectorAll("[data-channel]:not([data-derived])"))
    setRow(row, map.get(row.dataset.channel));
  setRow(battery.querySelector("[data-derived=capacity]"), device?.battery_capacity_kwh != null
    ? {value: device.battery_capacity_kwh, unit: "kWh",
       semantic_status: "Locally configured reference, not measured",
       sign_status: "not_applicable"} : null);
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
