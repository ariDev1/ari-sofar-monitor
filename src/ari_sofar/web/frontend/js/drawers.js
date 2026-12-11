import {diagnostic, raw, catalogue, cycle, auxiliarySnapshots,
  auxiliarySnapshot, auxiliaryComparison, auxiliaryCounterIncrements} from "./api.js";
let currentDevice = null, currentCycle = null, generation = 0, lastRaw = null;
let comparisonMode = false, comparisonData = null, lastSettings = null;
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
  for (const label of ["REGISTER", "RAW U16", "HEX", "I16?", "MAPPING / DECODED / LOCATION"]) {
    const cell = document.createElement("th");
    cell.textContent = label;
    head.append(cell);
  }
  table.append(head);
  for (const reg of registers) {
    const tr = document.createElement("tr");
    for (const value of [`0x${reg.address.toString(16).toUpperCase()}`, reg.word,
      reg.hex, reg.signed_i16_candidate,
      reg.definition ? `${reg.definition} · ${reg.data_type} ×${reg.scale} · ${reg.location} · ` +
        `${reg.decoded_value == null ? "NO DECODE" : `${reg.decoded_value} ${reg.decoded_unit}`} · ` +
        `${reg.semantic_status} · WORDS ${JSON.stringify(reg.decoded_original_words)}` :
        reg.decoded_measurement_id ? `HISTORICAL DECODE ${reg.decoded_measurement_id} · ` +
          `${reg.decoded_value} ${reg.decoded_unit} · WORDS ${JSON.stringify(reg.decoded_original_words)} · ` +
          "CURRENT CATALOGUE MAPPING UNAVAILABLE" : "UNMAPPED"]) {
      const td = document.createElement("td");
      td.textContent = String(value);
      tr.append(td);
    }
    table.append(tr);
  }
  return table;
}
const auxText = block => !block ? "NOT ACQUIRED" :
  block.outcome !== "success" ? block.outcome.toUpperCase() :
  block.decode_outcome !== "success" ? `DECODE ${block.decode_outcome}` :
  `${String(block.value)} ${block.unit || ""}${block.interpretation ? ` · ${block.interpretation}` : ""}`;
function auxEvidence(block, snapshot) {
  return card(`RAW · ${block.parameter_id} · 0x${block.start_address.toString(16).toUpperCase()}`, {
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
async function loadAuxiliary(name, deviceId, version) {
  const listing = await auxiliarySnapshots(deviceId);
  if (version !== generation) return;
  const snapshots = listing.snapshots;
  const latest = snapshots[0] ? await auxiliarySnapshot(deviceId, snapshots[0].snapshot_id) : null;
  if (version !== generation) return;
  lastSettings = latest;
  const target = body(name);
  target.replaceChildren(card("OBSERVATION STATUS · NOT A PHYSICAL REFRESH", {
    device_id: deviceId, last_snapshot: latest?.snapshot.completed_at,
    physical_reads_from_browser: "NONE", available_snapshots: snapshots.length,
    successful_parameters: latest?.blocks.filter(b => b.outcome === "success").length ?? 0,
    unacquired_or_failed: latest?.blocks.filter(b => b.outcome !== "success").length ?? 0,
    firmware_applicability: latest?.snapshot.compatibility_status || "UNKNOWN",
  }));
  if (name === "settings" && comparisonMode) {
    comparisonData = await auxiliaryComparison();
    if (version !== generation) return;
    lastSettings = comparisonData;
    const filter = document.getElementById("settings-filter").value;
    const table = document.createElement("table");
    table.className = "raw-table comparison-table";
    const head = document.createElement("tr");
    for (const label of ["PARAMETER", "HOME", "LABORATORY", "COMPARISON"]) {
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
        `${p.comparison.replaceAll("_", " ").toUpperCase()} · ` +
          `${p.observed_raw_relation?.replaceAll("_", " ") || "NO RAW COMPARISON"}`]) {
        const cell = document.createElement("td"); cell.textContent = value; tr.append(cell);
      }
      table.append(tr);
      for (const id of comparisonData.devices) if (p[id]) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = `${p.parameter_id} · ${id} · ORIGINAL EVIDENCE`;
        details.append(summary, auxEvidence(p[id], p[id]));
        const td = document.createElement("td"); td.colSpan = 4; td.append(details);
        const evidenceRow = document.createElement("tr");
        evidenceRow.append(td); table.append(evidenceRow);
      }
    }
    target.append(card("COMPARISON · UNKNOWN FIRMWARE APPLICABILITY", {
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
    if (!groups.size) target.append(card("NO STORED COUNTER EVIDENCE", {
      note: "No counters are synthesized from power integration."}));
    if (name !== "energy-counters") return;
    const index = snapshots.findIndex(s => s.snapshot_id === snapshot.snapshot.snapshot_id);
    const previous = snapshots.slice(index + 1).find(s =>
      s.catalogue_id === snapshot.snapshot.catalogue_id &&
      s.catalogue_version === snapshot.snapshot.catalogue_version);
    if (!previous) return;
    const increments = await auxiliaryCounterIncrements(
      deviceId, previous.snapshot_id, snapshot.snapshot.snapshot_id);
    if (version !== generation || ![...choose.options].some(o => o.selected) ||
        choose.value !== snapshot.snapshot.snapshot_id) return;
    for (const observation of increments.increments) {
      const increment = card(`COUNTER INTERVAL · ${observation.parameter_id}`, {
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
async function loadDrawer(name, deviceId, cycleId, version) {
  if (name === "device") {
    const listing = await auxiliarySnapshots(deviceId);
    if (version !== generation) return;
    body(name).querySelectorAll(".acquired-identity").forEach(element => element.remove());
    if (!listing.snapshots.length) {
      const empty = card("ACQUIRED INVERTER IDENTITY", {
        status: "NOT ACQUIRED · locally configured metadata above is not hardware evidence",
      });
      empty.classList.add("acquired-identity"); body(name).append(empty);
      return;
    }
    const latest = await auxiliarySnapshot(deviceId, listing.snapshots[0].snapshot_id);
    if (version !== generation) return;
    for (const block of latest.blocks.filter(b => /firmware|protocol_version|rated_power|hardware_version/.test(
      b.parameter_id))) {
      const section = auxEvidence(block, latest.snapshot);
      section.classList.add("acquired-identity");
      body(name).append(section);
    }
    if (latest.blocks.some(b => b.parameter_id.includes("serial"))) {
      const withheld = card("SERIAL EVIDENCE WITHHELD", {
        status: "A serial was read and remains in local SQLite only; this view does not render it.",
        snapshot_id: latest.snapshot.snapshot_id,
      });
      withheld.classList.add("acquired-identity");
      body(name).append(withheld);
    }
    return;
  }
  if (name === "settings" || name === "energy-counters") {
    await loadAuxiliary(name, deviceId, version);
    return;
  }
  if (name === "diagnostics") {
    const payload = await diagnostic(deviceId);
    if (version !== generation) return;
    body(name).replaceChildren(card("CURRENT ACQUISITION", {
      device_id: deviceId, worker_running: payload.worker_running,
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
    for (const block of payload.blocks) body(name).append(card(`BLOCK ${block.name.toUpperCase()}`, block));
  } else if (name === "raw") {
    const payload = await raw(deviceId, cycleId, document.getElementById("raw-block").value);
    if (version !== generation) return;
    lastRaw = payload;
    body(name).replaceChildren();
    for (const block of payload.blocks) {
      const section = card(`${block.name.toUpperCase()} · BLOCK ${block.block_id}`, {
        cycle_id: block.cycle_id, register_start: `0x${block.start_address.toString(16).toUpperCase()}`,
        requested_count: block.register_count, received_count: block.raw_words?.length,
        request_at: block.request_started_at, response_at: block.response_received_at,
         communication: block.outcome, error: block.error, catalogue: `${block.catalogue_id}@${block.catalogue_version}`,
         current_mapping_matches_evidence: block.current_catalogue_mapping_matches_evidence,
      });
      if (block.registers?.length) section.append(rawTable(block.registers));
      body(name).append(section);
    }
    if (!payload.blocks.length) body(name).append(card("NO RAW BLOCKS", {device_id: deviceId}));
  } else if (name === "catalogue") {
    const payload = await catalogue(deviceId);
    if (version !== generation) return;
    body(name).replaceChildren(card(`CATALOGUE ${payload.id}@${payload.version}`, {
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
  generation++;
  if (changedDevice || !body("device").childElementCount)
    body("device").replaceChildren(card("DEVICE · LOCALLY CONFIGURED REFERENCE · NOT ACQUIRED", {
      id: device?.id, name: device?.name, model: device?.model, firmware: device?.firmware,
      transport: device?.transport, address: device?.address, poll_interval: device?.poll_interval,
      configured_battery_capacity_kwh: device?.battery_capacity_kwh,
      battery_capacity_source: device?.battery_capacity_source,
      experimental_configuration: device?.experimental_configuration,
    }));
  const open = document.querySelector(".drawer:not([hidden])");
  if (open && currentDevice && open.dataset.drawer !== "export")
    if (changedDevice || !["settings", "energy-counters", "device"].includes(open.dataset.drawer))
      loadDrawer(open.dataset.drawer, currentDevice.id, currentCycle, generation).catch(showError);
}
function showError(error) {
  const open = document.querySelector(".drawer:not([hidden])");
  if (open) open.querySelector(".drawer-body").replaceChildren(card("QUERY ERROR", {detail: error.message}));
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
        loadDrawer(name, currentDevice.id, currentCycle, ++generation).catch(showError);
    });
  }
  for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", close);
  document.getElementById("settings-refresh").addEventListener("click", () => {
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle, ++generation).catch(showError);
  });
  document.getElementById("settings-compare").addEventListener("click", () => {
    comparisonMode = !comparisonMode;
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle, ++generation).catch(showError);
  });
  document.getElementById("settings-filter").addEventListener("change", () => {
    if (currentDevice) loadDrawer("settings", currentDevice.id, currentCycle, ++generation).catch(showError);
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
    if (currentDevice) loadDrawer("energy-counters", currentDevice.id, currentCycle, ++generation).catch(showError);
  });
  document.addEventListener("keydown", event => { if (event.key === "Escape") close(); });
  document.getElementById("raw-block").addEventListener("change", () => {
    if (currentDevice) loadDrawer("raw", currentDevice.id, currentCycle, ++generation).catch(showError);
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
