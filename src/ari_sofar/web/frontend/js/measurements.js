// SOFAR labels map to stable catalogue IDs, never to inferred flow directions.
import {formatValue, signClass} from "./formatting.js";
const inverterRows = [
  ["U", "ac_voltage", "V"], ["I INV", "inverter_current", "A"],
  ["P INV", "inverter_active_power", "W"], ["Q INV", "inverter_reactive_power", "var"],
  ["PF? INV", "inverter_power_factor", "1"],
];
const pccRows = [
  ["I PCC", "pcc_current", "A"],
  ["P PCC", "pcc_active_power", "W"], ["Q PCC", "pcc_reactive_power", "var"],
  ["PF PCC", "pcc_power_factor", "1"],
];
const dcRows = {
  "pv-measurements": [["PV1 U", "pv1_voltage"], ["PV1 I", "pv1_current"],
    ["PV1 P", "pv1_power"], ["PV2 U", "pv2_voltage"], ["PV2 I", "pv2_current"],
    ["PV2 P", "pv2_power"]],
  "battery-measurements": [["BAT U", "battery1_voltage"], ["BAT I", "battery1_current"],
    ["BAT P", "battery1_power"], ["SOC", "battery1_soc"], ["SOH", "battery1_soh"],
    ["TEMP", "battery1_temperature"]],
};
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
  number.title = m ? `${m.semantic_status}; sign: ${m.sign_status}; capability: ${m.capability_status || "unknown"}; ${m.response_received_at || "calculation"}${
    m.assumption ? `; ${m.assumption}` : ""}${
    m.p_exceeds_s ? "; P MAGNITUDE EXCEEDS U·I (N withheld, not clamped)" : ""}${
    m.outside_expected_range ? "; OUTSIDE EXPECTED |PF| ≤ 1 (unchanged)" : ""}` :
    "No acquired measurement in latest cycle";
  element.querySelector(".label").title = m?.outside_expected_range ?
    "Unexpected calculated PF magnitude; original P/S is preserved" : "";
  element.classList.toggle("unexpected", Boolean(m?.outside_expected_range));
  element.querySelector(".unit").textContent = m?.unit === "1" ? "" : m?.unit || "";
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
        (declared.supported ? "supported" : "unsupported") : "unknown"});
  }
  for (const panel of document.querySelectorAll(".phase-panel")) {
    const phase = panel.dataset.phase;
    const table = panel.querySelector(".measurement-table");
    if (!table.childElementCount) {
      if (phase === "total") {
        for (const [label, channel] of [["f", "ac_frequency"],
          ["P INV", "inverter_active_power_total"], ["Q INV", "inverter_reactive_power_total"],
          ["S INV", "inverter_apparent_power_total_reported"],
          ["PF TOTAL", "power_factor_total_reported"],
          ["P PCC", "pcc_active_power_total"], ["Q PCC", "pcc_reactive_power_total"],
          ["S PCC", "pcc_apparent_power_total_reported"]])
          table.append(createRow(label, channel));
      } else {
        for (const [heading, definitions] of [["Inverter", inverterRows],
          ["PCC / Calculated", pccRows]]) {
          const group = document.createElement("section");
          group.className = "phase-group";
          group.setAttribute("aria-label", heading);
          const title = document.createElement("h3");
          title.textContent = heading;
          group.append(title);
          for (const [label, prefix] of definitions) {
            const suffix = prefix === "inverter_power_factor" ? `${phase}_candidate` : phase;
            group.append(createRow(label, `${prefix}_${suffix}`));
          }
          if (heading === "PCC / Calculated") {
            for (const [label, key] of [["S INV*", `inverter_apparent_power_${phase}`],
              ["N INV*", `inverter_non_active_power_${phase}`],
              ["PF CALC*", `inverter_calculated_pf_${phase}`]]) {
              const row = createRow(label, key);
              row.classList.add("derived");
              group.append(row);
            }
          }
          table.append(group);
        }
      }
    }
    for (const row of table.querySelectorAll("[data-channel]")) {
      const calculation = snapshot?.derived?.[row.dataset.channel];
      setRow(row, map.get(row.dataset.channel) ||
        (calculation ? {...calculation, semantic_status: "calculated",
          sign_status: calculation.sign || "assumed co-location"} : null));
    }
  }
  for (const [target, definitions] of Object.entries(dcRows)) {
    const table = document.getElementById(target);
    if (!table.childElementCount)
      for (const [label, channel] of definitions) table.append(createRow(label, channel));
    for (const row of table.querySelectorAll("[data-channel]")) setRow(row, map.get(row.dataset.channel));
  }
  const battery = document.getElementById("battery-measurements");
  if (!battery.querySelector("[data-derived=capacity]")) {
    const row = createRow("CONFIG CAP", "configured_capacity");
    row.dataset.derived = "capacity";
    battery.append(row);
  }
  setRow(battery.querySelector("[data-derived=capacity]"), device?.battery_capacity_kwh != null
    ? {value: device.battery_capacity_kwh, unit: "kWh",
       semantic_status: `Declared configuration: ${device.battery_capacity_source}`,
       sign_status: "not_applicable"} : null);
  const derived = snapshot?.derived || {};
  const sums = document.getElementById("phase-sums");
  sums.replaceChildren();
  for (const [name, label] of [["inverter_active_phase_sum", "ΣP INV"],
    ["inverter_active_difference", "ΔP INV"], ["inverter_reactive_phase_sum", "ΣQ INV"],
    ["inverter_reactive_difference", "ΔQ INV"], ["pcc_active_phase_sum", "ΣP PCC"],
    ["pcc_active_difference", "ΔP PCC"]]) {
    const span = document.createElement("span");
    const strong = document.createElement("strong");
    strong.textContent = derived[name] ? `${formatValue(derived[name].value, name, derived[name].unit)} ${derived[name].unit}` : "—";
    strong.className = signClass(derived[name]?.value, name, derived[name]?.unit);
    span.append(label, strong);
    sums.append(span);
  }
  const pv = document.getElementById("pv-measurements");
  const combined = pv.querySelector("[data-derived='pv']");
  if (!combined) { const row = createRow("ΣPV IF", "calculated"); row.dataset.derived = "pv"; pv.append(row); }
  setRow(pv.querySelector("[data-derived='pv']"),
         derived.pv_interface_combined_power ? {...derived.pv_interface_combined_power, semantic_status: "calculated", sign_status: "unvalidated"} : null);
}
