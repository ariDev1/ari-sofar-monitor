// Inverter Control extensions: capability maturity audit, configuration
// profiles and EMS advisory proposal inspection. All operations are read-only
// preparation/display endpoints; no physical command is transmitted here.
import {
  controlInventory, controlProfiles, controlProfile, controlProfileSave,
  controlProfileCompare, controlProfileReproduce,
  controlProfileReproduceTransfer, emsSupervisedRegulation,
  emsSupervisedRegulationTransfer,
} from "./api.js";
import {createRefreshScheduler} from "./refresh-scheduler.js";

const state = {
  deviceId: null,
  generation: 0,
  host: null,
  mounted: false,
  elements: {},
  inventory: null,
  maturityFilter: "all",
  profiles: [],
  selectedProfile: null,
  loadedProfile: null,
  comparison: null,
  plan: null,
  advisory: null,
  lastLoadAt: 0,
  loading: false,
  advisorySign: null,
  advisoryController: null,
  advisoryInFlight: false,
};
let advisoryScheduler = null;

function el(tag, attrs = {}, text = null) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "className") node.className = value;
    else if (key === "title") node.title = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value);
  }
  if (typeof Node !== "undefined" && text instanceof Node) node.append(text);
  else if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function setText(node, text) {
  if (node && node.textContent !== String(text ?? "")) node.textContent = String(text ?? "");
}

function setStatus(node, text, tone = "") {
  if (!node) return;
  node.textContent = text || "";
  if (tone) node.dataset.tone = tone;
  else delete node.dataset.tone;
}

function badge(text, kind = "unknown") {
  return el("span", {className: "control-badge", dataset: {kind}}, text);
}

function kv(label, value) {
  const item = el("div", {className: "control-extension-kv"});
  item.append(el("span", {}, label), el("strong", {}, value ?? "—"));
  return item;
}

function errorText(error) {
  const raw = String(error?.message || error || "Request failed");
  try {
    const parsed = JSON.parse(raw.replace(/^\d+\s+/, ""));
    return parsed.error_message || parsed.message || raw;
  } catch {
    return raw;
  }
}

function currentContext(deviceId, generation) {
  return state.deviceId === deviceId && state.generation === generation;
}

function jsonPre(value, className = "control-extension-pre") {
  return el("pre", {className}, JSON.stringify(value, null, 2));
}

function ensureMounted() {
  const host = document.getElementById("control-capability-profiles");
  if (!host) return null;
  if (state.mounted && state.host === host) return state.elements;
  state.host = host;
  state.mounted = true;
  host.replaceChildren();
  const container = el("div", {className: "control-extensions", id: "control-extensions-root"});

  // 1. Control capability maturity
  const maturity = el("details", {className: "control-extension-card", id: "control-maturity-card"});
  const maturitySummary = el("summary", {id: "control-maturity-summary"}, "Control capability maturity · loading");
  const maturityBody = el("div", {className: "control-extension-body"});
  const maturityCounts = el("div", {className: "control-extension-badges", id: "control-maturity-counts"});
  const maturityLegend = el("p", {className: "control-extension-status"},
    "Implemented = software path exists; Commissioned/available = existing authorized control path is available for the selected device; Firmware-restricted = firmware finding/condition applies; Unavailable = no implemented write path or not offered. Inventory is read-only and never grants authority.");
  const filterRow = el("div", {className: "control-extension-row"});
  const filterLabel = el("label", {for: "control-maturity-filter"}, "Show");
  const filterSelect = el("select", {id: "control-maturity-filter", "aria-label": "Control capability maturity filter"});
  for (const [value, text] of [
    ["all", "All reviewed functions"],
    ["commissioned", "Commissioned & available now"],
    ["implemented_blocked", "Implemented · blocked/uncommissioned"],
    ["firmware_restricted", "Firmware-restricted / firmware finding"],
    ["unavailable", "Unavailable / not implemented"],
  ]) filterSelect.append(el("option", {value}, text));
  filterRow.append(filterLabel, filterSelect);
  const maturityTableWrap = el("div", {className: "control-extension-table-wrap"});
  const maturityTable = el("table", {className: "control-extension-table control-maturity-table", id: "control-maturity-table"});
  maturityTable.append(
    el("thead", {}, (() => {
      const tr = el("tr");
      for (const heading of ["Function / registers", "Classification", "Commissioning & availability", "Exact blocker / scope", "Firmware & evidence"]) {
        tr.append(el("th", {}, heading));
      }
      return tr;
    })()),
    (() => { const tb = el("tbody", {id: "control-maturity-rows"}); return tb; })(),
  );
  maturityTableWrap.append(maturityTable);
  const resolutions = el("details", {id: "control-maturity-resolutions"});
  resolutions.append(el("summary", {}, "Resolved outstanding questions (PCC, feed-in, extended Passive, Unbalanced)"));
  const resolutionsBody = el("div", {id: "control-maturity-resolutions-body"});
  resolutions.append(resolutionsBody);
  maturityBody.append(maturityCounts, maturityLegend, filterRow, maturityTableWrap, resolutions);
  maturity.append(maturitySummary, maturityBody);

  // 2. Configuration profiles
  const profiles = el("details", {className: "control-extension-card", id: "control-profiles-card"});
  const profilesSummary = el("summary", {id: "control-profiles-summary"}, "Configuration profiles · loading");
  const profilesBody = el("div", {className: "control-extension-body"});
  const saveRow = el("div", {className: "control-extension-row"});
  const nameInput = el("input", {type: "text", id: "profile-name", maxlength: "64", placeholder: "profile-name", "aria-label": "Profile name"});
  const labelInput = el("input", {type: "text", id: "profile-label", maxlength: "200", placeholder: "Label", "aria-label": "Profile label"});
  const tagsInput = el("input", {type: "text", id: "profile-tags", maxlength: "200", placeholder: "tags, comma separated", "aria-label": "Profile tags"});
  const notesInput = el("input", {type: "text", id: "profile-notes", maxlength: "500", placeholder: "Notes", "aria-label": "Profile notes"});
  const verifiedLabel = el("label", {for: "profile-use-verified"});
  const verifiedCheck = el("input", {type: "checkbox", id: "profile-use-verified"});
  verifiedLabel.append(verifiedCheck, el("span", {}, "Use active-session verified values when present"));
  const saveButton = el("button", {type: "button", id: "profile-save"}, "Save current profile");
  const refreshButton = el("button", {type: "button", id: "profile-refresh"}, "Refresh profiles");
  saveRow.append(nameInput, labelInput, tagsInput, notesInput, verifiedLabel, saveButton, refreshButton);
  const profileStatus = el("p", {className: "control-extension-status", id: "profile-status", role: "status"}, "No profile operation yet.");
  const profileLayout = el("div", {className: "profile-layout"});
  const listPanel = el("div", {});
  listPanel.append(el("h4", {}, "Saved profiles"), el("div", {className: "profile-list", id: "profile-list"}));
  const detailPanel = el("div", {id: "profile-detail"});
  detailPanel.append(el("h4", {}, "Profile inspection"), el("div", {className: "control-extension-status", id: "profile-detail-body"}, "Select a saved profile."));
  profileLayout.append(listPanel, detailPanel);
  profilesBody.append(saveRow, profileStatus, profileLayout);

  const compareRow = el("div", {className: "control-extension-row"});
  const leftSelect = el("select", {id: "profile-compare-left", "aria-label": "Profile to compare"});
  const rightSelect = el("select", {id: "profile-compare-right", "aria-label": "Comparison target"});
  const compareButton = el("button", {type: "button", id: "profile-compare"}, "Compare");
  compareRow.append(el("label", {}, "Compare"), leftSelect, el("span", {}, "with"), rightSelect, compareButton);
  const compareResult = el("div", {id: "profile-compare-result"});
  const compareStatus = el("p", {className: "control-extension-status", id: "profile-compare-status"}, "Compare saved profiles or current persisted/verified device state.");
  const reproduceRow = el("div", {className: "control-extension-row"});
  const targetSelect = el("select", {id: "profile-reproduce-target", "aria-label": "Target profile for reproduction plan"});
  const reproduceButton = el("button", {type: "button", id: "profile-reproduce"}, "Prepare reproduction plan");
  reproduceRow.append(el("label", {}, "Reproduction target"), targetSelect, reproduceButton);
  const reproduceStatus = el("p", {className: "control-extension-status", id: "profile-reproduce-status"}, "Advisory plan only: no write or transmission occurs. Execute only through the existing explicit authorization, preflight, gateway, readback and restoration workflow.");
  const reproduceResult = el("div", {id: "profile-reproduce-result"});
  profilesBody.append(el("h4", {}, "Compare profiles"), compareRow, compareStatus, compareResult,
    el("h4", {}, "Prepare reproduction plan"), reproduceRow, reproduceStatus, reproduceResult);
  profiles.append(profilesSummary, profilesBody);

  // 3. EMS advisory proposals
  const advisory = el("details", {className: "control-extension-card", id: "control-ems-advisory-card"});
  const advisorySummary = el("summary", {id: "control-ems-advisory-summary"}, "EMS advisory proposals · loading");
  const advisoryBody = el("div", {className: "control-extension-body"});
  const advisoryStatus = el("p", {className: "control-extension-status", id: "control-ems-advisory-status"}, "Loading EMS advisory inspection…");
  const advisoryRefresh = el("button", {type: "button", id: "control-ems-advisory-refresh"}, "Refresh advisory inspection");
  const advisoryContent = el("div", {id: "control-ems-advisory-content"});
  const advisoryRow = el("div", {className: "control-extension-row"});
  advisoryRow.append(advisoryStatus, advisoryRefresh);
  advisoryBody.append(advisoryRow, advisoryContent);
  advisory.append(advisorySummary, advisoryBody);

  container.append(maturity, profiles, advisory);
  host.append(container);

  state.elements = {
    maturitySummary, maturityCounts, filterSelect, maturityBody: document.getElementById("control-maturity-rows"),
    resolutionsBody, profilesSummary, nameInput, labelInput, tagsInput, notesInput, verifiedCheck,
    saveButton, refreshButton, profileStatus, profileList: document.getElementById("profile-list"),
    profileDetail: document.getElementById("profile-detail"), leftSelect, rightSelect, compareButton,
    compareStatus, compareResult, targetSelect, reproduceButton, reproduceStatus, reproduceResult,
    advisorySummary, advisoryStatus, advisoryRefresh, advisoryContent,
  };
  filterSelect.value = state.maturityFilter;
  filterSelect.addEventListener("change", () => {
    state.maturityFilter = filterSelect.value;
    renderInventory();
  });
  saveButton.addEventListener("click", saveProfile);
  refreshButton.addEventListener("click", () => loadProfiles());
  compareButton.addEventListener("click", compareSelectedProfiles);
  reproduceButton.addEventListener("click", reproduceSelectedProfile);
  advisoryRefresh.addEventListener("click", () => loadAdvisory(true));
  return state.elements;
}

function classification(entry) {
  const available = entry.device_physical_execution_available === true;
  const implemented = entry.software_implemented === true;
  const firmware = Array.isArray(entry.firmware_notes) && entry.firmware_notes.length > 0;
  if (available) return "commissioned";
  if (implemented) return "implemented_blocked";
  if (firmware) return "firmware_restricted";
  return "unavailable";
}

function entryMatchesFilter(entry, filter) {
  const available = entry.device_physical_execution_available === true;
  const implemented = entry.software_implemented === true;
  const firmware = Array.isArray(entry.firmware_notes) && entry.firmware_notes.length > 0;
  if (filter === "commissioned") return available;
  if (filter === "implemented_blocked") return implemented && !available;
  if (filter === "firmware_restricted") return firmware;
  if (filter === "unavailable") return !implemented;
  return true;
}

function renderInventory() {
  const e = state.elements;
  if (!e.maturitySummary) return;
  const inventory = state.inventory?.inventory;
  if (!inventory) {
    e.maturitySummary.textContent = state.inventory ? "Control capability maturity · unavailable" : "Control capability maturity · loading";
    return;
  }
  const entries = inventory.entries || [];
  const commissioned = entries.filter(item => item.device_physical_execution_available === true);
  const implementedBlocked = entries.filter(item => item.software_implemented && item.device_physical_execution_available !== true);
  const unavailable = entries.filter(item => !item.software_implemented);
  const firmwareRestricted = entries.filter(item => (item.firmware_notes || []).length > 0);
  e.maturitySummary.textContent = `Control capability maturity · ${entries.length} reviewed functions · ${commissioned.length} commissioned/available · ${implementedBlocked.length} implemented/blocked · ${unavailable.length} unavailable`;
  const counts = [
    badge(`${entries.length} reviewed`, "unknown"),
    badge(`${commissioned.length} commissioned/available`, "commissioned"),
    badge(`${implementedBlocked.length} implemented/blocked`, "implemented_blocked"),
    badge(`${firmwareRestricted.length} firmware findings`, "firmware_restricted"),
    badge(`${unavailable.length} unavailable/not implemented`, "unavailable"),
  ];
  e.maturityCounts.replaceChildren(...counts);
  const filtered = entries.filter(item => entryMatchesFilter(item, state.maturityFilter));
  const rows = [];
  for (const entry of filtered) {
    const kind = classification(entry);
    const tr = el("tr", {dataset: {entryId: entry.id, maturity: kind}});
    const fn = el("td");
    fn.append(el("strong", {}, entry.label || entry.id), el("br"),
      el("span", {className: "control-extension-meta"}, `${entry.id} · ${entry.category} · ${(entry.registers || []).join(" ") || "no register"}`));
    const classify = el("td");
    const badges = el("div", {className: "control-extension-badges"});
    badges.append(
      badge(entry.software_implemented ? "Implemented" : "Not implemented", entry.software_implemented ? "implemented" : "unavailable"),
      badge(entry.device_physical_execution_available ? "Commissioned · available" : "Unavailable now", entry.device_physical_execution_available ? "commissioned" : (entry.software_implemented ? "implemented_blocked" : "unavailable")),
    );
    if ((entry.firmware_notes || []).length) badges.append(badge("Firmware-restricted/finding", "firmware_restricted"));
    classify.append(badges);
    const commissioning = el("td");
    commissioning.append(el("div", {}, `Physical evidence (historical): ${(entry.commissioned_devices || []).join(", ") || "none"} · modes ${(entry.commissioned_modes || []).join("/") || "none"} · device commissioned: ${entry.device_commissioned ? "yes" : "no"}`));
    const capability = entry.device_capability;
    if (capability) {
      commissioning.append(el("div", {className: "control-extension-meta"}, `Device command: ${capability.status || (capability.available ? "available" : "unavailable")} · gateway ${capability.gateway_capability_available ?? "—"} · physical verified ${capability.physical_command_verified ?? "—"}`));
      if ((capability.reasons || []).length) commissioning.append(el("div", {className: "control-extension-meta"}, (capability.reasons || []).join("; ")));
    } else {
      commissioning.append(el("div", {className: "control-extension-meta"}, "No device-bound command scope"));
    }
    const blockers = el("td", {className: "control-maturity-blockers"});
    if (entry.exact_outstanding_blocker) blockers.append(el("div", {}, entry.exact_outstanding_blocker));
    const list = el("ul");
    for (const item of entry.blockers || []) list.append(el("li", {}, item));
    if ((entry.blockers || []).length) blockers.append(list);
    const firmware = el("td");
    firmware.append(el("div", {}, `Physical execution: ${entry.physical_execution}`));
    for (const note of entry.firmware_notes || []) firmware.append(el("div", {className: "control-extension-meta"}, `${note.id}: ${note.note}`));
    if (entry.notes) firmware.append(el("div", {className: "control-extension-meta"}, entry.notes));
    if (entry.manufacturer_support) firmware.append(el("div", {className: "control-extension-meta"}, `Manufacturer: ${entry.manufacturer_support}`));
    tr.append(fn, classify, commissioning, blockers, firmware);
    rows.push(tr);
  }
  e.maturityBody.replaceChildren();
  if (!rows.length) {
    const tr = el("tr");
    tr.append(el("td", {colspan: "5"}, "No reviewed function matches this filter."));
    e.maturityBody.append(tr);
  } else for (const tr of rows) e.maturityBody.append(tr);
  const resolutions = inventory.question_resolutions || {};
  e.resolutionsBody.replaceChildren();
  for (const [key, item] of Object.entries(resolutions)) {
    const card = el("details");
    card.append(el("summary", {}, `${key} · ${item.decision}`));
    card.append(jsonPre(item));
    e.resolutionsBody.append(card);
  }
}

function profileOptions(selected = null) {
  const options = state.profiles.map(item => ({value: item.name, label: `${item.name}${item.label && item.label !== item.name ? ` · ${item.label}` : ""}`}));
  return {options, selected};
}

function populateProfileSelectors(selectedName = state.selectedProfile) {
  const e = state.elements;
  const names = state.profiles.map(item => item.name);
  const selected = names.includes(selectedName) ? selectedName : (names[0] || null);
  state.selectedProfile = selected;
  const fill = (select, includeCurrent = false) => {
    if (!select) return;
    const previous = select.value;
    select.replaceChildren();
    if (includeCurrent) select.append(el("option", {value: "__current__"}, "Current device state"));
    for (const item of state.profiles) {
      select.append(el("option", {value: item.name}, `${item.name}${item.label && item.label !== item.name ? ` · ${item.label}` : ""}`));
    }
    if ([...select.options].some(option => option.value === previous)) select.value = previous;
  };
  fill(e.leftSelect);
  fill(e.rightSelect, true);
  fill(e.targetSelect);
  const list = e.profileList;
  list.replaceChildren();
  if (!state.profiles.length) {
    list.append(el("p", {className: "control-extension-status"}, "No saved profiles for this installation."));
  }
  for (const item of state.profiles) {
    const button = el("button", {type: "button", dataset: {profileName: item.name},
      "aria-pressed": String(item.name === selected)}, item.name);
    button.title = `${item.label || item.name} · ${item.captured_at || "—"} · ${item.capture_source || "—"}`;
    button.addEventListener("click", () => inspectProfile(item.name));
    list.append(button);
  }
  const summary = e.profilesSummary;
  summary.textContent = `Configuration profiles · ${state.profiles.length} saved · inspection/comparison/reproduction preparation only`;
}

async function inspectProfile(name, deviceId = state.deviceId,
                              generation = state.generation) {
  const e = state.elements;
  state.selectedProfile = name;
  populateProfileSelectors(name);
  setStatus(document.getElementById("profile-detail-body"), `Loading profile ${name}…`);
  try {
    const data = await controlProfile(name);
    if (!currentContext(deviceId, generation) ||
        state.selectedProfile !== name) return;
    const profile = data.profile || {};
    state.loadedProfile = profile;
    const body = document.getElementById("profile-detail-body");
    const wrap = el("div", {id: "profile-detail-content", dataset: {profileName: profile.name}});
    const kvGrid = el("div", {className: "control-extension-grid"});
    kvGrid.append(
      kv("Name", profile.name), kv("Label", profile.label), kv("Captured", profile.captured_at),
      kv("Capture source", profile.capture_source), kv("Device", profile.device?.device_id),
      kv("Firmware / protocol", `${profile.device?.firmware || "—"} / ${profile.device?.protocol_version || "—"}`),
      kv("Firmware profile", profile.firmware_profile?.id),
      kv("Integrity SHA-256", profile.integrity_sha256),
      kv("Notes", profile.notes), kv("Tags", (profile.tags || []).join(", ")),
    );
    wrap.append(kvGrid, el("p", {className: "control-extension-status"}, profile.note || "Read-only profile snapshot."));
    const table = el("table", {className: "control-extension-table"});
    const head = el("tr");
    for (const text of ["Field", "Value", "Raw words", "Observed", "Source", "Semantic status"]) head.append(el("th", {}, text));
    table.append(el("thead", {}, head));
    const tbody = el("tbody");
    for (const [key, field] of Object.entries(profile.fields || {})) {
      const tr = el("tr");
      tr.append(
        el("td", {}, key),
        el("td", {}, field.value === null || field.value === undefined ? "—" : String(field.value)),
        el("td", {}, field.raw_words === null || field.raw_words === undefined ? "—" : JSON.stringify(field.raw_words)),
        el("td", {}, field.observed_at || "—"),
        el("td", {}, field.source || "—"),
        el("td", {}, field.semantic_status || "—"),
      );
      tbody.append(tr);
    }
    table.append(tbody);
    wrap.append(el("div", {className: "control-extension-table-wrap"}, table));
    body.replaceChildren(wrap);
  } catch (error) {
    if (currentContext(deviceId, generation))
      setStatus(document.getElementById("profile-detail-body"), `Profile load failed: ${errorText(error)}`, "error");
  }
}

async function loadProfiles(deviceId = state.deviceId,
                            generation = state.generation) {
  const e = state.elements;
  if (!e.profileList) return;
  try {
    const payload = await controlProfiles();
    if (!currentContext(deviceId, generation)) return;
    state.profiles = payload.profiles || [];
    populateProfileSelectors(state.selectedProfile);
    const detailBody = document.getElementById("profile-detail-body");
    if (state.selectedProfile && state.profiles.some(item => item.name === state.selectedProfile)) {
      if (!document.getElementById("profile-detail-content") ||
          document.getElementById("profile-detail-content")?.dataset.profileName !== state.selectedProfile) {
        await inspectProfile(state.selectedProfile, deviceId, generation);
      }
    } else if (!state.profiles.length && detailBody) {
      setStatus(detailBody, "No saved profiles; save the current observed/verified settings above.");
    }
  } catch (error) {
    if (currentContext(deviceId, generation))
      setStatus(e.profileStatus, `Profile list unavailable: ${errorText(error)}`, "error");
  }
}

async function saveProfile() {
  const e = state.elements;
  if (!state.deviceId) return;
  const deviceId = state.deviceId, generation = state.generation;
  const name = e.nameInput.value.trim();
  if (!name) {
    setStatus(e.profileStatus, "Profile name is required (letters, digits, . _ -).", "error");
    return;
  }
  const tags = e.tagsInput.value.split(",").map(item => item.trim()).filter(Boolean);
  e.saveButton.disabled = true;
  setStatus(e.profileStatus, `Saving profile ${name} from current observed/verified state…`);
  try {
    const result = await controlProfileSave({
      name, device_id: deviceId,
      label: e.labelInput.value.trim() || name,
      notes: e.notesInput.value.trim() || null,
      tags, use_active_session_verified: e.verifiedCheck.checked,
      overwrite: false,
    });
    if (!currentContext(deviceId, generation)) return;
    state.selectedProfile = result.profile?.name || name;
    await loadProfiles(deviceId, generation);
    if (!currentContext(deviceId, generation)) return;
    if (state.selectedProfile)
      await inspectProfile(state.selectedProfile, deviceId, generation);
    if (currentContext(deviceId, generation))
      setStatus(e.profileStatus, `Saved ${result.profile?.name}: ${result.saved?.integrity_sha256?.slice(0, 16) || "integrity recorded"}… · no physical transmission (${result.physical_transmission === false})`, "ok");
  } catch (error) {
    if (currentContext(deviceId, generation))
      setStatus(e.profileStatus, `Save refused: ${errorText(error)}`, "error");
  } finally {
    e.saveButton.disabled = false;
  }
}

async function compareSelectedProfiles() {
  const e = state.elements;
  if (!state.deviceId || !e.leftSelect.value) return;
  const deviceId = state.deviceId, generation = state.generation;
  const left = e.leftSelect.value;
  const right = e.rightSelect.value;
  if (!right) return;
  e.compareButton.disabled = true;
  setStatus(e.compareStatus, `Comparing ${left} with ${right === "__current__" ? "current device state" : right}…`);
  try {
    const body = right === "__current__"
      ? {left, device_id: deviceId}
      : {left, right, device_id: deviceId};
    const result = await controlProfileCompare(body);
    if (!currentContext(deviceId, generation)) return;
    const comparison = result.comparison || {};
    state.comparison = comparison;
    const wrap = el("div", {id: "profile-comparison-content"});
    const grid = el("div", {className: "control-extension-grid"});
    grid.append(
      kv("Left / right", `${comparison.left || "—"} / ${comparison.right || "—"}`),
      kv("Identity match", String(comparison.identity_match)),
      kv("Differences", comparison.difference_count ?? "—"),
      kv("Equal fields", comparison.equal_count ?? "—"),
      kv("Physical transmission", String(result.physical_transmission)),
    );
    wrap.append(grid);
    for (const warning of comparison.warnings || []) wrap.append(el("p", {className: "control-extension-status", dataset: {tone: "error"}}, warning));
    const table = el("table", {className: "control-extension-table"});
    const head = el("tr");
    for (const text of ["Field", "Status", "Left value", "Right value", "Left raw", "Right raw"]) head.append(el("th", {}, text));
    table.append(el("thead", {}, head));
    const tbody = el("tbody");
    for (const item of comparison.differences || []) {
      const tr = el("tr");
      tr.append(
        el("td", {}, item.field),
        el("td", {}, item.status),
        el("td", {}, item.left_value === null || item.left_value === undefined ? "—" : String(item.left_value)),
        el("td", {}, item.right_value === null || item.right_value === undefined ? "—" : String(item.right_value)),
        el("td", {}, item.left_raw_words === null || item.left_raw_words === undefined ? "—" : JSON.stringify(item.left_raw_words)),
        el("td", {}, item.right_raw_words === null || item.right_raw_words === undefined ? "—" : JSON.stringify(item.right_raw_words)),
      );
      tbody.append(tr);
    }
    table.append(tbody);
    wrap.append(el("div", {className: "control-extension-table-wrap"}, table));
    if ((comparison.equal_fields || []).length) {
      const details = el("details");
      details.append(el("summary", {}, `Equal fields (${comparison.equal_fields.length})`),
        el("div", {className: "control-extension-meta"}, comparison.equal_fields.join(", ")));
      wrap.append(details);
    }
    e.compareResult.replaceChildren(wrap);
    setStatus(e.compareStatus, `Compared ${comparison.left} with ${comparison.right}: ${comparison.difference_count} difference(s), identity match ${comparison.identity_match}. Read-only.`, "ok");
  } catch (error) {
    if (currentContext(deviceId, generation)) {
      setStatus(e.compareStatus, `Comparison failed: ${errorText(error)}`, "error");
      e.compareResult.replaceChildren();
    }
  } finally {
    e.compareButton.disabled = false;
  }
}

async function reproduceSelectedProfile() {
  const e = state.elements;
  if (!state.deviceId || !e.targetSelect.value) return;
  const deviceId = state.deviceId, generation = state.generation;
  const target = e.targetSelect.value;
  e.reproduceButton.disabled = true;
  setStatus(e.reproduceStatus, `Preparing advisory reproduction plan for ${target}…`);
  try {
    const result = await controlProfileReproduce(target, {device_id: deviceId});
    if (!currentContext(deviceId, generation)) return;
    const plan = result.plan || {};
    state.plan = plan;
    const wrap = el("div", {id: "profile-reproduction-content"});
    const grid = el("div", {className: "control-extension-grid"});
    grid.append(
      kv("Target / current", `${plan.target_profile || "—"} / ${plan.current_profile || "—"}`),
      kv("Identity match", String(plan.identity_match)),
      kv("Authorized scopes needed", (plan.required_authorization_scopes || []).join(", ") || "none"),
      kv("Steps prepared", (plan.steps || []).length),
      kv("Blocked changes", (plan.blocked_changes || []).length),
      kv("Physical transmission", String(plan.physical_transmission)),
      kv("Physical write capability", String(plan.physical_write_capability)),
      kv("Current / target", `${plan.current_profile || "—"} → ${plan.target_profile || "—"}`),
    );
    wrap.append(grid, el("p", {className: "control-extension-status"},
      (plan.note || "Advisory plan only.") + " Nothing transmitted by this preparation."));
    for (const warning of plan.warnings || []) wrap.append(el("p", {className: "control-extension-status", dataset: {tone: "error"}}, warning));
    if ((plan.steps || []).length) {
      wrap.append(el("h4", {}, "Ordered advisory steps (encoded words for existing authorized workflow)"));
      const table = el("table", {className: "control-extension-table"});
      const head = el("tr");
      for (const text of ["#", "Scope", "Register", "Values", "Encoded words", "Requirements"]) head.append(el("th", {}, text));
      table.append(el("thead", {}, head));
      const tbody = el("tbody");
      for (const step of plan.steps || []) {
        const tr = el("tr");
        const requirements = [
          step.requires_existing_control_authorization ? "existing control authorization" : null,
          step.requires_passive_mode ? "verified Passive mode" : null,
          step.requires_explicit_opt_in ? `explicit opt-in: ${step.requires_explicit_opt_in}` : null,
        ].filter(Boolean).join("; ");
        tr.append(
          el("td", {}, step.sequence),
          el("td", {}, step.scope),
          el("td", {}, step.register),
          el("td", {}, JSON.stringify(step.values || {})),
          el("td", {}, JSON.stringify(step.encoded_words || [])),
          el("td", {}, requirements || "—"),
        );
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(el("div", {className: "control-extension-table-wrap"}, table));
    }
    if ((plan.blocked_changes || []).length) {
      wrap.append(el("h4", {}, "Blocked changes (remain physically blocked)"));
      const table = el("table", {className: "control-extension-table"});
      const head = el("tr");
      for (const text of ["Field", "Scope", "Blocked reason", "Target value", "Current value"]) head.append(el("th", {}, text));
      table.append(el("thead", {}, head));
      const tbody = el("tbody");
      for (const item of plan.blocked_changes || []) {
        const tr = el("tr");
        tr.append(
          el("td", {}, item.field),
          el("td", {}, item.command_scope || "—"),
          el("td", {}, item.blocked_reason || "—"),
          el("td", {}, item.target_value === null || item.target_value === undefined ? "—" : String(item.target_value)),
          el("td", {}, item.current_value === null || item.current_value === undefined ? "—" : String(item.current_value)),
        );
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(el("div", {className: "control-extension-table-wrap"}, table));
    }
    const details = el("details");
    details.append(el("summary", {}, "Plan JSON (copyable for audit)"));
    details.append(jsonPre(plan));
    wrap.append(details);
    const transferRow = el("div", {className: "control-extension-row"});
    const transferButton = el("button", {type: "button", id: "profile-reproduce-transfer",
      title: "Copy eligible saved-profile values into the existing guarded control session proposed values; no review, apply or transmission occurs"},
      "Transfer eligible reproduction to Inverter Control proposal (no transmission)");
    const transferStatus = el("p", {className: "control-extension-status", id: "profile-reproduce-transfer-status"},
      "Transfer requires an active authorized Inverter Control session and copies proposed values only; explicit review/apply/restore remain manual.");
    const transferAllowed = plan.identity_match === true &&
      (plan.blocked_changes || []).length === 0 &&
      (plan.steps || []).length > 0;
    if (!transferAllowed) {
      transferButton.disabled = true;
      transferButton.textContent = (plan.blocked_changes || []).length
        ? "Transfer unavailable — blocked changes present"
        : "Transfer unavailable — no eligible changes";
    } else {
      transferButton.addEventListener("click", async () => {
        if (!currentContext(deviceId, generation)) return;
        const targetName = plan.target_profile || target;
        transferButton.disabled = true;
        setStatus(transferStatus, "Transferring eligible profile values into existing guarded control proposal (no transmission)…");
        try {
          const result = await controlProfileReproduceTransfer(targetName, deviceId);
          if (!currentContext(deviceId, generation)) return;
          setStatus(transferStatus,
            `Transferred ${result.target_profile || targetName} into the existing guarded session proposal (${result.request_status}; physical_transmission=${result.physical_transmission}). Explicit review/apply/restore remain manual.`,
            "ok");
          transferButton.textContent = "Transferred to guarded session proposal";
          window.dispatchEvent(new CustomEvent("ari:control-proposal-transferred", {
            detail: {deviceId, source: "configuration_profile",
                     profile: targetName},
          }));
        } catch (error) {
          if (currentContext(deviceId, generation)) {
            setStatus(transferStatus, `Transfer refused: ${errorText(error)}`, "error");
            transferButton.disabled = false;
          }
        }
      });
    }
    transferRow.append(transferButton);
    wrap.append(el("h4", {}, "Existing guarded control workflow transfer"), transferRow,
      transferStatus);
    e.reproduceResult.replaceChildren(wrap);
    setStatus(e.reproduceStatus, `Prepared advisory plan ${plan.current_profile} → ${plan.target_profile}: ${(plan.steps || []).length} step(s), ${(plan.blocked_changes || []).length} blocked; nothing transmitted.`, "ok");
  } catch (error) {
    if (currentContext(deviceId, generation)) {
      setStatus(e.reproduceStatus, `Reproduction plan failed: ${errorText(error)}`, "error");
      e.reproduceResult.replaceChildren();
    }
  } finally {
    e.reproduceButton.disabled = false;
  }
}

function renderAdvisory() {
  const e = state.elements;
  const payload = state.advisory;
  if (!payload) return;
  if (payload.device_id && payload.device_id !== state.deviceId) return;
  const last = payload.last_evaluation || {};
  const status = last.status || "unknown";
  const blockers = last.blockers || [];
  const proposal = last.proposal || null;
  e.advisorySummary.textContent = `EMS advisory proposals · ${status}${blockers.length ? ` · ${blockers.length} blocker(s)` : ""} · inspection only`;
  setStatus(e.advisoryStatus, payload.enabled
    ? `Supervised regulation status: ${status}. Advisory proposal-only; physical transmission ${last.physical_transmission === true ? "true" : "false"}; no write capability.`
    : `Supervised regulation is disabled in configuration (${payload.mode || "proposal_only"}); no advisory evaluation is active.`, payload.enabled ? (status === "proposal_ready" ? "ok" : "") : "");
  const wrap = el("div", {id: "ems-advisory-content", dataset: {status}});
  const grid = el("div", {className: "control-extension-grid"});
  grid.append(
    kv("Device", `${payload.device_name || payload.device_id || "—"} (${payload.device_id || "—"})`),
    kv("Contract / mode", `${payload.contract || "—"} / ${payload.mode || "—"}`),
    kv("Configured enabled", String(payload.configured_enabled)),
    kv("Engine running", String(payload.engine_running)),
    kv("Physical transmission", String(last.physical_transmission ?? payload.physical_transmission)),
    kv("Physical write capability", String(last.physical_write_capability ?? payload.physical_write_capability)),
    kv("Requires existing control authorization", String(last.requires_existing_control_authorization ?? payload.requires_existing_control_authorization)),
    kv("Control path", payload.control_path || last.control_path || "—"),
    kv("Evaluation time", last.generated_at || "—"),
    kv("Frame cycle / blockers", `${last.frame_cycle_id || "—"} / ${blockers.join(", ") || "none"}`),
  );
  wrap.append(grid);
  const statusBadges = el("div", {className: "control-extension-badges"});
  statusBadges.append(badge("Advisory only", "implemented"),
    badge("No write path", "unavailable"));
  for (const code of blockers) {
    statusBadges.append(badge(`Blocker: ${String(code).replaceAll("_", " ")}`,
      "implemented_blocked"));
  }
  wrap.append(statusBadges);
  if (payload.config) {
    const configDetails = el("details");
    configDetails.append(el("summary", {}, "Regulation configuration (proposal_only; disabled by default in example)"));
    configDetails.append(jsonPre(payload.config));
    wrap.append(configDetails);
  }
  if (blockers.length) {
    const list = el("ul");
    for (const blocker of blockers) list.append(el("li", {}, blocker));
    wrap.append(el("p", {className: "control-extension-status"}, "Exact blockers currently preventing an advisory proposal:"), list);
  }
  if (proposal) {
    const table = el("table", {className: "control-extension-table"});
    const head = el("tr");
    for (const text of ["Proposal field", "Value"]) head.append(el("th", {}, text));
    table.append(el("thead", {}, head));
    const tbody = el("tbody");
    const rows = [
      ["Target kind", proposal.target_kind], ["Gdes (W)", proposal.gdes_w],
      ["Blo (W)", proposal.blo_w], ["Bup (W)", proposal.bup_w],
      ["Requested target PCC (W)", proposal.requested_target_pcc_w],
      ["Observed PCC (W)", proposal.observed_pcc_w], ["Error (W)", proposal.error_w],
      ["Change requested", proposal.change_requested], ["Rate limited", proposal.rate_limited_this_evaluation],
      ["Per-phase command", proposal.per_phase_command], ["Convention", proposal.convention],
    ];
    for (const [label, value] of rows) {
      const tr = el("tr");
      tr.append(el("td", {}, label), el("td", {}, value === null || value === undefined ? "—" : String(value)));
      tbody.append(tr);
    }
    table.append(tbody);
    wrap.append(el("h4", {}, "Advisory pending proposal (not transmitted)"),
      el("div", {className: "control-extension-table-wrap"}, table));
    if (last.control_proposal_body) {
      const bodyDetails = el("details", {open: ""});
      bodyDetails.append(el("summary", {}, "Prepared control proposal body for the existing authorized workflow"),
        jsonPre(last.control_proposal_body));
      wrap.append(bodyDetails);
    }
  }
  if (payload.latest_stored_frame?.supervised_regulation) {
    const stored = payload.latest_stored_frame;
    const storedDetails = el("details");
    storedDetails.append(el("summary", {}, `Latest stored frame evaluation · ${stored.latest_frame_at || "—"}`));
    storedDetails.append(jsonPre(stored.supervised_regulation));
    wrap.append(storedDetails);
  }
  const transferRow = el("div", {className: "control-extension-row"});
  const transferButton = el("button", {type: "button", id: "control-ems-advisory-transfer",
    title: "Copy eligible advisory values into the existing guarded control session proposed values; no review, apply or transmission occurs"},
    "Transfer to Inverter Control proposal (no transmission)");
  const transferStatus = el("p", {className: "control-extension-status", id: "control-ems-advisory-transfer-status"},
    "Transfer copies proposed values only into an active authorized session; review, apply and restoration remain explicit manual actions.");
  const canTransfer = status === "proposal_ready" && proposal &&
    proposal.change_requested === true;
  if (!canTransfer) {
    transferButton.disabled = true;
    transferButton.textContent = status === "proposal_ready" && proposal
      ? "No change requested (within deadband)"
      : "Transfer unavailable — proposal blocked/not ready";
  } else {
    transferButton.addEventListener("click", async () => {
      if (!state.deviceId) return;
      const deviceId = state.deviceId, generation = state.generation;
      transferButton.disabled = true;
      setStatus(transferStatus, "Transferring eligible advisory values into the existing guarded control proposal (no transmission)…");
      try {
        const result = await emsSupervisedRegulationTransfer(deviceId);
        if (!currentContext(deviceId, generation)) return;
        setStatus(transferStatus,
          `Transferred advisory proposal into the existing guarded control session proposed values (${result.request_status}; physical_transmission=${result.physical_transmission}). Explicit review/apply/restore remain manual.`,
          "ok");
        transferButton.textContent = "Transferred to guarded session proposal";
        window.dispatchEvent(new CustomEvent("ari:control-proposal-transferred", {
          detail: {deviceId, source: "ems_advisory"},
        }));
      } catch (error) {
        if (currentContext(deviceId, generation)) {
          setStatus(transferStatus, `Transfer refused: ${errorText(error)}`, "error");
          transferButton.disabled = false;
        }
      }
    });
  }
  transferRow.append(transferButton);
  wrap.append(el("h4", {}, "Existing guarded control workflow transfer"), transferRow,
    transferStatus);
  wrap.append(el("p", {className: "control-extension-status"},
    "Inspection only: EMS has no transport or write path. Any physical execution must use the existing explicit authorization, preflight, gateway, readback and restoration workflow in this Inverter Control panel."));
  e.advisoryContent.replaceChildren(wrap);
}

async function loadAdvisory(force = false, deviceId = state.deviceId,
                            generation = state.generation, signal = undefined) {
  const e = state.elements;
  if (!deviceId || !e.advisoryStatus || state.advisoryInFlight) return;
  state.advisoryInFlight = true;
  const controller = signal ? null : new AbortController();
  const activeSignal = signal || controller.signal;
  if (controller) state.advisoryController = controller;
  try {
    const payload = await emsSupervisedRegulation(deviceId, activeSignal);
    if (activeSignal.aborted || !currentContext(deviceId, generation)) return;
    if (payload?.device_id && payload.device_id !== deviceId) return;
    const signature = JSON.stringify(payload);
    state.advisory = payload;
    if (force || signature !== state.advisorySign) {
      state.advisorySign = signature;
      renderAdvisory();
    }
  } catch (error) {
    if (error?.name === "AbortError" || !currentContext(deviceId, generation)) return;
    setStatus(e.advisoryStatus, `EMS advisory inspection unavailable: ${errorText(error)}`, "error");
    e.advisoryContent.replaceChildren();
  } finally {
    if (state.advisoryController === controller) state.advisoryController = null;
    if (!signal || state.advisoryController === null) state.advisoryInFlight = false;
  }
}

async function loadDevice(deviceId, {force = false} = {}) {
  if (!deviceId) return;
  const e = ensureMounted();
  if (!e) return;
  const now = Date.now();
  const changed = state.deviceId !== deviceId;
  if (!force && !changed && now - state.lastLoadAt < 8000) {
    loadAdvisory(false);
    return;
  }
  state.deviceId = deviceId;
  const generation = ++state.generation;
  state.lastLoadAt = now;
  state.inventory = null;
  state.advisorySign = null;
  renderInventory();
  try {
    const payload = await controlInventory(deviceId);
    if (!currentContext(deviceId, generation)) return;
    state.inventory = payload;
    renderInventory();
  } catch (error) {
    if (!currentContext(deviceId, generation)) return;
    const summary = state.elements.maturitySummary;
    if (summary) summary.textContent = `Control capability maturity · unavailable: ${errorText(error)}`;
  }
  if (!currentContext(deviceId, generation)) return;
  await loadProfiles(deviceId, generation);
  if (!currentContext(deviceId, generation)) return;
  await loadAdvisory(true, deviceId, generation);
}

function drawerVisible() {
  const drawer = document.getElementById("control-extensions-drawer");
  return Boolean(drawer && !drawer.hidden);
}

function selectedDeviceId() {
  const select = document.getElementById("device-select");
  return state.deviceId || select?.value || null;
}

function ensureAdvisoryScheduler() {
  if (advisoryScheduler) return advisoryScheduler;
  advisoryScheduler = createRefreshScheduler({
    intervalMs: 6000,
    refresh: ({signal}) => loadAdvisory(false, state.deviceId,
      state.generation, signal),
    shouldRun: () => drawerVisible() && Boolean(state.deviceId),
    onHidden: () => {
      state.advisoryController?.abort();
      state.advisoryController = null;
      state.advisoryInFlight = false;
    },
  });
  return advisoryScheduler;
}

function openExtensionsDrawer() {
  const drawer = document.getElementById("control-extensions-drawer");
  if (!drawer) return;
  drawer.hidden = false;
  ensureMounted();
  const deviceId = selectedDeviceId();
  const scheduler = ensureAdvisoryScheduler();
  scheduler.start();
  if (deviceId) loadDevice(deviceId, {force: true}).catch(() => {});
}

function closeExtensionsDrawer() {
  const drawer = document.getElementById("control-extensions-drawer");
  if (drawer) drawer.hidden = true;
  advisoryScheduler?.stop();
  state.advisoryController?.abort();
  state.advisoryController = null;
  state.advisoryInFlight = false;
}

export function setupControlExtensions() {
  window.addEventListener("ari:selected-device", event => {
    const deviceId = event?.detail?.deviceId;
    if (!deviceId) return;
    if (state.deviceId !== deviceId) state.generation++;
    state.deviceId = deviceId;
    state.lastLoadAt = 0;
    if (drawerVisible()) loadDevice(deviceId, {force: true}).catch(() => {});
  });
  window.addEventListener("ari:control-state", event => {
    const deviceId = event?.detail?.deviceId;
    if (!deviceId || deviceId !== state.deviceId) return;
    if (drawerVisible()) loadDevice(deviceId).catch(() => {});
  });
  document.addEventListener("click", event => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.closest("#control-extensions-open")) {
      const details = document.getElementById("control-operator-details");
      if (details) details.open = false;
      openExtensionsDrawer();
    } else if (target.closest("#control-extensions-close")) {
      closeExtensionsDrawer();
    }
  });
  window.addEventListener("keydown", event => {
    if (event.key === "Escape" && drawerVisible()) closeExtensionsDrawer();
  });
}

export function refreshControlExtensions() {
  if (state.deviceId) return loadDevice(state.deviceId, {force: true});
  return Promise.resolve();
}
