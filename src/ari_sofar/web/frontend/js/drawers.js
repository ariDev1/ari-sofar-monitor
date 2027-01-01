import {diagnostic, application, raw, catalogue, cycle, latest as latestSnapshot, auxiliarySnapshots,
  auxiliarySnapshot, auxiliaryComparison, auxiliaryCounterIncrements,
  extendedDiagnostics, exportSummary} from "./api.js";
import {displayUnit, hexWord, onlineGroups, setBitList, packLayoutText} from "./measurements.js";
import {loadMeterDrawer} from "./meter.js";
import {loadControlTechnicalDiagnostics} from "./inverter-control.js";
let currentDevice = null, currentCycle = null, lastRaw = null;
// A drawer render is superseded only by another drawer render or by a device
// change. Background measurement refreshes advance their own context counter
// every cycle; they must never abandon an in-flight drawer render, because the
// abandoned render would leave later sections permanently empty.
let drawerRender = 0;
let comparisonMode = false, comparisonData = null, lastSettings = null;
let deviceNames = new Map();
let lastDrawerContextAt = 0, lastDrawerContextCycle = null;
let returnFocus = null;
let exportAutoTimer = null;
function superseded(token, deviceId) {
  return token !== drawerRender || currentDevice?.id !== deviceId;
}
function setActionFeedback(id, message) {
  const node = document.getElementById(id);
  if (node) node.textContent = message || "";
}
function communicationSummaryValues(communication, device) {
  const comm = communication || device?.communication || {};
  const values = {
    "Selected interface": comm.active_interface && comm.active_interface !== "none"
      ? `${comm.active_interface} · ${comm.transport || "—"}`
      : "none (no active interface)",
    "Communication state": comm.state || "configured",
    "Last successful acquisition": comm.last_success_at || "No recorded success",
    "Last communication failure": comm.last_communication_failure
      ? `${comm.last_communication_failure.outcome}: ${comm.last_communication_failure.error || ""}`
      : "None",
    "Identity verification": comm.identity_verification
      ? `${comm.identity_verification.state || "unverified"}${comm.identity_verification.detail ? ` · ${comm.identity_verification.detail}` : ""}`
      : "unverified",
    "Active interface selection": comm.interface_change_note ||
      "Changing the active interface requires configuration selection and controlled service restart",
    "Historical transport provenance": comm.historical_provenance ||
      "Current configuration only; schema v9 does not persist per-interface per-cycle provenance",
  };
  const diagnostics = comm.transport_diagnostics || {};
  const reported = diagnostics.gateway_serial_parameters;
  for (const iface of comm.interfaces || []) {
    const parameters = iface.parameters || {};
    let endpoint = iface.endpoint || "—";
    if (iface.transport === "solarman_v5") {
      endpoint += `:${parameters.port ?? "—"} · slave ${parameters.slave_id ?? "—"} · logger serial ${
        parameters.logger_serial_configured ? "configured (withheld)" : "not set"}`;
    } else if (iface.transport === "modbus_rtu") {
      endpoint += ` · ${parameters.serial_baud ?? "—"} baud · ${parameters.serial_bytesize ?? "—"}${parameters.serial_parity ?? "—"}${parameters.serial_stopbits ?? "—"} · slave ${parameters.slave_id ?? "—"} · min gap ${parameters.serial_min_gap_ms ?? "—"} ms · timeout ${parameters.serial_timeout_s ?? "—"} s · flow control ${parameters.flow_control || "none"}`;
    } else if (iface.transport === "remote_rtu") {
      endpoint += `:${parameters.port ?? "—"}${parameters.use_tls === false ? " (loopback HTTP/SSH tunnel)" : " (HTTPS)"} · gateway channel ${parameters.gateway_channel ?? "—"} · slave ${parameters.slave_id ?? "—"} · network timeout ${parameters.network_timeout_s ?? "—"} s`;
      if (iface.selected && reported) {
        endpoint += ` · reported serial ${reported.serial_baud ?? "—"} baud ${reported.serial_bytesize ?? "—"}${reported.serial_parity ?? "—"}${reported.serial_stopbits ?? "—"} · min gap ${reported.serial_min_gap_ms ?? "—"} ms`;
        if (diagnostics.last_network_rtt_ms != null) endpoint += ` · network RTT ${diagnostics.last_network_rtt_ms} ms`;
        if (diagnostics.last_serial_latency_ms != null) endpoint += ` · gateway serial ${diagnostics.last_serial_latency_ms} ms`;
        if (diagnostics.gateway_state === "unreachable" || diagnostics.gateway_state === "gateway_unavailable") {
          endpoint += " · gateway unavailable";
        } else if (diagnostics.last_gateway_reachable) {
          endpoint += " · gateway reachable";
          if (comm.state === "device_unavailable" || comm.state === "inverter_timeout" ||
              comm.state === "connection_lost") endpoint += "; inverter/serial unavailable";
        }
      }
    }
    const stateLabel = iface.selected ? (iface.status_label || iface.status || "selected")
      : "Not selected — not polled";
    values[`Interface ${iface.id.replaceAll("_", " ")} · ${iface.name || iface.id}`] =
      `id ${iface.id} · ${iface.transport} · ${stateLabel} · ${endpoint}`;
  }
  return values;
}
function communicationCard(communication, device) {
  return card("Communication interfaces · current configuration", {
    ...communicationSummaryValues(communication, device),
    note: "Inactive alternatives are not polled and never raise communication alarms. Browser actions cannot switch interfaces or issue Modbus requests.",
  });
}
function transportSummary(device) {
  const parameters = device?.transport_parameters || {};
  const summary = {
    transport: device?.transport,
    address: device?.address,
  };
  if (device?.transport === "modbus_rtu") {
    summary["serial framing"] = parameters.serial_baud == null ? "—" :
      `${parameters.serial_baud} baud · ${parameters.serial_bytesize ?? "—"}${parameters.serial_parity ?? "—"}${parameters.serial_stopbits ?? "—"}`;
    summary["slave_id"] = parameters.slave_id;
    summary["response timeout"] = parameters.serial_timeout_s == null ? "—" :
      `${parameters.serial_timeout_s} s`;
    summary["minimum inter-request gap"] = parameters.serial_min_gap_ms == null ? "—" :
      `${parameters.serial_min_gap_ms} ms configured · host-enforced`;
    summary["serial flow control"] = parameters.flow_control || "none";
  } else if (parameters.port != null) {
    summary["logger port"] = parameters.port;
  }
  return summary;
}
function updateRawCopy() {
  const button = document.getElementById("copy-raw");
  if (!button) return;
  button.disabled = !lastRaw;
  button.title = lastRaw
    ? "Copy the displayed stored raw evidence JSON to the clipboard"
    : "Load stored raw evidence for the selected device to enable copying";
}
function updateSettingsActions() {
  for (const id of ["settings-copy", "settings-export"]) {
    const button = document.getElementById(id);
    if (!button) continue;
    button.disabled = !lastSettings;
    button.title = lastSettings ? "Use the loaded stored snapshot only; no device request"
      : "Load stored snapshots to enable this action";
  }
}
async function copyJsonWithFeedback(value, feedbackId, label) {
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard API unavailable");
    await navigator.clipboard.writeText(JSON.stringify(value, null, 2));
    setActionFeedback(feedbackId, `${label} copied`);
  } catch (error) {
    setActionFeedback(feedbackId, `Copy failed: ${error?.message || "clipboard unavailable"}`);
  }
}
export function setDeviceNames(devices) {
  deviceNames = new Map(devices.map(device => [device.id, device.name]));
}
const body = name => document.getElementById(`${name}-body`);
const card = (title, values) => {
  const section = document.createElement("section");
  section.className = "evidence-card";
  const heading = document.createElement("h3");
  heading.textContent = title;
  const dl = document.createElement("dl");
  for (const [label, value] of Object.entries(values)) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label.replaceAll("_", " ");
    dd.textContent = value === null || value === undefined ? "—" : String(value);
    dl.append(dt, dd);
  }
  section.append(heading, dl);
  return section;
};
function rawTable(registers) {
  const table = document.createElement("table");
  table.className = "raw-table";
  const head = document.createElement("tr");
  for (const label of ["Register", "Raw U16", "Hex", "I16?", "Mapping / decoded / point"]) {
    const cell = document.createElement("th");
    cell.textContent = label;
    head.append(cell);
  }
  table.append(head);
  for (const reg of registers) {
    const tr = document.createElement("tr");
    const searchable = [`0x${reg.address.toString(16).toUpperCase().padStart(4, "0")}`, reg.address,
      reg.word, reg.hex, reg.definition, reg.decoded_measurement_id,
      reg.decoded_value, reg.semantic_status, reg.location]
      .filter(value => value != null).join(" ").toLowerCase();
    tr.dataset.search = searchable;
    for (const value of [`0x${reg.address.toString(16).toUpperCase().padStart(4, "0")}`, reg.word,
      reg.hex, reg.signed_i16_candidate,
      reg.definition ? `${reg.definition} · ${reg.data_type} ×${reg.scale} · ${reg.location} · ` +
        `${reg.decoded_value == null ? "No decode" : `${reg.decoded_value} ${reg.decoded_unit}`} · ` +
        `${reg.semantic_status} · words ${JSON.stringify(reg.decoded_original_words)}` :
        reg.decoded_measurement_id ? `Historical decode ${reg.decoded_measurement_id} · ` +
          `${reg.decoded_value} ${reg.decoded_unit} · words ${JSON.stringify(reg.decoded_original_words)} · ` +
          "Current catalogue mapping unavailable" : "Unmapped"]) {
      const td = document.createElement("td");
      td.textContent = String(value);
      tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
const identityLabels = {
  modbus_protocol_version: "Modbus protocol version",
  hardware_version: "Hardware version",
  communication_chip_firmware: "Communication firmware",
  dsp_master_firmware: "Controller firmware · master DSP",
  dsp_slave_firmware: "Controller firmware · slave DSP",
  inverter_rated_power: "Rated AC power",
  general_capability_mask: "Protocol capability mask",
  system_info_capability_mask: "Identity capability mask",
  internal_measurement_mask: "Internal measurement mask",
};
const batteryLabels = {
  bms_manufacturer: "Battery identification",
  bms_version: "BMS version code",
  bms_cell_type: "Cell type",
  bms_pack_layout: "Pack layout",
  bms_alarms: "BMS status words",
  battery_cycle_count: "Charge cycles",
  battery_capacity_total: "Total SOC",
  battery_soh_total: "Total SOH",
  battery_string_count: "Battery strings reported",
  bms_online_groups: "Battery groups online",
  battery_configured_capacity_ah: "Configured battery capacity",
  battery_rated_voltage: "Rated battery voltage",
  battery_max_charge_current: "Maximum charge current",
  battery_max_discharge_current: "Maximum discharge current",
  battery_charging_voltage: "Charging voltage",
  battery_minimum_discharge_voltage: "Minimum discharge voltage",
  battery_config_cell_type: "Configuration cell type",
  battery_eps_buffer: "Off-grid recovery buffer",
  battery_charge_total_lifetime: "Lifetime charge",
  battery_discharge_total_lifetime: "Lifetime discharge",
};
const auxText = block => !block ? "Not acquired" :
  block.outcome !== "success" ? block.outcome.toUpperCase() :
  block.decode_outcome !== "success" ? `Decode ${block.decode_outcome}` :
  `${String(block.value)} ${block.unit || ""}${block.interpretation ? ` · ${block.interpretation}` : ""}`;
function auxEvidence(block, snapshot) {
  return card(`Raw · ${block.parameter_id} · 0x${block.start_address.toString(16).toUpperCase()}`, {
    snapshot_id: snapshot?.snapshot_id, acquired_at: block.response_received_at,
    requested_address: block.start_address, requested_count: block.register_count,
    original_words: JSON.stringify(block.raw_words), communication: block.outcome,
    error: block.error, decoded_value: block.value, unit: block.unit,
    interpretation: block.interpretation, semantic_status: block.semantic_status,
    definition_source: block.definition_source, catalogue_id: snapshot?.catalogue_id,
    catalogue_version: snapshot?.catalogue_version,
    firmware_compatibility: snapshot?.compatibility_status,
    decoder_version: block.decoder_version, decode_outcome: block.decode_outcome,
    storage_outcome: block.storage_outcome,
  });
}
const diagnosticFieldLabels = {
  leakage_current: "Leakage current",
  bus_balance_current: "DC bus balance current",
  dc_current_r: "DC current R", dc_current_s: "DC current S",
  dc_current_t: "DC current T",
  dc_voltage_r: "DC voltage R", dc_voltage_s: "DC voltage S",
  dc_voltage_t: "DC voltage T",
  bus_voltage_positive: "DC bus positive half",
  bus_voltage_negative: "DC bus negative half",
  bus_voltage_llc: "DC bus LLC stage",
  buck_boost_current: "Buck/boost current",
  pv_energy_today: "PV energy today", pv_energy_total: "PV energy lifetime",
  load_energy_today: "Load energy today", load_energy_total: "Load energy lifetime",
  grid_purchase_daily: "Grid purchase today",
  grid_purchase_total: "Grid purchase lifetime",
  grid_feed_in_daily: "Grid feed-in today",
  grid_feed_in_total: "Grid feed-in lifetime",
  battery_charge_daily: "Battery charge today",
  battery_charge_total_lifetime: "Battery charge lifetime",
  battery_discharge_daily: "Battery discharge today",
  battery_discharge_total_lifetime: "Battery discharge lifetime",
  bms_realtime_capacity: "BMS reported capacity",
  bms_total_voltage: "BMS total voltage",
  bms_total_current: "BMS total current",
  bms_cell_average_temperature: "BMS cell average temperature",
  bms_soc: "BMS state of charge", bms_soh: "BMS state of health",
  bms_protection_0: "BMS protection word 0",
  bms_protection_1: "BMS protection word 1",
  bms_version_stage: "BMS version stage", bms_version_major: "BMS version major",
  bms_version_custom: "BMS version custom", bms_version_minor: "BMS version minor",
  grid_connection_countdown: "Grid connection countdown",
  ambient_temperature_1: "Ambient temperature 1",
  ambient_temperature_2: "Ambient temperature 2",
  heatsink_temperature_1: "Heatsink temperature 1",
  heatsink_temperature_2: "Heatsink temperature 2",
  heatsink_temperature_3: "Heatsink temperature 3",
  heatsink_temperature_4: "Heatsink temperature 4",
  heatsink_temperature_5: "Heatsink temperature 5",
  heatsink_temperature_6: "Heatsink temperature 6",
  module_temperature_1: "Module temperature 1",
  module_temperature_2: "Module temperature 2",
  module_temperature_3: "Module temperature 3",
  generation_time_today: "0x0426 counter · documented as generation time today",
  generation_time_total: "Generation time total (documented)",
  service_time_total: "Service time total (documented)",
  insulation_resistance: "Insulation resistance",
  inverter_clock_year: "Inverter clock year (2-digit)",
  inverter_clock_month: "Inverter clock month", inverter_clock_date: "Inverter clock day",
  inverter_clock_hour: "Inverter clock hour", inverter_clock_minute: "Inverter clock minute",
  inverter_clock_second: "Inverter clock second",
  battery_charge_current_limit: "Battery charge current limit",
  battery_discharge_current_limit: "Battery discharge current limit",
  bms_communication_protocol: "BMS communication protocol code",
};
// Fields whose documented engineering unit is not established by the evidence.
// They are shown as raw values with the candidate interpretations and the
// original catalogue definition retained in the technical evidence below.
const unresolvedUnitFields = {
  bms_realtime_capacity: {
    reason: "Documented unit is not established",
    detail: "The stored catalogue assumes a percentage, but the observed raw values " +
      "conflict with that assumption. Two hypotheses remain open: remaining capacity " +
      "in 0.1 Ah, or a firmware-dependent 0.1 % scaling. Neither is applied.",
  },
};
const maskParameterNames = new Set([
  "realtime_sysinfo_mask", "internal_measurement_mask", "energy_statistics_mask",
  "bms_system_mask", "battery_totals_mask", "config_battery_mask",
]);
function diagnosticFields(plan) {
  const fields = {};
  for (const block of plan?.blocks || []) {
    if (maskParameterNames.has(block.parameter_id)) continue;
    if (block.value && typeof block.value === "object" && block.value.fields)
      Object.assign(fields, block.value.fields);
    else if (block.value !== null && block.value !== undefined)
      fields[block.parameter_id] = {
        parameter_id: block.parameter_id, value: block.value,
        unit: block.value_unit || block.unit, raw_words: block.raw_words,
        address: block.start_address, semantic_status: block.semantic_status,
      };
  }
  return fields;
}
function diagnosticValue(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number" && !Number.isInteger(value))
    return String(Number(value.toPrecision(6)));
  return String(value);
}
function freshnessOf(plan) {
  const age = plan?.age_seconds, interval = plan?.interval_s;
  if (age == null) return {state: "unknown", label: "age unavailable",
    detail: "No completed observation timestamp is stored."};
  if (interval == null) return {state: "unknown", label: `${age.toFixed(0)} s old`,
    detail: "No target acquisition interval is stored for this plan."};
  if (plan.stale) return {state: "stale", label: `${age.toFixed(0)} s old · stale`,
    detail: `Age ${age.toFixed(0)} s exceeds twice the ${interval} s target interval.`};
  if (plan.overdue) return {state: "overdue", label: `${age.toFixed(0)} s old · overdue`,
    detail: `Age ${age.toFixed(0)} s exceeds the ${interval} s target interval; the stored observation remains usable evidence.`};
  return {state: "current", label: `${age.toFixed(0)} s old · current`,
    detail: `Age ${age.toFixed(0)} s is within the ${interval} s target interval.`};
}
function acquisitionStateText(plan) {
  if (!plan) return "No diagnostic snapshot of this plan is stored.";
  const attempt = plan.latest_attempt;
  if (plan.in_progress && attempt) {
    return `Acquisition in progress since ${attempt.started_at} · ` +
      `${attempt.blocks_recorded} block(s) recorded so far. The values below are the ` +
      "most recent completed observation, not the running attempt.";
  }
  if (attempt && plan.snapshot && attempt.snapshot_id !== plan.snapshot.snapshot_id)
    return `The latest attempt finished as ${attempt.status} at ` +
      `${attempt.completed_at || "an unrecorded time"}. Values below are the most recent ` +
      "completed observation, not the latest attempt.";
  return plan.snapshot ? `Latest completed observation · ${plan.evidence_status}` :
    "No completed observation is stored.";
}
function diagnosticEvidenceCard(plan, title) {
  const snapshot = plan?.snapshot || {};
  const freshness = freshnessOf(plan);
  const values = {
    Plan: plan?.description || title,
    Observation: snapshot.snapshot_id || "Not acquired",
    Observed: snapshot.completed_at || snapshot.started_at || "Not acquired",
    "Observation status": plan?.evidence_status || "Not acquired",
    Age: freshness.label,
    "Target interval": plan?.interval_s == null ? "—" : `${plan.interval_s} s`,
    Freshness: freshness.detail,
    "Acquisition state": acquisitionStateText(plan),
    "Last successful block": plan?.last_success_at || "Not acquired",
    "Last failed attempt": plan?.last_failure
      ? `${plan.last_failure.parameter_id} · ${plan.last_failure.outcome} · ` +
        `${plan.last_failure.error || "no error"} · ${plan.last_failure.response_received_at || ""}`
      : "None recorded",
    "Catalogue/decoder": snapshot.catalogue_id
      ? `${snapshot.catalogue_id}@${snapshot.catalogue_version} · ${snapshot.decoder_version}`
      : "Not acquired",
    "Firmware applicability": snapshot.compatibility_status || "Unknown",
  };
  return card(title, values);
}
function coverageValue(coverage) {
  if (!coverage) return "Unavailable";
  const parts = [`${coverage.acquired_words}/${coverage.supported_words} supported words read`];
  if (coverage.unsupported_words)
    parts.push(`${coverage.unsupported_words} unsupported by capability mask`);
  if (coverage.unread_words) parts.push(`${coverage.unread_words} supported but unread`);
  if (!coverage.capability_known) parts.push("capability mask unavailable");
  return parts.join(" · ");
}
function diagnosticCoverageTable(plan) {
  const coverage = plan?.coverage;
  if (!coverage || !coverage.blocks?.length) return null;
  const table = document.createElement("table");
  table.className = "raw-table diagnostic-coverage-table";
  const head = document.createElement("tr");
  for (const label of ["Reviewed range", "Reviewed", "Supported", "Read",
    "Unsupported", "State"]) {
    const th = document.createElement("th"); th.textContent = label; head.append(th);
  }
  table.append(head);
  for (const block of coverage.blocks) {
    const tr = document.createElement("tr");
    for (const value of [
      `0x${Number(block.address).toString(16).toUpperCase().padStart(4, "0")}/${block.count}`,
      block.count, block.supported_count, block.acquired_count,
      block.unsupported_count,
      block.state.replaceAll("_", " ")]) {
      const td = document.createElement("td"); td.textContent = String(value); tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
function technicalTable(plan) {
  const table = document.createElement("table");
  table.className = "raw-table";
  const head = document.createElement("tr");
  for (const label of ["Parameter", "Decoded value", "Unit", "Raw words",
    "Address", "Semantic status"]) {
    const th = document.createElement("th"); th.textContent = label; head.append(th);
  }
  table.append(head);
  for (const field of Object.values(diagnosticFields(plan))) {
    const tr = document.createElement("tr");
    for (const value of [field.parameter_id, diagnosticValue(field.value),
      field.unit || "—", JSON.stringify(field.raw_words),
      field.address == null ? "—" :
        `0x${Number(field.address).toString(16).toUpperCase().padStart(4, "0")}`,
      field.semantic_status || "documented_unverified"]) {
      const td = document.createElement("td"); td.textContent = String(value ?? "—"); tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
function blockEvidence(plan) {
  const container = document.createElement("div");
  for (const block of plan?.blocks || []) {
    const details = document.createElement("details");
    details.className = "diagnostic-block";
    const summary = document.createElement("summary");
    summary.textContent = `${block.parameter_id} · 0x${Number(block.start_address)
      .toString(16).toUpperCase()} · ${block.register_count} word(s) · ${block.outcome}`;
    details.append(summary);
    details.append(card("Block evidence", {
      snapshot_id: plan.snapshot?.snapshot_id,
      communication: block.outcome, error: block.error,
      request_at: block.request_started_at, response_at: block.response_received_at,
      latency_ms: block.latency_ms, raw_words: JSON.stringify(block.raw_words),
      decode_outcome: block.decode_outcome, decode_error: block.decode_error,
      storage_outcome: block.storage_outcome,
      semantic_status: block.semantic_status, decoder_version: block.value_decoder_version,
    }));
    container.append(details);
  }
  return container;
}
function diagnosticSummaryTable(plan) {
  const fields = diagnosticFields(plan);
  const table = document.createElement("table");
  table.className = "raw-table diagnostic-summary-table";
  const head = document.createElement("tr");
  for (const label of ["Measurement", "Value", "Unit", "Status"]) {
    const th = document.createElement("th"); th.textContent = label; head.append(th);
  }
  table.append(head);
  for (const [name, field] of Object.entries(fields)) {
    const unresolved = unresolvedUnitFields[name];
    const tr = document.createElement("tr");
    const label = diagnosticFieldLabels[name] ||
      name.replaceAll("_", " ").replace(/^./, character => character.toUpperCase());
    const cells = [
      label,
      unresolved ? `raw ${diagnosticValue(field.value)}` : diagnosticValue(field.value),
      unresolved ? "unresolved" : (field.unit || "—"),
      unresolved ? "unit unresolved" : (field.semantic_status || "documented_unverified"),
    ];
    for (const value of cells) {
      const td = document.createElement("td"); td.textContent = String(value);
      tr.append(td);
    }
    if (unresolved) tr.title = unresolved.detail;
    table.append(tr);
  }
  return table;
}
function earlierBlockObservations(plan) {
  const evidence = new Map((plan?.blocks || []).map(block => [block.parameter_id, block.outcome]));
  const entries = [];
  for (const [name, observation] of Object.entries(plan?.latest_field_observations || {})) {
    if (maskParameterNames.has(name)) continue;
    if (evidence.get(name) === "success") continue;
    entries.push([name, observation]);
  }
  return entries;
}
function earlierObservationCard(plan) {
  const entries = earlierBlockObservations(plan);
  if (!entries.length) return null;
  return card("Earlier successful block observations · not part of the displayed snapshot", Object.fromEntries(
    entries.map(([name, observation]) => [name,
      `${observation.response_received_at} · ${observation.snapshot_status}` +
      `${observation.outcome ? ` · ${observation.outcome}` : ""} · ` +
      `raw ${JSON.stringify(observation.raw_words)}`])));
}
function diagnosticInterpretations(plan) {
  const entries = [];
  for (const block of plan?.blocks || [])
    for (const [field, candidate] of Object.entries(block.interpretations || {}))
      entries.push({field, candidate, block});
  return entries;
}
function diagnosticPlanCard(title, plan, note, state) {
  const section = document.createElement("section");
  section.className = "evidence-card diagnostic-plan";
  const heading = document.createElement("h3"); heading.textContent = title;
  section.append(heading);
  if (!plan) {
    section.append(card("Stored diagnostic evidence", {
      status: "Not acquired",
      acquisition_state: state || "No completed diagnostic snapshot is stored.",
      note: note || "No completed diagnostic snapshot is stored."}));
    return section;
  }
  section.append(diagnosticEvidenceCard(plan, "Observation state"));
  section.append(card("Coverage · reviewed, supported and read words", {
    State: (plan.coverage?.state || "unknown").replaceAll("_", " "),
    Words: coverageValue(plan.coverage),
    "Capability mask observed": plan.coverage?.mask_observed_at || "Not observed",
  }));
  const coverageTable = diagnosticCoverageTable(plan);
  if (coverageTable) {
    const details = document.createElement("details");
    details.append(Object.assign(document.createElement("summary"),
      {textContent: "Capability coverage by reviewed range"}));
    details.append(coverageTable);
    section.append(details);
  }
  const fields = diagnosticFields(plan);
  if (Object.keys(fields).length) {
    section.append(card("Measurement summary", {
      Source: "Inverter diagnostic snapshot · documented candidates",
      Note: note || "Values are documented candidates, not independently validated measurements.",
    }));
    const summary = diagnosticSummaryTable(plan);
    summary.classList.add("diagnostic-level-a");
    section.append(summary);
    for (const [name, definition] of Object.entries(unresolvedUnitFields))
      if (fields[name]) section.append(card(`Unit unresolved · ${diagnosticFieldLabels[name] || name}`, {
        Observed: `raw ${diagnosticValue(fields[name].value)}`,
        Reason: definition.reason, Detail: definition.detail,
      }));
    for (const {field, candidate} of diagnosticInterpretations(plan))
      section.append(card(`Observed interpretation · ${field}`, {
        Candidate: `${candidate.value} · ${candidate.unit}`,
        Status: candidate.status.replaceAll("_", " "),
        Evidence: candidate.evidence,
        "Documented definition retained": candidate.documented_definition,
        Decoder: candidate.decoder_version,
        Timezone: candidate.timezone,
        Note: "Candidate only: the original catalogue definition and raw words remain unchanged.",
      }));
  } else {
    section.append(card("Measurement summary", {
      status: "No decoded measurement in the completed observation.",
    }));
  }
  const earlier = earlierObservationCard(plan);
  if (earlier) section.append(earlier);
  const technical = document.createElement("details");
  technical.className = "diagnostic-technical";
  const summary = document.createElement("summary");
  summary.textContent = "Technical register evidence · addresses, words, catalogue and decoder";
  technical.append(summary);
  if (Object.keys(fields).length) technical.append(technicalTable(plan));
  technical.append(blockEvidence(plan));
  section.append(technical);
  return section;
}
function touRawEvidenceTable(plan) {
  const table = document.createElement("table");
  table.className = "raw-table diagnostic-tou-raw-table";
  const head = document.createElement("tr");
  for (const label of ["Block", "Address", "Raw U16", "Hex", "Outcome", "Observed"]) {
    const th = document.createElement("th");
    th.textContent = label;
    head.append(th);
  }
  table.append(head);
  for (const block of plan?.blocks || []) {
    if (!Array.isArray(block.raw_words)) continue;
    block.raw_words.forEach((word, index) => {
      const address = Number(block.start_address) + index;
      const tr = document.createElement("tr");
      for (const value of [
        block.parameter_id,
        `0x${address.toString(16).toUpperCase().padStart(4, "0")}`,
        word,
        `0x${Number(word).toString(16).toUpperCase().padStart(4, "0")}`,
        block.outcome || "—",
        block.response_received_at || "—",
      ]) {
        const td = document.createElement("td");
        td.textContent = String(value);
        tr.append(td);
      }
      table.append(tr);
    });
  }
  return table;
}
function touCandidateTable(decoding) {
  const table = document.createElement("table");
  table.className = "raw-table diagnostic-tou-candidate-table";
  const head = document.createElement("tr");
  for (const label of ["Address", "Raw U16", "Hex", "Definition",
    "Candidate / interpretation", "Status"]) {
    const th = document.createElement("th");
    th.textContent = label;
    head.append(th);
  }
  table.append(head);
  for (const field of decoding?.fields || []) {
    const tr = document.createElement("tr");
    if (field.detail) tr.title = field.detail;
    const candidate = field.candidate
      ? `${field.candidate}${field.unit && field.unit !== "raw" ? ` [${field.unit}]` : ""}`
      : "—";
    for (const value of [
      field.address_hex || `0x${Number(field.address).toString(16).toUpperCase().padStart(4, "0")}`,
      field.raw_u16,
      field.hex,
      field.definition,
      candidate,
      field.status_label || field.status || "—",
    ]) {
      const td = document.createElement("td");
      td.textContent = String(value ?? "—");
      tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
function touTimedPeakCard(plan, state) {
  const section = document.createElement("section");
  section.className = "evidence-card diagnostic-plan diagnostic-tou-timed-peak";
  const heading = document.createElement("h3");
  heading.textContent = "Time-of-Use, timed operation & Peak Shaving · read-only diagnostics";
  section.append(heading);
  if (!plan) {
    section.append(card("Stored diagnostic evidence", {
      status: "Not acquired",
      acquisition_state: state || "No completed diagnostic snapshot is stored.",
      note: "Mask-gated read-only FC03 plan; no writes or mode changes.",
    }));
    return section;
  }
  section.append(diagnosticEvidenceCard(plan, "Observation state"));
  section.append(card("Coverage · reviewed, supported and read words", {
    State: (plan.coverage?.state || "unknown").replaceAll("_", " "),
    Words: coverageValue(plan.coverage),
    "Capability mask observed": plan.coverage?.mask_observed_at || "Not observed",
  }));
  const coverageTable = diagnosticCoverageTable(plan);
  if (coverageTable) {
    const details = document.createElement("details");
    details.append(Object.assign(document.createElement("summary"),
      {textContent: "Capability coverage by reviewed range"}));
    details.append(coverageTable);
    section.append(details);
  }
  const decodedBlocks = (plan.blocks || []).filter(block =>
    block.outcome === "success" && block.value &&
    typeof block.value === "object" && block.value.candidate_decoding);
  if (!decodedBlocks.length) {
    section.append(card("Candidate decoding", {
      status: "No decoded TOU/timed/Peak interpreting evidence in this snapshot.",
      note: "Raw blocks remain available in the technical register evidence section.",
    }));
  }
  for (const block of decodedBlocks) {
    const decoding = block.value.candidate_decoding;
    section.append(card(`Candidate interpretations · 0x${Number(block.start_address)
      .toString(16).toUpperCase().padStart(4, "0")}/${block.register_count}`, {
      Decoder: decoding.decoder_version,
      Status: decoding.status_label,
      Note: decoding.note,
    }));
    section.append(touCandidateTable(decoding));
  }
  section.append(card("Mask-unsupported Peak Shaving registers", {
    "0x1134/1": "Grid-charge enable · capability mask unsupported on both devices; not requested",
    "0x1135/1": "Backup SOC limit · capability mask unsupported on both devices; not requested",
    Policy: "Mask-gated FC03 read-only evidence. Candidate byte/pair encodings are not manufacturer-verified definitions; no writes, selector writes or mode changes are implemented.",
  }));
  const technical = document.createElement("details");
  technical.className = "diagnostic-technical";
  technical.append(Object.assign(document.createElement("summary"),
    {textContent: "Raw register evidence · addresses, words, mask and provenance"}));
  technical.append(touRawEvidenceTable(plan));
  technical.append(blockEvidence(plan));
  section.append(technical);
  return section;
}
function faultPlanParts(plan) {
  const parts = {active: [], unknown: [], acquiredWords: 0, inactive: 0,
    blocks: [], maskWords: [], unsupported: []};
  for (const block of plan?.blocks || []) {
    if (block.outcome === "success" && typeof block.value === "object" && block.value?.faults) {
      const value = block.value;
      parts.active.push(...(value.faults.active || []));
      parts.unknown.push(...(value.faults.unknown_active || []));
      parts.inactive += value.faults.inactive_documented || 0;
      parts.acquiredWords += block.register_count;
      parts.blocks.push(block);
    }
  }
  for (const entry of plan?.coverage?.blocks || []) {
    if (entry.unsupported_count)
      parts.unsupported.push(entry);
  }
  return parts;
}
function faultPlanCard(plan, state) {
  const section = document.createElement("section");
  section.className = "evidence-card diagnostic-plan";
  const heading = document.createElement("h3"); heading.textContent = "Inverter fault and status words";
  section.append(heading);
  if (!plan) {
    section.append(card("Fault evidence", {
      status: "Not acquired",
      acquisition_state: state || "No completed diagnostic snapshot is stored.",
      note: "A missing fault snapshot is not evidence that the inverter is fault-free."}));
    return section;
  }
  const parts = faultPlanParts(plan);
  const coverage = plan.coverage || {};
  section.append(diagnosticEvidenceCard(plan, "Fault observation state"));
  section.append(card("Fault coverage · evaluated words only", {
    "Words read": parts.acquiredWords,
    Coverage: coverageValue(coverage),
    "Fault map": parts.blocks.find(block => block.value?.fault_map_version)
      ?.value.fault_map_version || "Not available in this observation",
    "Block coverage state": (coverage.state || "unknown").replaceAll("_", " "),
  }));
  if (!parts.acquiredWords) {
    section.append(card("Fault state", {
      status: "Not evaluated",
      note: "No fault word has been read in the displayed observation, so no active, " +
        "inactive or fault-free statement is made.",
      "Acquisition state": acquisitionStateText(plan),
    }));
  } else {
    section.append(card("Fault word evaluation", {
      "Active documented bits": parts.active.length,
      "Inactive documented bits": parts.inactive,
      "Unknown active bits": parts.unknown.length,
      "Unsupported fault words": coverage.unsupported_words || 0,
      "Unread supported words": coverage.unread_words || 0,
      Status: parts.active.length ? "Active documented bits present" :
        "No active documented bit in the words that were read",
      Limitation: "Zero active bits is not a fault-free or meter-healthy claim. " +
        "Unsupported and unread words remain unobserved.",
    }));
    if (parts.active.length) {
      section.append(card("Active documented fault bits", Object.fromEntries(
        parts.active.map(fault => [`Fault ${fault.fault_number} · ${fault.name}`,
          `${fault.description || ""} · 0x${Number(fault.address).toString(16)
            .toUpperCase()} bit ${fault.bit}`]))));
    }
    if (parts.unknown.length) {
      section.append(card("Unknown active bits", Object.fromEntries(
        parts.unknown.map(fault => [`0x${Number(fault.address).toString(16).toUpperCase()} bit ${fault.bit}`,
          `uninterpreted fault number ${fault.fault_number}`]))));
    }
  }
  if (parts.unsupported.length) {
    section.append(card("Unsupported fault words · capability mask", Object.fromEntries(
      parts.unsupported.map(entry => [
        `0x${Number(entry.address).toString(16).toUpperCase()}/${entry.count}`,
        `${entry.unsupported_count} word(s) declared unsupported; not requested and not a measured zero`]))));
  }
  if (coverage.unread_words) {
    section.append(card("Unread supported fault words", {
      words: coverage.unread_words,
      note: "Supported by the capability mask but not present in this observation. " +
        "They are not displayed as zero.",
    }));
  }
  const earlier = earlierObservationCard(plan);
  if (earlier) section.append(earlier);
  const coverageTable = diagnosticCoverageTable(plan);
  const technical = document.createElement("details");
  technical.className = "diagnostic-technical";
  technical.append(Object.assign(document.createElement("summary"),
    {textContent: "Technical fault evidence · raw words, map and provenance"}));
  if (coverageTable) technical.append(coverageTable);
  const partsTable = technicalTable(plan);
  if (partsTable.querySelectorAll("tr").length > 1) technical.append(partsTable);
  technical.append(blockEvidence(plan));
  section.append(technical);
  return section;
}
function diagnosticPolicyNote(policy) {
  if (policy === "disabled")
    return "Extended diagnostics are disabled for this device (diagnostics_policy: disabled); " +
      "no diagnostic plan is requested and no diagnostic snapshot is stored. Stored essential " +
      "measurements, identity and BMS evidence are unaffected.";
  if (policy)
    return `Extended diagnostics acquisition is configured (diagnostics_policy: ${policy}); ` +
      "no completed diagnostic snapshot is stored yet.";
  return "No completed diagnostic snapshot is stored.";
}
function renderDiagnosticSections(panels, result) {
  const payload = result?.payload;
  const plans = payload?.plans || {};
  const state = result?.error
    ? `Extended diagnostics are unavailable (${result.error}); stored essential evidence is unaffected.`
    : diagnosticPolicyNote(payload?.diagnostics_policy);
  const sections = {
    diagnostics: [
      faultPlanCard(plans.fault_status, state),
      diagnosticPlanCard("System status, temperatures, runtime and inverter clock",
        plans.system,
        "Inverter clock components do not establish a timezone or an energy-counter reset boundary.",
        state),
      ...(plans.tou_timed_peak ? [
        touTimedPeakCard(plans.tou_timed_peak, state),
      ] : []),
    ],
    internal: [diagnosticPlanCard("Extended internal electrical diagnostics", plans.internal,
      "Leakage current, DC components and bus-half values are documented candidates; 0x06CC remains the existing live DC bus.",
      state)],
    battery: [
      diagnosticPlanCard("BMS-origin real-time and protection measurements", plans.bms,
        "BMS current sign, protection-bit meanings and version formatting remain unresolved; this source never replaces inverter battery measurements.",
        state),
      diagnosticPlanCard("Battery/pack current limits", plans.battery_limits,
        "Documented pack limits; dynamic BMS authority is not established.", state),
      diagnosticPlanCard("BMS communication protocol", plans.battery_protocol,
        "Inverter-held protocol selection; code 11 is documented as BTS 5K.", state),
    ],
    pcc: [diagnosticPlanCard("Digital PCC context · sample mode and CT ratio", plans.pcc_source,
      "0x1060 is inverter configuration, not physical meter presence or communication. 0x1062 is a configured CT ratio, not proof of the installed CT.",
      state)],
  };
  for (const [key, nodes] of Object.entries(sections))
    for (const node of nodes) panels[key].append(node);
  panels.diagnostics.append(card("PCC power deviation calibration", {
    Register: "0x1069",
    Status: "Documented in SOFAR G3 V1.22, but declared unsupported by both current device masks",
    Action: "Not requested; no PCC correction is applied",
  }));
  const totalBattery = payload?.battery_total_power_candidate;
  panels.battery.append(card("Total battery power · signed candidate", totalBattery ? {
    "Raw word": totalBattery.raw_word,
    "Signed I16 candidate": totalBattery.signed_i16_candidate,
    "Scaled candidate": `${totalBattery.scaled_value_candidate} ${totalBattery.unit}`,
    Status: totalBattery.status,
    "Sign convention": totalBattery.sign_status,
    "Decoder": totalBattery.decoder_version,
    Source: totalBattery.source,
    Observed: totalBattery.observed_at,
    Note: "The stored raw definition remains unchanged; this is a separate versioned interpretation.",
  } : {
    status: result?.error ? "Extended diagnostics response unavailable"
      : "No stored raw 0x0667 observation",
    acquisition_state: result?.error ? state : "No diagnostic acquisition is required for this candidate.",
  }));
  const fault = plans.fault_status;
  const parts = fault ? faultPlanParts(fault) : null;
  panels.overview.append(card("Fault summary · stored diagnostic evidence", {
    "Active documented bits": parts && parts.acquiredWords ? parts.active.length : "Not evaluated",
    "Words read": parts ? parts.acquiredWords : "None",
    "Fault observation": fault?.snapshot?.completed_at || "Not acquired",
    "Observation age": fault ? freshnessOf(fault).label : "—",
    "Acquisition state": fault ? acquisitionStateText(fault) : state,
    Limitation: "Absence of an acquired fault bit is not a fault-free or meter-healthy claim.",
  }));
}
async function loadAuxiliary(name, deviceId, token) {
  lastSettings = null;
  updateSettingsActions();
  setActionFeedback("settings-action-feedback", "");
  const listing = await auxiliarySnapshots(deviceId);
  if (superseded(token, deviceId)) return;
  const snapshots = listing.snapshots.filter(snapshot =>
    snapshot.kind !== "device_metadata" && !snapshot.kind.startsWith("diagnostics_"));
  const latest = snapshots[0] ? await auxiliarySnapshot(deviceId, snapshots[0].snapshot_id) : null;
  if (superseded(token, deviceId)) return;
  lastSettings = latest;
  updateSettingsActions();
  const target = body(name);
  target.replaceChildren(card("Stored snapshot status · no device request", {
    device_id: deviceId, last_snapshot: latest?.snapshot.completed_at,
    physical_reads_from_browser: "None", available_snapshots: snapshots.length,
    successful_parameters: latest?.blocks.filter(b => b.outcome === "success").length ?? 0,
    unacquired_or_failed: latest?.blocks.filter(b => b.outcome !== "success").length ?? 0,
    firmware_applicability: latest?.snapshot.compatibility_status || "Unknown",
  }));
  if (name === "energy-counters") {
    try {
      const extended = await extendedDiagnostics(deviceId);
      if (superseded(token, deviceId)) return;
      target.append(diagnosticPlanCard(
        "Device-reported energy statistics · independent of sample integration",
        extended.plans?.energy,
        "Daily reset boundaries, rollover and counter continuity remain unresolved. These counters never replace the existing sample-integrated energy."));
    } catch (error) {
      target.append(card("Device-reported energy statistics unavailable", {status: error.message}));
    }
  }
  if (name === "settings" && comparisonMode) {
    comparisonData = await auxiliaryComparison();
    if (superseded(token, deviceId)) return;
    lastSettings = comparisonData;
    updateSettingsActions();
    const filter = document.getElementById("settings-filter").value;
    const table = document.createElement("table");
    table.className = "raw-table comparison-table";
    const head = document.createElement("tr");
    for (const label of ["Parameter", ...comparisonData.devices.map(id => deviceNames.get(id) || id),
      "Comparison"]) {
      const th = document.createElement("th"); th.textContent = label; head.append(th);
    }
    table.append(head);
    for (const p of comparisonData.parameters) {
      if (p.parameter_id.includes("serial")) continue;
      if (filter !== "all" && !(
        p.comparison === filter ||
        filter === "observed_raw" && p.observed_raw_relation === "different_original_words" ||
        filter === "unavailable" && ["unavailable", "not_acquired"].includes(p.comparison) ||
        filter === "regulation" && ["phase_regulation", "grid_export",
          "reactive_power", "energy_management"].includes(p.category) ||
        filter === "battery" && p.category.includes("battery") ||
        filter === "firmware" && p.category.includes("firmware"))) continue;
      const tr = document.createElement("tr");
      for (const value of [p.parameter_id, auxText(p[comparisonData.devices[0]]),
        auxText(p[comparisonData.devices[1]]),
          `${p.comparison.replaceAll("_", " ")} · ` +
          `${p.observed_raw_relation?.replaceAll("_", " ") || "No raw comparison"}`]) {
        const cell = document.createElement("td"); cell.textContent = value; tr.append(cell);
      }
      table.append(tr);
      for (const id of comparisonData.devices) if (p[id]) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = `${p.parameter_id} · ${deviceNames.get(id) || id} · Original data`;
        details.append(summary, auxEvidence(p[id], p[id]));
        const td = document.createElement("td"); td.colSpan = 4; td.append(details);
        const evidenceRow = document.createElement("tr");
        evidenceRow.append(td); table.append(evidenceRow);
      }
    }
    target.append(card("Comparison · firmware applicability unknown", {
      confirmed_differences: comparisonData.parameters.filter(p => p.comparison === "different").length,
      note: "Raw differences are not confirmed configuration differences. No live request.",
    }), table);
    return;
  }
  if (!latest) return;
  const choose = document.createElement("select");
  choose.setAttribute("aria-label", "Historical auxiliary snapshot");
  for (const snap of snapshots) {
    const option = document.createElement("option");
    option.value = snap.snapshot_id;
    option.textContent = `${snap.started_at} · ${snap.kind}`;
    choose.append(option);
  }
  target.append(choose);
  async function render(snapshot) {
    target.querySelectorAll(".aux-group").forEach(element => element.remove());
    target.querySelectorAll(".aux-increment").forEach(element => element.remove());
    const groups = new Map();
    for (const block of snapshot.blocks.filter(b => name === "settings" ?
      !b.parameter_id.endsWith("_daily") && !b.parameter_id.includes("serial") :
      b.parameter_id.endsWith("_daily"))) {
      const category = name === "settings" ?
        block.parameter_id.includes("mask") ? "Protocol Capabilities" :
        block.parameter_id.includes("parallel") || block.parameter_id.includes("unbalanced") ?
          "Phase Regulation" : block.parameter_id.includes("energy_storage") ?
          "Energy Management" : "Grid and Export Control" : "Measured Daily Counters";
      if (!groups.has(category)) {
        const details = document.createElement("details");
        details.className = "aux-group";
        details.open = true;
        const title = document.createElement("summary"); title.textContent = category;
        details.append(title); target.append(details); groups.set(category, details);
      }
      const details = document.createElement("details");
      const title = document.createElement("summary");
      title.textContent = `${block.parameter_id} · ${auxText(block)}`;
      details.append(title, auxEvidence(block, snapshot.snapshot));
      groups.get(category).append(details);
    }
    if (!groups.size) target.append(card("No stored counter readings", {
      note: "No counters are synthesized from power integration."}));
    if (name !== "energy-counters") return;
    const index = snapshots.findIndex(s => s.snapshot_id === snapshot.snapshot.snapshot_id);
    const previous = snapshots.slice(index + 1).find(s =>
      s.catalogue_id === snapshot.snapshot.catalogue_id &&
      s.catalogue_version === snapshot.snapshot.catalogue_version);
    if (!previous) return;
    const increments = await auxiliaryCounterIncrements(
      deviceId, previous.snapshot_id, snapshot.snapshot.snapshot_id);
    if (superseded(token, deviceId) || ![...choose.options].some(o => o.selected) ||
        choose.value !== snapshot.snapshot.snapshot_id) return;
    for (const observation of increments.increments) {
      const increment = card(`Counter interval · ${observation.parameter_id}`, {
        start_counter: `${observation.start_value} ${observation.unit}`,
        end_counter: `${observation.end_value} ${observation.unit}`,
        backend_calculated_difference: observation.difference,
        state: observation.state, unit: observation.unit,
        start_observed_at: observation.start_observed_at,
        end_observed_at: observation.end_observed_at,
        actual_duration_seconds: observation.duration_seconds,
        source_block_ids: `${observation.start_block_id} → ${observation.end_block_id}`,
      });
      increment.classList.add("aux-increment");
      target.append(increment);
    }
  }
  await render(latest);
  choose.addEventListener("change", async () => {
    const selected = await auxiliarySnapshot(deviceId, choose.value);
    if (currentDevice?.id === deviceId && choose.isConnected) await render(selected);
  });
}
async function loadDrawer(name, deviceId, cycleId) {
  if (!["settings", "energy-counters", "device", "export"].includes(name)) {
    lastDrawerContextAt = Date.now();
    lastDrawerContextCycle = cycleId;
  }
  // Only a newer drawer render or a device change supersedes this render.
  const token = ++drawerRender;
  if (name === "meter") {
    await loadMeterDrawer(deviceId);
    return;
  }
  if (name === "device") {
    const host = body(name);
    host.replaceChildren();
    const tabDefinitions = [
      ["overview", "Overview"], ["diagnostics", "Faults & status"],
      ["internal", "Internal measurements"], ["battery", "Battery / BMS"],
      ["pcc", "PCC & meter"], ["identity", "Firmware & identity"],
      ["raw", "Raw evidence"],
    ];
    const tabBar = document.createElement("div");
    tabBar.className = "drawer-tabs";
    tabBar.setAttribute("role", "tablist");
    const panels = {};
    const tabButtons = [];
    for (const [key, title] of tabDefinitions) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = title;
      button.dataset.deviceTab = key;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", "false");
      tabBar.append(button);
      tabButtons.push(button);
      const panel = document.createElement("section");
      panel.className = "device-panel";
      panel.dataset.devicePanel = key;
      panel.setAttribute("role", "tabpanel");
      panel.hidden = key !== "overview";
      panels[key] = panel;
      host.append(panel);
    }
    host.prepend(tabBar);
    function activateTab(key) {
      // An unknown identifier must never hide every panel; fall back to the
      // first tab so stored content stays reachable.
      if (!panels[key]) key = tabDefinitions[0][0];
      for (const button of tabButtons) {
        const active = button.dataset.deviceTab === key;
        button.setAttribute("aria-selected", String(active));
        button.classList.toggle("is-active", active);
      }
      for (const [panelKey, panel] of Object.entries(panels))
        panel.hidden = panelKey !== key;
    }
    tabBar.addEventListener("click", event => {
      const button = event.target.closest("[data-device-tab]");
      if (button) activateTab(button.dataset.deviceTab);
    });
    activateTab("overview");
    const cycleCard = card("Latest completed cycle", {
      cycle_id: cycleId || "No completed cycle",
      device_id: deviceId,
    });
    cycleCard.classList.add("current-cycle");
    panels.overview.append(cycleCard);
    panels.overview.append(card("Configured device · local reference", {
      id: currentDevice?.id, name: currentDevice?.name,
      model: currentDevice?.model, firmware: currentDevice?.firmware,
      ...transportSummary(currentDevice),
      poll_interval: currentDevice?.poll_interval,
      catalogue: currentDevice?.catalogue,
      configured_battery_capacity_kwh: currentDevice?.battery_capacity_kwh,
      installation_description: currentDevice?.installation_description,
      note: "Engineering summary first; detailed raw evidence is in the Raw evidence tab.",
    }));
    panels.overview.append(communicationCard(currentDevice?.communication, currentDevice));
    let snapshot = null;
    try {
      snapshot = await latestSnapshot(deviceId);
      if (superseded(token, deviceId)) return;
      const internal = snapshot.internal || {};
      const state = internal.state || {};
      const bus = internal.dc_bus || {};
      const stateMeasurement = state.measurement;
      const busMeasurement = bus.measurement;
      const observation = (item, unit) => item?.measurement == null ?
        `${item?.status_label || "No stored observation"} · ${item?.note || ""}` :
        `${Number(item.measurement.value.toPrecision(8))} ${unit} · ` +
        `${item.status_label} · observed ${item.observed_at} · ` +
        `age ${item.age_seconds == null ? "—" : `${item.age_seconds.toFixed(1)} s`} · ` +
        `${item.in_latest_cycle ? "latest cycle" : "previous observation"}`;
      const internalCard = card("Internal measurements · independent latest-success evidence", {
        "Operating state": observation(state, "code"),
        "State interpretation": state.interpretation || "No documented interpretation available",
        "State in latest cycle": state.in_latest_cycle ? "Yes" : "No",
        "State raw words": stateMeasurement ?
          `${JSON.stringify(stateMeasurement.raw_words)} · ${stateMeasurement.catalogue_id}/${stateMeasurement.catalogue_version} · ${stateMeasurement.decoder_version} · ${stateMeasurement.semantic_status}/${stateMeasurement.validation_status}` :
          "Not acquired",
        "DC bus voltage": observation(bus, "V"),
        "DC bus in latest cycle": bus.in_latest_cycle ? "Yes" : "No",
        "DC bus raw words": busMeasurement ?
          `${JSON.stringify(busMeasurement.raw_words)} · ${busMeasurement.catalogue_id}/${busMeasurement.catalogue_version} · ${busMeasurement.decoder_version} · ${busMeasurement.semantic_status}/${busMeasurement.validation_status} · ${busMeasurement.response_received_at}` :
          "Not acquired",
        "DC bus capability": `${bus.capability || "not acquired"}${bus.capability_supported === true ? " · bit 12 set" : ""}`,
        "Internal mask words": bus.mask_words ? JSON.stringify(bus.mask_words) : "Not acquired",
        "Mask observed": bus.mask_observed_at || "Not acquired",
        "Target intervals": `DC bus ${bus.target_interval_s ?? "—"} s · state ${state.target_interval_s ?? "—"} s`,
        "Fresh / stale thresholds": `fresh ≤ ${bus.fresh_after_s ?? "—"} s · stale > ${bus.stale_after_s ?? "—"} s`,
        "Latest internal request": bus.latest_block ?
          `${bus.latest_block.outcome || "unknown"} · ${bus.latest_block.error || "no error"} · ${bus.latest_block.request_started_at || bus.latest_block.response_received_at || ""}` :
          "No block outcome stored",
        "Limitation": internal.note || "Internal evidence is not independently physically validated",
      });
      panels.internal.append(internalCard);
      panels.overview.append(card("Internal summary · independent latest success", {
        "DC bus voltage": observation(bus, "V"),
        "Operating state": observation(state, "code"),
        "DC bus capability": `${bus.capability || "not acquired"}${bus.capability_supported === true ? " · bit 12 set" : ""}`,
        "Latest internal request": bus.latest_block ?
          `${bus.latest_block.outcome || "unknown"}${bus.latest_block.error ? ` · ${bus.latest_block.error}` : ""}` :
          "No internal request outcome",
      }));
      const internalActions = document.createElement("div");
      internalActions.className = "drawer-controls";
      for (const [field, title] of [["BUS", "DC bus history"], ["STATE", "State history"]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = title;
        button.dataset.internalHistory = field;
        internalActions.append(button);
      }
      const rawButton = document.createElement("button");
      rawButton.type = "button";
      rawButton.textContent = "Raw internal evidence";
      rawButton.addEventListener("click", () => activateTab("raw"));
      internalActions.append(rawButton);
      panels.internal.append(internalActions);
    } catch (error) {
      panels.internal.append(card("Internal measurements · stored evidence unavailable", {
        status: error.message,
      }));
    }
    const discovery = currentDevice?.discovery;
    const values = discovery?.values || {};
    const acquired = {};
    for (const [key, label] of Object.entries(identityLabels)) {
      const observation = values[key];
      acquired[label] = observation ?
        `${observation.value}${displayUnit(observation.unit)} · ${observation.stale ? "older observation" : "previous observation"} · provisional · ${observation.observed_at} · ${hexWord(observation.register)}` :
        "Not acquired";
    }
    acquired["Inverter manufacturer"] = "Not acquired";
    acquired["Inverter model"] = "Not acquired";
    acquired["Logger firmware"] = "Not acquired";
    acquired["Inverter serial"] = discovery?.serial_observed ?
      "Observed · withheld from browser" : "Not acquired";
    acquired["Serial reference agreement"] = discovery?.serial_matches_config === null ?
      "Not compared" : discovery.serial_matches_config ? "Agrees" : "Disagrees";
    acquired["Last discovery attempt"] = discovery?.last_attempt_at || "Not attempted";
    panels.identity.append(card("Inverter observations · awaiting independent validation", acquired));

    const battery = {};
    for (const [key, label] of Object.entries(batteryLabels)) {
      const observation = values[key];
      let shown = observation?.value, note = "";
      if (observation) {
        if (key === "bms_alarms") {
          const bits = setBitList(shown);
          shown = `${hexWord(shown, 8)} · ${bits.length ?
            `bit${bits.length === 1 ? "" : "s"} ${bits.join(", ")} set` : "no set bits"}`;
          note = "bit meanings unresolved";
        } else if (key === "bms_pack_layout") {
          const layout = packLayoutText(shown);
          shown = layout.value; note = layout.detail;
        } else if (key === "bms_cell_type" || key === "battery_config_cell_type") {
          note = `original code ${shown}`; shown = "Unresolved";
        } else if (key === "bms_version") {
          shown = `Code ${shown}`; note = "encoding unresolved";
        } else if (key === "bms_online_groups") {
          const groups = onlineGroups(shown);
          shown = `${hexWord(shown)} · ${groups?.length ?
            `group${groups.length === 1 ? "" : "s"} ${groups.join(", ")}` : "none reported"}`;
          note = "bitmap, not a module count";
        }
      }
      battery[label] = observation ?
        `${shown}${displayUnit(observation.unit)} · ${observation.stale ? "older observation" : "provisional"} · ${observation.observed_at} · ${hexWord(observation.register)}${note ? ` · ${note}` : ""}` :
        "Not acquired";
    }
    const capacity = currentDevice?.battery_capacity_inferred;
    const freshness = capacity?.freshness || {};
    const capacityState = {current: "current", last_known: "last known",
      stale: "stale"}[freshness.state] || "unresolved";
    battery["Nominal energy · calculated candidate"] = capacity ?
      `${capacity.nominal_kwh} kWh · ${capacityState}${
        freshness.refresh === "interrupted" ? " · refresh interrupted" : ""} · ${
        capacity.method}` : "Not established from a validated register";
    battery["Usable energy"] = "Not established";
    const pack = currentDevice?.battery_pack;
    if (pack?.served_pack) {
      const served = pack.served_pack;
      battery["Served battery pack"] = pack.state === "identified" ?
        `Group ${served.group_number} · pack ${served.pack_number} (${hexWord(served.raw)})` :
        pack.state === "changed" ?
          `Changed during read (${hexWord(served.before)} → ${hexWord(served.after)})` :
          pack.state === "values_unresolved" ?
            `Group ${served.group_number} · pack ${served.pack_number}; values unresolved (${pack.consistency})` :
            `Unconfirmed (${hexWord(served.raw)})`;
      for (const [key, label, unit] of [
        ["bms_pack_remaining_ah", "Pack remaining charge", "Ah"],
        ["bms_pack_full_ah", "Pack full-charge capacity", "Ah"],
        ["bms_pack_cycles", "Pack cycles", "cycles"],
      ]) {
        const observation = pack.values?.[key];
        if (observation) battery[label] =
          `${observation.value} ${unit} · ${observation.observed_at} · ${hexWord(observation.register)}`;
      }
    }
    panels.battery.append(card("Battery observations · equipment-reported candidates", battery));

    const pcc = currentDevice?.pcc_source;
    if (pcc) {
      panels.pcc.append(card("PCC measurement source · stored observation", {
        "Sample mode": `${pcc.mode} · ${pcc.label}`,
        "Register": `0x${pcc.register.toString(16).toUpperCase()}`,
        "Physical meter": "Not inferred from this register; operator reference separate",
        "Communication status": "No positive status register; MeterCommFault may appear in Faults & status when acquired",
        "CT ratio": pcc.ct_ratio ?? "Not acquired",
        "Observed": pcc.observed_at,
        "Snapshot": pcc.snapshot_id,
        "Limitation": pcc.note,
      }));
    } else {
      panels.pcc.append(card("PCC measurement source", {
        status: "No stored PCC source observation",
      }));
    }
    // Extended diagnostics are optional. Start the request with the drawer but
    // apply it only after every stored essential section is rendered, so a
    // disabled, empty, failed or slow diagnostic response can never suppress
    // existing stored evidence.
    const diagnosticsRequest = extendedDiagnostics(deviceId).then(
      payload => ({payload}), error => ({error: error.message}));
    const meterButton = document.createElement("button");
    meterButton.type = "button";
    meterButton.textContent = "Open CHINT meter evidence";
    meterButton.addEventListener("click", () => {
      document.querySelector('button[data-open="meter"]')?.click();
    });
    const meterControls = document.createElement("div");
    meterControls.className = "drawer-controls";
    meterControls.append(meterButton);
    panels.pcc.append(meterControls);

    try {
      const listing = await auxiliarySnapshots(deviceId);
      if (superseded(token, deviceId)) return;
      if (!listing.snapshots.length) {
        panels.identity.append(card("Stored identity evidence", {
          status: "No stored auxiliary snapshots",
        }));
      } else {
        const identitySnapshot = listing.snapshots.find(s => s.kind === "device_metadata") ||
          listing.snapshots.find(s => !s.kind.startsWith("diagnostics_")) ||
          listing.snapshots[0];
        const latest = await auxiliarySnapshot(deviceId, identitySnapshot.snapshot_id);
        if (superseded(token, deviceId)) return;
        for (const block of latest.blocks.filter(b => /firmware|protocol_version|rated_power|hardware_version|^bms_|^battery_(cycle_count|capacity_total|soh_total|string_count)$/.test(
          b.parameter_id))) {
          panels.identity.append(auxEvidence(block, latest.snapshot));
        }
        if (latest.blocks.some(b => b.parameter_id.includes("serial"))) {
          panels.identity.append(card("Serial number withheld", {
            status: "A serial was read and remains in local SQLite only; this view does not render it.",
            snapshot_id: latest.snapshot.snapshot_id,
          }));
        }
      }
    } catch (error) {
      panels.identity.append(card("Stored identity evidence unavailable", {
        status: error.message,
      }));
    }

    const rawControls = document.createElement("div");
    rawControls.className = "drawer-controls";
    const rawFilter = document.createElement("input");
    rawFilter.type = "search";
    rawFilter.id = "device-raw-filter";
    rawFilter.placeholder = "Filter address, word, hex, definition or decoded value";
    rawFilter.setAttribute("aria-label", "Filter raw register evidence");
    const rawOpen = document.createElement("button");
    rawOpen.type = "button";
    rawOpen.textContent = "Open full Raw registers drawer";
    rawOpen.addEventListener("click", () => {
      document.querySelector('button[data-open="raw"]')?.click();
    });
    rawControls.append(rawFilter, rawOpen);
    const rawTarget = document.createElement("div");
    const rawEmpty = document.createElement("div");
    panels.raw.append(rawControls, rawTarget, rawEmpty);
    const applyRawFilter = () => {
      const query = rawFilter.value.trim().toLowerCase();
      for (const row of rawTarget.querySelectorAll("tr[data-search]"))
        row.hidden = Boolean(query) && !row.dataset.search.includes(query);
      let anyVisible = false;
      for (const details of rawTarget.querySelectorAll(".raw-evidence-block")) {
        if (!query) {
          details.hidden = false;
          anyVisible = true;
          continue;
        }
        const matches = [...details.querySelectorAll("tr[data-search]")]
          .some(row => !row.hidden);
        details.hidden = !matches;
        if (matches) {
          details.open = true;
          anyVisible = true;
        }
      }
      rawEmpty.replaceChildren();
      if (query && !anyVisible) {
        rawEmpty.append(card("No matching raw register in the latest completed cycle", {
          filter: rawFilter.value,
          note: "The Internal measurements tab retains the latest successful DC bus observation with its original words, exact timestamp and provenance. Use the full Raw registers drawer or earlier-cycle evidence if the block is not in this cycle.",
        }));
      }
    };
    rawFilter.addEventListener("input", applyRawFilter);
    rawTarget.replaceChildren(card("Loading stored raw blocks", {
      device_id: deviceId, cycle_id: cycleId || "latest completed cycle",
      note: "Reading local persisted raw words only; no device request is made.",
    }));
    try {
      const payload = await raw(deviceId, cycleId, "all");
      if (superseded(token, deviceId)) return;
      rawTarget.replaceChildren();
      if (!payload.blocks.length) {
        rawTarget.append(card("No stored raw blocks", {device_id: deviceId}));
      }
      payload.blocks.forEach((block, index) => {
        const details = document.createElement("details");
        details.className = "raw-evidence-block";
        details.open = index === 0;
        const summary = document.createElement("summary");
        summary.textContent = `${block.name.toUpperCase()} · ${block.start_address
          .toString(16).toUpperCase()} · ${block.register_count} register(s) · ${block.outcome}`;
        details.append(summary);
        details.append(card(`Block ${block.block_id} · ${block.request_started_at || ""}`, {
          communication: block.outcome, error: block.error,
          catalogue: `${block.catalogue_id}@${block.catalogue_version}`,
          decoder_version: block.decoder_version,
          request_at: block.request_started_at,
          response_at: block.response_received_at,
          decode_outcome: block.decode_outcome,
          storage_outcome: block.storage_outcome,
          storage_error: block.storage_error,
          decode_error: block.decode_error,
        }));
        if (block.registers?.length) details.append(rawTable(block.registers));
        rawTarget.append(details);
      });
      applyRawFilter();
    } catch (error) {
      rawTarget.append(card("Raw evidence unavailable", {status: error.message}));
    }
    const diagnostics = await diagnosticsRequest;
    if (superseded(token, deviceId)) return;
    renderDiagnosticSections(panels, diagnostics);
    return;
  }
  if (name === "settings" || name === "energy-counters") {
    await loadAuxiliary(name, deviceId, token);
    return;
  }
  if (name === "diagnostics") {
    const [payload, appRevision] = await Promise.all([
      diagnostic(deviceId),
      application().catch(error => ({error: error?.message || "unavailable"})),
    ]);
    if (superseded(token, deviceId)) return;
    const parameters = payload.transport_parameters || {};
    const transportFields = {};
    if (payload.transport_parameters) {
      transportFields.transport = parameters.transport;
      transportFields.address = parameters.address;
      if (parameters.transport === "modbus_rtu") {
        transportFields.serial_framing = `${parameters.serial_baud} baud · ${parameters.serial_bytesize}${parameters.serial_parity}${parameters.serial_stopbits}`;
        transportFields.slave_id = parameters.slave_id;
        transportFields.serial_timeout_s = parameters.serial_timeout_s;
        transportFields.configured_min_inter_request_gap_ms = parameters.serial_min_gap_ms;
        transportFields.transport_timing_basis = payload.transport_timing?.basis || "host_observed_monotonic";
        transportFields.transport_timing_note = payload.transport_timing?.note;
        transportFields.flow_control = parameters.flow_control;
        transportFields.recent_timeout_failures = payload.recent_timeout_failures;
        transportFields.recent_crc_protocol_failures = payload.recent_crc_protocol_failures;
        transportFields.transport_provenance = "current configuration only; historical per-sample transport provenance is not persisted in schema v9";
      } else {
        transportFields.logger_port = parameters.port;
      }
    }
    body(name).replaceChildren(card("Application revision", appRevision?.error ? {
      status: `Unavailable: ${appRevision.error}`,
    } : {
      running_revision: appRevision?.running_revision || "unmanaged (no deployment manifest)",
      running_branch: appRevision?.running_branch,
      running_dirty: appRevision?.running_dirty,
      running_version: appRevision?.running_version,
      deployment_id: appRevision?.deployment_id,
      revision_source: appRevision?.revision_source,
      local_repository_revision: appRevision?.local_repository_revision,
      local_repository_branch: appRevision?.local_repository_branch,
      upstream_revision: appRevision?.upstream_revision,
      upstream_ref: appRevision?.upstream_ref,
      note: appRevision?.note || "Working-tree revision is never reported as the running revision.",
    }));
    body(name).append(card("Current acquisition", {
      device_id: deviceId, worker_running: payload.worker_running,
      worker_status: payload.worker_running ? "Local worker running" : "Local worker not running",
      requested_acquisition: payload.acquisition
        ? (payload.acquisition.requested ? "Requested running" : "Requested paused") : "Unavailable",
      actual_acquisition: payload.acquisition?.actual || "Unavailable",
      acquisition_updated_at: payload.acquisition?.updated_at,
      acquisition_error: payload.acquisition?.last_error || payload.acquisition?.error,
      display_selection: "Display selection does not start or stop acquisition; local channels acquire independently",
      has_history: payload.has_history, last_success_at: payload.last_success_at,
      age_seconds: payload.age_seconds, poll_interval_s: payload.poll_interval,
      last_failure_at: payload.last_communication_failure?.request_started_at,
      last_failure_outcome: payload.last_communication_failure?.outcome,
      last_failure_detail: payload.last_communication_failure?.error,
      latest_cycle: payload.latest_cycle?.cycle_id, cycle_outcome: payload.latest_cycle?.communication_outcome,
      cycle_duration_seconds: payload.cycle_duration_seconds,
      actual_cycle_interval_seconds: payload.actual_cycle_interval_seconds,
      recent_window_blocks: payload.recent_window_blocks,
      recent_successful_requests: payload.recent_successful_requests,
      recent_failed_requests: payload.recent_failed_requests,
      recent_decoder_failures: payload.recent_decoder_failures,
      recent_storage_failures: payload.recent_storage_failures,
      last_worker_error: JSON.stringify(payload.last_worker_error),
      overrun: payload.latest_cycle?.overrun, catalogue: payload.catalogue,
      ...transportFields,
    }));
    if (payload.communication || payload.transport_parameters) {
      body(name).append(communicationCard(payload.communication, currentDevice));
    }
    for (const block of payload.blocks) body(name).append(card(`Block ${block.name.toUpperCase()}`, block));
    const controlHost = document.createElement("div");
    controlHost.id = "control-technical-diagnostics";
    body(name).append(controlHost);
    loadControlTechnicalDiagnostics(deviceId, controlHost).catch(() => {});
  } else if (name === "raw") {
    const blockFilter = document.getElementById("raw-block").value;
    const rawHost = body(name);
    lastRaw = null;
    updateRawCopy();
    setActionFeedback("copy-raw-feedback", "");
    rawHost.replaceChildren(card("Loading stored raw blocks", {
      device_id: deviceId, cycle_id: cycleId || "latest completed cycle", filter: blockFilter,
      note: "Reading persisted words from local SQLite only; no device request is made.",
    }));
    const payload = await raw(deviceId, cycleId, blockFilter);
    if (superseded(token, deviceId)) return;
    lastRaw = payload;
    updateRawCopy();
    rawHost.replaceChildren();
    for (const block of payload.blocks) {
      const section = card(`${block.name.toUpperCase()} · block ${block.block_id}`, {
        cycle_id: block.cycle_id, register_start: `0x${block.start_address.toString(16).toUpperCase()}`,
        requested_count: block.register_count, received_count: block.raw_words?.length,
        request_at: block.request_started_at, response_at: block.response_received_at,
         communication: block.outcome, error: block.error, catalogue: `${block.catalogue_id}@${block.catalogue_version}`,
         current_mapping_matches_evidence: block.current_catalogue_mapping_matches_evidence,
      });
      if (block.registers?.length) section.append(rawTable(block.registers));
      rawHost.append(section);
    }
    if (!payload.blocks.length) {
      const internalFilter = blockFilter === "internal";
      rawHost.append(card(internalFilter
        ? "No stored internal blocks in this cycle" : "No stored raw blocks", {
        device_id: deviceId,
        cycle_id: payload.cycle_id || "No completed cycle",
        filter: blockFilter,
        note: internalFilter
          ? "The Internal filter reads the stored state, internal_mask and dc_bus_voltage blocks. Internal observations are independent latest-success evidence and may be in another cycle; see Device details → Internal measurements."
          : "No persisted raw block matches this filter for the selected cycle.",
      }));
    }
  } else if (name === "catalogue") {
    const payload = await catalogue(deviceId);
    if (superseded(token, deviceId)) return;
    body(name).replaceChildren(card(`Catalogue ${payload.id}@${payload.version}`, {
      compatibility: payload.compatibility, device_id: deviceId, definitions: payload.definitions.length,
    }));
    for (const d of payload.definitions) body(name).append(card(`${d.id} · 0x${d.address.toString(16).toUpperCase()}`, {
      data_type: d.data_type, count: d.count, scale: d.scale, unit: d.unit,
      byte_order: d.byte_order, word_order: d.word_order, location: d.location,
      documentation_source: d.documentation_source, accessibility: d.accessibility,
      semantic_status: d.semantic_status, sign_status: d.sign_status,
    }));
  }
}
export function updateContext(device, cycleId) {
  const changedDevice = currentDevice?.id !== device?.id;
  currentDevice = device;
  currentCycle = cycleId;
  if (changedDevice) {
    // Hidden drawers and caches belong to the previous device. Invalidate
    // them before any asynchronous drawer load so stale evidence cannot flash.
    lastRaw = null;
    lastSettings = null;
    updateRawCopy();
    updateSettingsActions();
    setActionFeedback("copy-raw-feedback", "");
    setActionFeedback("settings-action-feedback", "");
    body("raw").replaceChildren(card("No raw evidence loaded for selected device", {
      device_id: device?.id,
      note: "Open Raw registers or choose a block to load stored words for this device.",
    }));
  }
  // This is a background context update, not a drawer render. It must not
  // invalidate a drawer that is currently being rendered: an interrupted
  // render would silently leave later tabs empty without any console error.
  if (changedDevice || !body("device").childElementCount)
    body("device").replaceChildren(
      card("Configured device · not acquired", {
        id: device?.id, name: device?.name, model: device?.model, firmware: device?.firmware,
        ...transportSummary(device), poll_interval: device?.poll_interval,
        configured_battery_capacity_kwh: device?.battery_capacity_kwh,
        battery_capacity_source: device?.battery_capacity_source,
        installation_description: device?.installation_description,
      }),
      communicationCard(device?.communication, device));
  const open = document.querySelector(".drawer:not([hidden])");
  if (!open || !currentDevice || open.dataset.drawer === "export") return;
  const refreshable = !["settings", "energy-counters", "device"].includes(open.dataset.drawer);
  const due = cycleId !== lastDrawerContextCycle &&
    Date.now() - lastDrawerContextAt >= 10000;
  if (changedDevice || (refreshable && due))
    loadDrawer(open.dataset.drawer, currentDevice.id, currentCycle).catch(showError);
}
function showError(error) {
  console.error("drawer error", error);
  const open = document.querySelector(".drawer:not([hidden])");
  if (open) open.querySelector(".drawer-body").replaceChildren(card("Data request failed", {detail: error.message}));
}
function close() {
  const open = document.querySelector(".drawer:not([hidden])");
  const wasOpen = Boolean(open);
  for (const drawer of document.querySelectorAll(".drawer")) drawer.hidden = true;
  for (const button of document.querySelectorAll("[data-open]")) button.setAttribute("aria-expanded", "false");
  if (exportAutoTimer) { clearInterval(exportAutoTimer); exportAutoTimer = null; }
  if (wasOpen && returnFocus?.isConnected) returnFocus.focus();
}
export function closeDrawers() {
  close();
}
export function setupDrawers() {
  updateRawCopy();
  updateSettingsActions();
  let prepareExportDrawer = () => {};
  for (const button of document.querySelectorAll("[data-open]")) {
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("click", () => {
      const name = button.dataset.open;
      const wasOpen = !document.querySelector(`[data-drawer="${name}"]`).hidden;
      close();
      if (wasOpen) return;
      returnFocus = button;
      const drawer = document.querySelector(`[data-drawer="${name}"]`);
      drawer.hidden = false;
      button.setAttribute("aria-expanded", "true");
      drawer.querySelector("header button").focus();
      if (name === "export") prepareExportDrawer();
      else if (currentDevice)
        loadDrawer(name, currentDevice.id, currentCycle).catch(showError);
    });
  }
  for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", close);
  document.getElementById("settings-refresh").addEventListener("click", () => {
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle).catch(showError);
  });
  document.getElementById("settings-compare").addEventListener("click", () => {
    comparisonMode = !comparisonMode;
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle).catch(showError);
  });
  document.getElementById("settings-filter").addEventListener("change", () => {
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle).catch(showError);
  });
  document.getElementById("settings-copy").addEventListener("click", async () => {
    if (!lastSettings) {
      setActionFeedback("settings-action-feedback", "No loaded snapshot to copy");
      return;
    }
    await copyJsonWithFeedback(lastSettings, "settings-action-feedback", "Snapshot JSON");
  });
  document.getElementById("settings-export").addEventListener("click", () => {
    if (!lastSettings || !currentDevice) {
      setActionFeedback("settings-action-feedback", "No loaded snapshot to export");
      return;
    }
    const url = URL.createObjectURL(new Blob([JSON.stringify(lastSettings, null, 2)],
      {type: "application/json"}));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `ari-sofar-${currentDevice.id}-${comparisonMode ? "comparison" : "snapshot"}.json`;
    anchor.click();
    setActionFeedback("settings-action-feedback",
      `Snapshot JSON export started · ${anchor.download}`);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  document.getElementById("energy-refresh").addEventListener("click", () => {
    if (currentDevice) loadDrawer("energy-counters", currentDevice.id, currentCycle).catch(showError);
  });
  document.addEventListener("keydown", event => { if (event.key === "Escape") close(); });
  document.getElementById("raw-block").addEventListener("change", () => {
    if (currentDevice) loadDrawer("raw", currentDevice.id, currentCycle).catch(showError);
  });
  document.getElementById("copy-raw").addEventListener("click", async () => {
    if (!lastRaw) {
      setActionFeedback("copy-raw-feedback", "No loaded raw evidence to copy");
      return;
    }
    await copyJsonWithFeedback(lastRaw, "copy-raw-feedback", "Raw evidence JSON");
  });
  const exportForm = document.getElementById("export-form");
  const exportStatus = document.getElementById("export-status");
  const exportCount = document.getElementById("export-sample-count");
  const exportTimezone = document.getElementById("export-timezone");
  const exportPreview = document.getElementById("export-utc-preview");
  const exportSubmit = exportForm.querySelector('button[type=submit]');
  const quickButtons = [...exportForm.querySelectorAll("[data-export-minutes]")];
  const MAX_EXPORT_MS = 24 * 60 * 60 * 1000;
  let exportRangeMinutes = 15;
  let exportRangeMode = "quick";
  let exportCountTimer = null;
  let exportCountSeq = 0;
  const setExportStatus = (message, tone = "") => {
    if (!exportStatus) return;
    exportStatus.textContent = message || "";
    exportStatus.dataset.tone = tone;
  };
  const setExportCount = (message, tone = "") => {
    if (!exportCount) return;
    exportCount.textContent = message || "";
    exportCount.dataset.tone = tone;
  };
  const pad2 = value => String(value).padStart(2, "0");
  const localInputValue = date =>
    `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  const browserTimezoneName = () => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "browser local time"; }
    catch { return "browser local time"; }
  };
  const offsetLabel = date => {
    const offset = -date.getTimezoneOffset();
    const sign = offset >= 0 ? "+" : "-";
    const absolute = Math.abs(offset);
    return `UTC${sign}${pad2(Math.floor(absolute / 60))}:${pad2(absolute % 60)}`;
  };
  const utcLabel = date => `${date.toISOString().slice(0, 19).replace("T", " ")} UTC`;
  const parseLocalDateTime = value => {
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value || "");
    if (!match) return {error: "Enter a valid browser-local date/time (YYYY-MM-DDTHH:MM)."};
    const [, ys, mos, ds, hs, mins, ss = "00"] = match;
    const year = Number(ys), month = Number(mos), day = Number(ds);
    const hour = Number(hs), minute = Number(mins), second = Number(ss);
    if (month < 1 || month > 12 || day < 1 || day > 31 ||
        hour > 23 || minute > 59 || second > 59)
      return {error: "Enter a valid browser-local date/time."};
    const date = new Date(year, month - 1, day, hour, minute, second, 0);
    if (date.getFullYear() !== year || date.getMonth() !== month - 1 ||
        date.getDate() !== day || date.getHours() !== hour ||
        date.getMinutes() !== minute || date.getSeconds() !== second)
      return {error: "This browser-local date/time does not exist (daylight-saving transition or invalid date)."};
    return {date};
  };
  const deviceLabel = id => deviceNames.get(id) || id;
  const selectedExportDeviceIds = () => {
    const scope = exportForm.elements.scope?.value || "selected";
    if (scope === "all") {
      const ids = [...deviceNames.keys()];
      if (ids.length) return ids;
    }
    return currentDevice ? [currentDevice.id] : [];
  };
  const refreshTimezoneDisclosure = () => {
    if (exportTimezone) {
      exportTimezone.textContent = `Browser timezone: ${browserTimezoneName()} (${offsetLabel(new Date())}). Entered local times are converted to UTC for requests.`;
    }
  };
  const updateExportPreview = () => {
    const startValue = exportForm.elements.start.value.trim();
    const endValue = exportForm.elements.end.value.trim();
    const startParsed = parseLocalDateTime(startValue);
    const endParsed = parseLocalDateTime(endValue);
    if (startParsed.error || endParsed.error) {
      if (exportPreview) exportPreview.textContent =
        startParsed.error || endParsed.error;
      return {start: null, end: null, error: startParsed.error || endParsed.error};
    }
    const start = startParsed.date, end = endParsed.date;
    const zone = browserTimezoneName();
    const startOffset = offsetLabel(start), endOffset = offsetLabel(end);
    const offsets = startOffset === endOffset ? startOffset : `${startOffset} → ${endOffset}`;
    let text = `Local ${startValue} (${zone}, ${offsets}) → UTC ${utcLabel(start)} – ${utcLabel(end)}`;
    if (end <= start) text += " · Warning: To must be later than From.";
    if (exportPreview) exportPreview.textContent = text;
    return {start, end, error: null};
  };
  const setQuickButtonState = () => {
    for (const button of quickButtons) {
      const active = exportRangeMode === "quick" &&
        Number(button.dataset.exportMinutes) === exportRangeMinutes;
      button.setAttribute("aria-pressed", String(active));
    }
  };
  const refreshQuickRange = (minutes = exportRangeMinutes) => {
    exportRangeMinutes = minutes;
    exportRangeMode = "quick";
    const now = new Date();
    const end = new Date(Math.ceil(now.getTime() / 60000) * 60000);
    const start = new Date(end.getTime() - minutes * 60000);
    exportForm.elements.start.value = localInputValue(start);
    exportForm.elements.end.value = localInputValue(end);
    setQuickButtonState();
    updateExportPreview();
  };
  const syncExportFormat = () => {
    const layer = exportForm.elements.layer.value;
    const format = exportForm.elements.format;
    const jsonl = format.querySelector('option[value=jsonl]');
    const invalid = layer === "decoded";
    if (jsonl) {
      jsonl.disabled = invalid;
      jsonl.title = invalid ? "Decoded measurements export as CSV only" : "";
    }
    if (invalid && format.value !== "csv") {
      format.value = "csv";
      setExportStatus("Decoded measurements support CSV only; format switched to CSV.", "info");
    }
  };
  const validateExportRange = () => {
    const startValue = exportForm.elements.start.value.trim();
    const endValue = exportForm.elements.end.value.trim();
    if (!startValue || !endValue)
      return {error: "Enter both a From and To browser-local timestamp."};
    const startParsed = parseLocalDateTime(startValue);
    if (startParsed.error) return {error: startParsed.error};
    const endParsed = parseLocalDateTime(endValue);
    if (endParsed.error) return {error: endParsed.error};
    const start = startParsed.date, end = endParsed.date;
    if (end <= start) return {error: "Invalid UTC range: To must be later than From."};
    if (end.getTime() - start.getTime() > MAX_EXPORT_MS)
      return {error: "HTTP export is limited to 24 hours per request. Use the CLI export command (ari-sofar export ...) for longer intervals."};
    return {start, end, startValue, endValue};
  };
  const renderExportSummary = summary => {
    const ids = Object.keys(summary.devices || {});
    const layer = summary.layer || exportForm.elements.layer.value;
    if (!ids.length) {
      setExportCount("Available sample count: no device selected.", "warning");
      return {emptyIds: [], allPresent: false, summary};
    }
    const parts = ids.map(id => {
      const entry = summary.devices[id];
      return `${deviceLabel(id)}: ${entry.sample_count} ${entry.sample_unit}`;
    });
    const emptyIds = ids.filter(id => !(summary.devices[id]?.sample_count > 0));
    const range = `${utcLabel(new Date(summary.start))} – ${utcLabel(new Date(summary.end))}`;
    let message = ids.length > 1
      ? `Available before download (${layer}, identical UTC interval ${range}) — ${parts.join("; ")}.`
      : `Available before download: ${parts[0]} in ${range}.`;
    if (emptyIds.length) {
      message += ` No stored data for ${emptyIds.map(deviceLabel).join(", ")} in the selected interval.`;
    }
    setExportCount(message, emptyIds.length ? "warning" : "ok");
    return {emptyIds, allPresent: emptyIds.length === 0, summary};
  };
  const refreshExportCount = async () => {
    const seq = ++exportCountSeq;
    const layer = exportForm.elements.layer.value;
    if (!["decoded", "raw", "calculated"].includes(layer)) {
      setExportCount("Available sample count: select a supported data layer.", "warning");
      return null;
    }
    const range = validateExportRange();
    if (range.error) {
      setExportCount(`Available sample count: ${range.error}`, "warning");
      return null;
    }
    const ids = selectedExportDeviceIds();
    if (!ids.length) {
      setExportCount("Available sample count: no device selected.", "warning");
      return null;
    }
    try {
      const summary = await exportSummary(ids, layer,
        range.start.toISOString(), range.end.toISOString());
      if (seq !== exportCountSeq) return null;
      return renderExportSummary(summary);
    } catch (error) {
      if (seq !== exportCountSeq) return null;
      setExportCount(`Available sample count unavailable: ${error?.message || "local service unreachable"}.`, "warning");
      return null;
    }
  };
  const scheduleExportCount = (delay = 0) => {
    if (exportCountTimer) clearTimeout(exportCountTimer);
    if (delay > 0) {
      exportCountTimer = setTimeout(() => { exportCountTimer = null; refreshExportCount(); }, delay);
    } else {
      exportCountTimer = null;
      refreshExportCount();
    }
  };
  exportForm.elements.layer.addEventListener("change", () => {
    setExportStatus("");
    syncExportFormat();
    scheduleExportCount(0);
  });
  exportForm.elements.format.addEventListener("change", () => setExportStatus(""));
  exportForm.elements.scope.addEventListener("change", () => {
    setExportStatus("");
    scheduleExportCount(0);
  });
  for (const inputName of ["start", "end"]) {
    exportForm.elements[inputName].addEventListener("input", () => {
      exportRangeMode = "custom";
      setQuickButtonState();
      updateExportPreview();
      scheduleExportCount(250);
    });
  }
  for (const button of quickButtons) {
    button.addEventListener("click", () => {
      refreshQuickRange(Number(button.dataset.exportMinutes));
      setExportStatus("");
      scheduleExportCount(0);
    });
  }
  syncExportFormat();
  refreshTimezoneDisclosure();
  refreshQuickRange(exportRangeMinutes);
  prepareExportDrawer = () => {
    refreshTimezoneDisclosure();
    if (exportRangeMode === "quick") refreshQuickRange(exportRangeMinutes);
    else updateExportPreview();
    setQuickButtonState();
    setExportStatus("");
    scheduleExportCount(0);
    if (exportAutoTimer) clearInterval(exportAutoTimer);
    exportAutoTimer = setInterval(() => {
      if (exportRangeMode !== "quick") return;
      if (!document.querySelector('[data-drawer="export"]:not([hidden])')) return;
      refreshQuickRange(exportRangeMinutes);
      scheduleExportCount(0);
    }, 30000);
  };
  exportForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!currentDevice) {
      setExportStatus("No device selected for export.", "error");
      return;
    }
    if (exportRangeMode === "quick") refreshQuickRange(exportRangeMinutes);
    const fields = new FormData(exportForm);
    const layer = fields.get("layer"), format = fields.get("format");
    if (!["decoded", "raw", "calculated"].includes(layer)) {
      setExportStatus("Select a supported data layer (decoded, raw or calculated).", "error");
      return;
    }
    if (layer === "decoded" && format !== "csv") {
      setExportStatus("Decoded measurements can only be exported as CSV. JSONL requires the raw or calculated layer.", "error");
      return;
    }
    if (!["csv", "jsonl"].includes(format)) {
      setExportStatus("Select CSV or JSONL export format.", "error");
      return;
    }
    const range = validateExportRange();
    if (range.error) {
      setExportStatus(range.error, "error");
      return;
    }
    const ids = selectedExportDeviceIds();
    if (!ids.length) {
      setExportStatus("No device selected for export.", "error");
      return;
    }
    setExportStatus("Validating export request against the local service…", "pending");
    if (exportSubmit) exportSubmit.disabled = true;
    try {
      const queries = ids.map(id => new URLSearchParams({
        device: id, layer, format,
        start: range.start.toISOString(), end: range.end.toISOString(),
      }));
      for (const query of queries) {
        let response;
        try {
          response = await fetch(`/api/v1/export?${query}`, {
            method: "HEAD", credentials: "same-origin", cache: "no-store",
          });
        } catch (error) {
          throw new Error(`Local service unreachable (${error?.message || "network error"})`);
        }
        if (!response.ok) {
          const detail = (await response.text().catch(() => "")).trim();
          const reason = detail || (response.status === 400
            ? "request rejected; check UTC range, layer/format combination and the 24-hour HTTP limit"
            : `HTTP ${response.status}`);
          throw new Error(reason);
        }
      }
      let summary;
      try {
        summary = await exportSummary(ids, layer,
          range.start.toISOString(), range.end.toISOString());
      } catch (error) {
        throw new Error(`Local service unreachable (${error?.message || "network error"})`);
      }
      const status = renderExportSummary(summary);
      if (!status.allPresent) {
        const empty = status.emptyIds.map(id => {
          const entry = summary.devices[id] || {};
          return `${deviceLabel(id)} (${entry.sample_count ?? 0} ${entry.sample_unit || "samples"})`;
        }).join(", ");
        const message = `No stored data in the selected interval for ${empty} over ${utcLabel(range.start)} – ${utcLabel(range.end)}. Choose a fresher interval or check the local timezone.`;
        setExportStatus(message, "warning");
        setExportCount(message, "warning");
        return;
      }
      const filenames = [];
      for (let index = 0; index < ids.length; index++) {
        const deviceId = ids[index];
        const query = queries[index];
        const filename = `ari-sofar-${deviceId}-${layer}.${format}`;
        const anchor = document.createElement("a");
        anchor.href = `/api/v1/export?${query}`;
        anchor.download = filename;
        document.body.append(anchor);
        anchor.click();
        anchor.remove();
        filenames.push(filename);
        if (ids.length > 1 && index < ids.length - 1)
          await new Promise(resolve => setTimeout(resolve, 80));
      }
      setExportStatus(`Download started · ${filenames.join(", ")} (≤24 h HTTP export)`, "ok");
    } catch (error) {
      setExportStatus(`Export failed: ${error?.message || "unknown error"}`, "error");
    } finally {
      if (exportSubmit) exportSubmit.disabled = false;
    }
  });
}
