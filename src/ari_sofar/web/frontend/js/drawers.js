import {diagnostic, raw, catalogue, cycle, latest as latestSnapshot, auxiliarySnapshots,
  auxiliarySnapshot, auxiliaryComparison, auxiliaryCounterIncrements,
  extendedDiagnostics} from "./api.js";
import {displayUnit, hexWord, onlineGroups, setBitList, packLayoutText} from "./measurements.js";
import {loadMeterDrawer} from "./meter.js";
let currentDevice = null, currentCycle = null, lastRaw = null;
// A drawer render is superseded only by another drawer render or by a device
// change. Background measurement refreshes advance their own context counter
// every cycle; they must never abandon an in-flight drawer render, because the
// abandoned render would leave later sections permanently empty.
let drawerRender = 0;
let comparisonMode = false, comparisonData = null, lastSettings = null;
let deviceNames = new Map();
function superseded(token, deviceId) {
  return token !== drawerRender || currentDevice?.id !== deviceId;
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
function diagnosticFields(plan) {
  const fields = {};
  for (const block of plan?.blocks || []) {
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
function diagnosticTable(fields) {
  const table = document.createElement("table");
  table.className = "raw-table";
  const head = document.createElement("tr");
  for (const label of ["Parameter", "Decoded value", "Unit", "Raw words",
    "Address", "Semantic status", "Sign status"]) {
    const th = document.createElement("th"); th.textContent = label; head.append(th);
  }
  table.append(head);
  for (const field of Object.values(fields)) {
    const tr = document.createElement("tr");
    for (const value of [field.parameter_id, field.value, field.unit,
      JSON.stringify(field.raw_words), field.address == null ? "—" :
        `0x${Number(field.address).toString(16).toUpperCase().padStart(4, "0")}`,
      field.semantic_status || "documented_unverified",
      field.sign_status || "not_applicable"]) {
      const td = document.createElement("td"); td.textContent = String(value ?? "—"); tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
function diagnosticPlanCard(title, plan, note, state) {
  const section = document.createElement("section");
  section.className = "evidence-card";
  const heading = document.createElement("h3"); heading.textContent = title;
  section.append(heading);
  if (!plan) {
    section.append(card("Stored diagnostic evidence", {
      status: "Not acquired",
      acquisition_state: state || "No completed diagnostic snapshot is stored.",
      note: note || "No completed diagnostic snapshot is stored."}));
    return section;
  }
  const snapshot = plan.snapshot || {};
  section.append(card("Diagnostic snapshot · persisted evidence only", {
    Plan: plan.description || title,
    Snapshot: snapshot.snapshot_id,
    Acquired: snapshot.completed_at || snapshot.started_at,
    "Observed age": plan.age_seconds == null ? "—" : `${plan.age_seconds.toFixed(1)} s`,
    Freshness: plan.stale ? "stale" : "current",
    "Target interval": plan.interval_s == null ? "—" : `${plan.interval_s} s`,
    "Catalogue/decoder": `${snapshot.catalogue_id}@${snapshot.catalogue_version} · ${snapshot.decoder_version}`,
    "Firmware applicability": snapshot.compatibility_status,
    Note: note || "Values are documented candidates, not independently validated measurements.",
  }));
  const failures = (plan.blocks || []).filter(block => block.outcome !== "success");
  if (failures.length) section.append(card("Incomplete diagnostic coverage", Object.fromEntries(
    failures.map(block => [block.parameter_id, `${block.outcome} · ${block.error || ""}`]))));
  const fields = diagnosticFields(plan);
  if (Object.keys(fields).length) section.append(diagnosticTable(fields));
  for (const block of plan.blocks || []) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = `${block.parameter_id} · 0x${Number(block.start_address)
      .toString(16).toUpperCase()} · ${block.register_count} word(s) · ${block.outcome}`;
    details.append(summary);
    details.append(card("Block evidence", {
      communication: block.outcome, error: block.error,
      request_at: block.request_started_at, response_at: block.response_received_at,
      latency_ms: block.latency_ms, raw_words: JSON.stringify(block.raw_words),
      decode_outcome: block.decode_outcome, decode_error: block.decode_error,
      storage_outcome: block.storage_outcome,
      semantic_status: block.semantic_status, decoder_version: block.value_decoder_version,
    }));
    section.append(details);
  }
  return section;
}
function faultPlanCard(plan, state) {
  const section = document.createElement("section");
  section.className = "evidence-card";
  const heading = document.createElement("h3"); heading.textContent = "Inverter fault and status words";
  section.append(heading);
  if (!plan) {
    section.append(card("Fault evidence", {
      status: "Not acquired",
      acquisition_state: state || "No completed diagnostic snapshot is stored.",
      note: "A missing fault snapshot is not evidence that the inverter is fault-free."}));
    return section;
  }
  const values = plan.blocks.map(block => block.value).filter(Boolean);
  const active = values.flatMap(value => value.faults?.active || []);
  const unknown = values.flatMap(value => value.faults?.unknown_active || []);
  const mapVersion = values.find(value => value.fault_map_version)?.fault_map_version || "—";
  const snapshot = plan.snapshot || {};
  section.append(card("Fault snapshot · raw words preserved", {
    Snapshot: snapshot.snapshot_id,
    Acquired: snapshot.completed_at || snapshot.started_at,
    "Observed age": plan.age_seconds == null ? "—" : `${plan.age_seconds.toFixed(1)} s`,
    Freshness: plan.stale ? "stale" : "current",
    "Fault map": mapVersion,
    "Firmware applicability": snapshot.compatibility_status,
    "Active documented bits": active.length,
    "Inactive documented bits": values.reduce((total, value) =>
      total + (value.faults?.inactive_documented || 0), 0),
    "Unknown active bits": unknown.length,
    "Coverage blocks": `${plan.blocks.filter(b => b.outcome === "success").length}/${plan.blocks.length}`,
    Limitation: "A zero bit and an unread block are different. No fault-free or meter-healthy claim is made.",
  }));
  if (active.length) {
    section.append(card("Active documented fault bits", Object.fromEntries(active.map(fault =>
      [`Fault ${fault.fault_number} · ${fault.name}`,
        `${fault.description || ""} · 0x${Number(fault.address).toString(16).toUpperCase()} bit ${fault.bit}`]))));
  } else {
    section.append(card("Active documented fault bits", {
      status: "None active in the stored response",
      note: "This is not a fault-free claim; coverage, staleness and firmware mapping must be checked."}));
  }
  if (unknown.length) {
    section.append(card("Unknown active bits", Object.fromEntries(unknown.map(fault =>
      [`0x${Number(fault.address).toString(16).toUpperCase()} bit ${fault.bit}`,
        `uninterpreted fault number ${fault.fault_number}`]))));
  }
  for (const block of plan.blocks) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = `${block.parameter_id} · ${block.outcome} · raw words ${JSON.stringify(block.raw_words)}`;
    details.append(summary);
    details.append(card("Fault block provenance", {
      address: `0x${Number(block.start_address).toString(16).toUpperCase()}`,
      count: block.register_count, response_at: block.response_received_at,
      latency_ms: block.latency_ms, error: block.error,
      decode_outcome: block.decode_outcome, decode_error: block.decode_error,
      fault_map_source: block.value?.fault_map_source,
    }));
    section.append(details);
  }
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
  const activeFaults = (plans.fault_status?.blocks || [])
    .flatMap(block => block.value?.faults?.active || []);
  panels.overview.append(card("Fault summary · stored diagnostic evidence", {
    "Active documented bits": plans.fault_status ? activeFaults.length : "Not acquired",
    "Fault snapshot": plans.fault_status?.snapshot?.completed_at || "Not acquired",
    "Freshness": plans.fault_status ? (plans.fault_status.stale ? "stale" : "current") : "—",
    "Acquisition state": state,
    Limitation: "Absence of an acquired fault bit is not a fault-free or meter-healthy claim.",
  }));
}
async function loadAuxiliary(name, deviceId, token) {
  const listing = await auxiliarySnapshots(deviceId);
  if (superseded(token, deviceId)) return;
  const snapshots = listing.snapshots.filter(snapshot =>
    snapshot.kind !== "device_metadata" && !snapshot.kind.startsWith("diagnostics_"));
  const latest = snapshots[0] ? await auxiliarySnapshot(deviceId, snapshots[0].snapshot_id) : null;
  if (superseded(token, deviceId)) return;
  lastSettings = latest;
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
      transport: currentDevice?.transport, address: currentDevice?.address,
      poll_interval: currentDevice?.poll_interval,
      catalogue: currentDevice?.catalogue,
      configured_battery_capacity_kwh: currentDevice?.battery_capacity_kwh,
      installation_description: currentDevice?.installation_description,
      note: "Engineering summary first; detailed raw evidence is in the Raw evidence tab.",
    }));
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
    try {
      const payload = await raw(deviceId, cycleId, "all");
      if (superseded(token, deviceId)) return;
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
    const payload = await diagnostic(deviceId);
    if (superseded(token, deviceId)) return;
    body(name).replaceChildren(card("Current acquisition", {
      device_id: deviceId, worker_running: payload.worker_running,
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
    }));
    for (const block of payload.blocks) body(name).append(card(`Block ${block.name.toUpperCase()}`, block));
  } else if (name === "raw") {
    const payload = await raw(deviceId, cycleId, document.getElementById("raw-block").value);
    if (superseded(token, deviceId)) return;
    lastRaw = payload;
    body(name).replaceChildren();
    for (const block of payload.blocks) {
      const section = card(`${block.name.toUpperCase()} · block ${block.block_id}`, {
        cycle_id: block.cycle_id, register_start: `0x${block.start_address.toString(16).toUpperCase()}`,
        requested_count: block.register_count, received_count: block.raw_words?.length,
        request_at: block.request_started_at, response_at: block.response_received_at,
         communication: block.outcome, error: block.error, catalogue: `${block.catalogue_id}@${block.catalogue_version}`,
         current_mapping_matches_evidence: block.current_catalogue_mapping_matches_evidence,
      });
      if (block.registers?.length) section.append(rawTable(block.registers));
      body(name).append(section);
    }
    if (!payload.blocks.length) body(name).append(card("No raw blocks", {device_id: deviceId}));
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
  // This is a background context update, not a drawer render. It must not
  // invalidate a drawer that is currently being rendered: an interrupted
  // render would silently leave later tabs empty without any console error.
  if (changedDevice || !body("device").childElementCount)
    body("device").replaceChildren(card("Configured device · not acquired", {
      id: device?.id, name: device?.name, model: device?.model, firmware: device?.firmware,
      transport: device?.transport, address: device?.address, poll_interval: device?.poll_interval,
      configured_battery_capacity_kwh: device?.battery_capacity_kwh,
      battery_capacity_source: device?.battery_capacity_source,
      installation_description: device?.installation_description,
    }));
  const open = document.querySelector(".drawer:not([hidden])");
  if (open && currentDevice && open.dataset.drawer !== "export")
    if (changedDevice || !["settings", "energy-counters", "device"].includes(open.dataset.drawer))
      loadDrawer(open.dataset.drawer, currentDevice.id, currentCycle).catch(showError);
}
function showError(error) {
  console.error("drawer error", error);
  const open = document.querySelector(".drawer:not([hidden])");
  if (open) open.querySelector(".drawer-body").replaceChildren(card("Data request failed", {detail: error.message}));
}
export function setupDrawers() {
  let returnFocus = null;
  function close() {
    const wasOpen = Boolean(document.querySelector(".drawer:not([hidden])"));
    for (const drawer of document.querySelectorAll(".drawer")) drawer.hidden = true;
    for (const button of document.querySelectorAll("[data-open]")) button.setAttribute("aria-expanded", "false");
    if (wasOpen && returnFocus?.isConnected) returnFocus.focus();
  }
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
      if (currentDevice && name !== "export")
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
    if (lastSettings) await navigator.clipboard.writeText(JSON.stringify(lastSettings, null, 2));
  });
  document.getElementById("settings-export").addEventListener("click", () => {
    if (!lastSettings || !currentDevice) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(lastSettings, null, 2)],
      {type: "application/json"}));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `ari-sofar-${currentDevice.id}-${comparisonMode ? "comparison" : "snapshot"}.json`;
    anchor.click();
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
    if (lastRaw) await navigator.clipboard.writeText(JSON.stringify(lastRaw, null, 2));
  });
  document.getElementById("export-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!currentDevice) return;
    const fields = new FormData(event.currentTarget);
    const layer = fields.get("layer"), format = fields.get("format");
    if (layer === "decoded" && format === "jsonl") { showError(new Error("JSONL requires raw layer")); return; }
    const start = new Date(`${fields.get("start")}Z`), end = new Date(`${fields.get("end")}Z`);
    if (!Number.isFinite(start.getTime()) || !Number.isFinite(end.getTime()) || start > end) {
      showError(new Error("Invalid UTC interval")); return;
    }
    const query = new URLSearchParams({device: currentDevice.id, layer, format,
      start: start.toISOString(), end: end.toISOString()});
    const anchor = document.createElement("a");
    anchor.href = `/api/v1/export?${query}`;
    anchor.click();
  });
  const now = new Date();
  const localUtc = date => date.toISOString().slice(0, 16);
  document.querySelector("[name=end]").value = localUtc(now);
  document.querySelector("[name=start]").value = localUtc(new Date(now.getTime() - 600000));
}
