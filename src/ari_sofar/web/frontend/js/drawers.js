import {diagnostic, raw, catalogue, cycle} from "./api.js";
let currentDevice = null, currentCycle = null, generation = 0, lastRaw = null;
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
async function loadDrawer(name, deviceId, cycleId, version) {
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
  currentDevice = device;
  currentCycle = cycleId;
  generation++;
  body("device").replaceChildren(card("DEVICE · CONFIGURED EXPERIMENT", {
    id: device?.id, name: device?.name, model: device?.model, firmware: device?.firmware,
    transport: device?.transport, address: device?.address, poll_interval: device?.poll_interval,
    configured_battery_capacity_kwh: device?.battery_capacity_kwh,
    battery_capacity_source: device?.battery_capacity_source,
    experimental_configuration: device?.experimental_configuration,
  }));
  const open = document.querySelector(".drawer:not([hidden])");
  if (open && currentDevice && open.dataset.drawer !== "export" && open.dataset.drawer !== "device")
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
      if (currentDevice && name !== "device" && name !== "export")
        loadDrawer(name, currentDevice.id, currentCycle, ++generation).catch(showError);
    });
  }
  for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", close);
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
